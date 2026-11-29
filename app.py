"""pdf2epub web app: upload a PDF, pick models, watch progress, download the EPUB.

Run:  pip install flask anthropic && python3 app.py      (http://localhost:8000)
      or docker build -t pdf2epub . && docker run -p 8000:8000 -e ANTHROPIC_API_KEY=... pdf2epub
"""
import glob, json, os, re, threading, time, uuid

from flask import Flask, abort, jsonify, request, send_file, send_from_directory

import pdf2epub as core

JOBS_DIR = os.environ.get("JOBS_DIR", os.path.join(core.HERE, "jobs"))
MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}
MAX_WORKERS = 16

app = Flask(__name__, static_folder="static")
app.config["MAX_CONTENT_LENGTH"] = 300 * 1024 * 1024
# ponytail: jobs live in this process's memory; run one process (gunicorn -w 1 --threads N). Move to a DB/queue to scale out.
jobs, lock = {}, threading.Lock()


def update(jid, **kw):
    with lock:
        jobs[jid].update(kw)


def log(jid, msg):
    with lock:
        jobs[jid]["log"] = (jobs[jid]["log"] + [msg])[-200:]


def run_job(jid, pdf, work, opts, api_key):
    try:
        update(jid, stage="prepare")
        core.prepare(pdf, work)
        update(jid, total=json.load(open(f"{work}/meta.json", encoding="utf-8"))["chunks"])
        if opts["models"]:
            update(jid, stage="proofread")
            failed = core.proofread(work, opts["models"], opts["workers"], api_key, log=lambda m: log(jid, m))
            if failed:
                log(jid, f"{failed} phần soát lỗi không xong; EPUB vẫn được tạo với các phần còn lại")
        update(jid, stage="build")
        core.build(work, f"{work}/out.epub", opts["title"] or None, opts["author"] or None)
        update(jid, stage="done")
    except BaseException as e:  # core uses sys.exit() for user-facing errors
        update(jid, stage="error", error=str(e) or e.__class__.__name__)
    finally:
        if os.path.exists(pdf):
            os.remove(pdf)


@app.get("/")
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.post("/api/jobs")
def create_job():
    f = request.files.get("pdf")
    if not f or not f.filename.lower().endswith(".pdf"):
        abort(400, "Hãy chọn một file .pdf")
    head = f.stream.read(5)
    f.stream.seek(0)
    if head != b"%PDF-":
        abort(400, "File không phải PDF")
    models = [MODELS[m] for m in request.form.getlist("models") if m in MODELS]
    api_key = request.form.get("api_key", "").strip() or os.environ.get("ANTHROPIC_API_KEY", "")
    if models and not api_key:
        abort(400, "Cần Anthropic API key để soát lỗi bằng AI (hoặc bỏ chọn hết model)")
    try:
        workers = max(1, min(MAX_WORKERS, int(request.form.get("workers") or 8)))
    except ValueError:
        abort(400, "Số trợ lý không hợp lệ")
    opts = {"models": models, "workers": workers,
            "title": request.form.get("title", "").strip()[:300],
            "author": request.form.get("author", "").strip()[:300]}
    jid = uuid.uuid4().hex
    work = os.path.join(JOBS_DIR, jid)
    os.makedirs(work)
    pdf = os.path.join(work, "input.pdf")
    f.save(pdf)
    name = re.sub(r"[^\w\-. ]", "_", os.path.splitext(os.path.basename(f.filename))[0])[:100] or "book"
    with lock:
        jobs[jid] = {"stage": "queued", "total": 0, "log": [], "error": None, "name": name,
                     "models": models, "workers": workers, "created": time.time()}
    # api_key stays in memory only, never written to disk
    threading.Thread(target=run_job, args=(jid, pdf, work, opts, api_key), daemon=True).start()
    return jsonify(id=jid)


@app.get("/api/jobs/<jid>")
def job_status(jid):
    with lock:
        if jid not in jobs:
            abort(404)
        j = dict(jobs[jid], log=jobs[jid]["log"][-30:])
    work = os.path.join(JOBS_DIR, jid)
    j["done"] = len(glob.glob(f"{work}/corr/*.jsonl"))
    if j["stage"] == "done" and os.path.exists(f"{work}/skipped.log"):
        j["skipped"] = sum(1 for l in open(f"{work}/skipped.log", encoding="utf-8") if l.strip())
    return jsonify(j)


@app.get("/api/jobs/<jid>/epub")
def job_epub(jid):
    with lock:
        j = jobs.get(jid)
    path = os.path.join(JOBS_DIR, jid, "out.epub")
    if not j or j["stage"] != "done" or not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=j["name"] + ".epub", mimetype="application/epub+zip")


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(413)
def api_error(e):
    msg = "File quá lớn (tối đa 300 MB)" if e.code == 413 else e.description
    return jsonify(error=msg), e.code


os.makedirs(JOBS_DIR, exist_ok=True)

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), threaded=True)
