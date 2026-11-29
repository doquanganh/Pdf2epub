"""pdf2epub web app.

Flow per book:  upload -> prepare -> ready (cost estimate, choose models) -> proofread (cancel / resume)
                -> review (accept/reject each fix) -> build -> done (download, read in browser)

Env:
  APP_PASSWORD       password for the site (unset = no login, for local use only)
  SECRET_KEY         session signing key (default: generated once into DATA_DIR/secret.key)
  ANTHROPIC_API_KEY  optional server-side key; users can also type a key per run (never stored)
  DATA_DIR           where jobs and the SQLite history live (default ./data)
  COOKIE_SECURE=1    send the session cookie over HTTPS only (set this when deployed)
Run:  python3 app.py   or   gunicorn -w 1 --threads 16 app:app   (one process: running jobs are threads)
"""
import functools, hmac, json, os, re, secrets, shutil, sqlite3, threading, time, uuid, zipfile

from flask import Flask, abort, jsonify, redirect, request, send_file, send_from_directory, session

import pdf2epub as core

DATA_DIR = os.path.abspath(os.environ.get("DATA_DIR", os.path.join(core.HERE, "data")))
JOBS_DIR = os.path.join(DATA_DIR, "jobs")
DB = os.path.join(DATA_DIR, "app.db")
MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5", "opus": "claude-opus-5-5"}
MAX_WORKERS = 16
PASSWORD = os.environ.get("APP_PASSWORD", "")
BUSY = ("prepare", "proofread", "build")
IDLE = ("ready", "paused", "review", "done")

os.makedirs(JOBS_DIR, exist_ok=True)
app = Flask(__name__, static_folder="static")
app.config.update(MAX_CONTENT_LENGTH=300 * 1024 * 1024, SESSION_COOKIE_HTTPONLY=True, SESSION_COOKIE_SAMESITE="Lax",
                  PERMANENT_SESSION_LIFETIME=30 * 86400, SESSION_COOKIE_SECURE=os.environ.get("COOKIE_SECURE") == "1")


def secret_key():
    if os.environ.get("SECRET_KEY"):
        return os.environ["SECRET_KEY"]
    path = os.path.join(DATA_DIR, "secret.key")
    if not os.path.exists(path):
        with open(path, "w") as f:
            f.write(secrets.token_hex(32))
    return open(path).read().strip()


app.secret_key = secret_key()

# ---------------------------------------------------------------- storage
db_lock = threading.Lock()
cancels = {}  # job id -> threading.Event, only while a proofread runs


def db():
    con = sqlite3.connect(DB, check_same_thread=False)
    con.row_factory = sqlite3.Row
    return con


with db() as con:
    con.execute("""CREATE TABLE IF NOT EXISTS jobs (
        id TEXT PRIMARY KEY, name TEXT, title TEXT, author TEXT, stage TEXT, total INTEGER DEFAULT 0,
        models TEXT DEFAULT '[]', workers INTEGER DEFAULT 8, error TEXT, created REAL, updated REAL)""")
    # jobs that were running when the server stopped: proofread/build can resume, prepare must restart
    for r in con.execute("SELECT id, stage FROM jobs WHERE stage IN (?,?,?)", BUSY).fetchall():
        if r["stage"] != "prepare" and os.path.isdir(os.path.join(JOBS_DIR, r["id"], "chunks")):
            con.execute("UPDATE jobs SET stage='paused' WHERE id=?", (r["id"],))
        else:
            con.execute("UPDATE jobs SET stage='error', error=? WHERE id=?",
                        ("Máy chủ khởi động lại giữa chừng, hãy tải lại file", r["id"]))


def update(jid, **kw):
    kw["updated"] = time.time()
    with db_lock, db() as con:
        con.execute(f"UPDATE jobs SET {', '.join(k + '=?' for k in kw)} WHERE id=?", (*kw.values(), jid))


def get_job(jid):
    if not re.fullmatch(r"[0-9a-f]{32}", jid or ""):
        abort(404)
    with db() as con:
        r = con.execute("SELECT * FROM jobs WHERE id=?", (jid,)).fetchone()
    if not r:
        abort(404)
    return dict(r, models=json.loads(r["models"]))


def work_dir(jid):
    return os.path.join(JOBS_DIR, jid)


def log(jid, msg):
    with open(os.path.join(work_dir(jid), "log.txt"), "a", encoding="utf-8") as f:
        f.write(msg.rstrip() + "\n")


def tail(jid, n=40):
    p = os.path.join(work_dir(jid), "log.txt")
    return open(p, encoding="utf-8").read().splitlines()[-n:] if os.path.exists(p) else []


def background(jid, fn):
    """Run fn() in a thread; any exception (core uses sys.exit for user errors) marks the job as failed."""
    def run():
        try:
            fn()
        except BaseException as e:
            update(jid, stage="error", error=str(e) or e.__class__.__name__)
            log(jid, f"LỖI: {e}")
    threading.Thread(target=run, daemon=True).start()

# ---------------------------------------------------------------- auth
def login_required(fn):
    @functools.wraps(fn)
    def wrapper(*a, **kw):
        if PASSWORD and not session.get("ok"):
            if request.path.startswith("/api/"):
                return jsonify(error="Cần đăng nhập"), 401
            return redirect("/login")
        return fn(*a, **kw)
    return wrapper


@app.get("/login")
def login_page():
    return send_from_directory(app.static_folder, "login.html")


@app.post("/login")
def login():
    if PASSWORD and hmac.compare_digest(request.form.get("password", "").encode(), PASSWORD.encode()):
        session.clear()
        session.permanent, session["ok"] = True, True
        return redirect("/")
    time.sleep(1)  # slow down password guessing
    return redirect("/login?sai=1")


@app.post("/logout")
def logout():
    session.clear()
    return redirect("/login" if PASSWORD else "/")

# ---------------------------------------------------------------- pages
@app.get("/")
@login_required
def index():
    return send_from_directory(app.static_folder, "index.html")


@app.get("/read/<jid>")
@login_required
def reader(jid):
    get_job(jid)
    return send_from_directory(app.static_folder, "reader.html")

# ---------------------------------------------------------------- API
def job_view(j, full=False):
    w = work_dir(j["id"])
    v = {k: j[k] for k in ("id", "name", "title", "author", "stage", "total", "models", "workers", "error", "created", "updated")}
    corr = os.path.join(w, "corr")
    v["done"] = len([f for f in os.listdir(corr) if f.endswith(".jsonl")]) if os.path.isdir(corr) else 0
    v["usage"] = core.usage(w)
    v["has_epub"] = os.path.exists(os.path.join(w, "out.epub"))
    if full:
        v["log"] = tail(j["id"])
        if os.path.isdir(os.path.join(w, "chunks")):
            v["estimates"] = {k: core.estimate(w, [m])["usd"] for k, m in MODELS.items()}
            v["estimate_tokens"] = core.estimate(w, [MODELS["haiku"]])
        v["server_key"] = bool(os.environ.get("ANTHROPIC_API_KEY"))
        v["running"] = j["id"] in cancels
    return v


@app.get("/api/me")
def me():
    return jsonify(auth=bool(PASSWORD))


@app.get("/api/jobs")
@login_required
def list_jobs():
    with db() as con:
        rows = con.execute("SELECT * FROM jobs ORDER BY created DESC LIMIT 200").fetchall()
    return jsonify([job_view(dict(r, models=json.loads(r["models"]))) for r in rows])


@app.post("/api/jobs")
@login_required
def create_job():
    f = request.files.get("pdf")
    if not f or not f.filename.lower().endswith(".pdf"):
        abort(400, "Hãy chọn một file .pdf")
    head = f.stream.read(5)
    f.stream.seek(0)
    if head != b"%PDF-":
        abort(400, "File không phải PDF")
    jid = uuid.uuid4().hex
    w = work_dir(jid)
    os.makedirs(w)
    pdf = os.path.join(w, "input.pdf")
    f.save(pdf)
    name = re.sub(r"[^\w\-. ]", "_", os.path.splitext(os.path.basename(f.filename))[0])[:100] or "book"
    title = request.form.get("title", "").strip()[:300] or name.replace("_", " ")
    now = time.time()
    with db_lock, db() as con:
        con.execute("INSERT INTO jobs (id, name, title, author, stage, created, updated) VALUES (?,?,?,?,?,?,?)",
                    (jid, name, title, request.form.get("author", "").strip()[:300], "prepare", now, now))

    def prepare():
        log(jid, "Tách chữ, sửa lỗi tự động, chia phần…")
        core.prepare(pdf, w)
        os.remove(pdf)
        total = json.load(open(os.path.join(w, "meta.json"), encoding="utf-8"))["chunks"]
        n_auto = sum(1 for l in open(os.path.join(w, "autofix.log"), encoding="utf-8") if l.strip())
        log(jid, f"Xong: {total} phần, tự sửa {n_auto} lỗi.")
        update(jid, stage="ready", total=total)
    background(jid, prepare)
    return jsonify(id=jid)


@app.get("/api/jobs/<jid>")
@login_required
def job_status(jid):
    return jsonify(job_view(get_job(jid), full=True))


@app.post("/api/jobs/<jid>/proofread")
@login_required
def start_proofread(jid):
    """Start or resume AI proofreading. JSON body: models[], workers, api_key (optional if the server has one)."""
    j = get_job(jid)
    if j["stage"] not in IDLE:
        abort(409, "Việc này đang chạy hoặc chưa sẵn sàng")
    body = request.get_json(silent=True) or {}
    models = [MODELS[m] for m in body.get("models", []) if m in MODELS] or j["models"]
    if not models:
        abort(400, "Chọn ít nhất một model")
    api_key = (body.get("api_key") or "").strip() or os.environ.get("ANTHROPIC_API_KEY", "")
    if not api_key:
        abort(400, "Cần Anthropic API key")
    try:
        workers = max(1, min(MAX_WORKERS, int(body.get("workers") or j["workers"] or 8)))
    except (TypeError, ValueError):
        abort(400, "Số trợ lý không hợp lệ")
    update(jid, stage="proofread", models=json.dumps(models), workers=workers, error=None)
    cancel = cancels[jid] = threading.Event()

    def run():  # api_key lives only in this closure, never on disk
        try:
            failed = core.proofread(work_dir(jid), models, workers, api_key, log=lambda m: log(jid, m), cancel=cancel)
        finally:
            cancels.pop(jid, None)
        update(jid, stage="paused" if cancel.is_set() or failed else "review")
    background(jid, run)
    return jsonify(ok=True)


@app.post("/api/jobs/<jid>/cancel")
@login_required
def cancel_job(jid):
    get_job(jid)
    ev = cancels.get(jid)
    if not ev:
        abort(409, "Không có lượt soát nào đang chạy")
    ev.set()
    log(jid, "Đang dừng: chờ các phần đang soát dở xong…")
    return jsonify(ok=True)


@app.get("/api/jobs/<jid>/fixes")
@login_required
def list_fixes(jid):
    get_job(jid)
    w = work_dir(jid)
    rej_path = os.path.join(w, "rejected.json")
    rejected = set(json.load(open(rej_path))) if os.path.exists(rej_path) else set()
    texts, heads, out = {}, {}, []
    for f in core.load_fixes(w):
        c = f["chunk"]
        if c not in texts:
            texts[c] = open(os.path.join(w, "chunks", c + ".md"), encoding="utf-8").read()
            heads[c] = [(m.start(), m.group(1)) for m in re.finditer(r"(?m)^# (.+)$", texts[c])]
        pos = texts[c].find(f["old"])
        heading = next((h for p, h in reversed(heads[c]) if p <= pos), "")
        before = texts[c][max(0, pos - 80):pos] if pos >= 0 else ""
        after = texts[c][pos + len(f["old"]):pos + len(f["old"]) + 80] if pos >= 0 else ""
        out.append(dict(f, before=before, after=after, heading=heading,
                        accepted=f["id"] not in rejected and not f["auto_skip"]))
    return jsonify(out)


@app.post("/api/jobs/<jid>/build")
@login_required
def build_job(jid):
    """JSON body: {rejected: [fix ids]}. Applies the other fixes and builds the EPUB."""
    j = get_job(jid)
    if j["stage"] not in IDLE:
        abort(409, "Việc này đang chạy hoặc chưa sẵn sàng")
    rejected = [str(x) for x in (request.get_json(silent=True) or {}).get("rejected", [])]
    w = work_dir(jid)
    json.dump(rejected, open(os.path.join(w, "rejected.json"), "w"))
    update(jid, stage="build", error=None)

    def run():
        core.build(w, os.path.join(w, "out.epub"), j["title"] or None, j["author"] or None, rejected=rejected)
        shutil.rmtree(os.path.join(w, "book"), ignore_errors=True)
        zipfile.ZipFile(os.path.join(w, "out.epub")).extractall(os.path.join(w, "book"))  # for the web reader
        log(jid, f"Đã tạo EPUB ({len(rejected)} chỗ sửa bị bỏ khi duyệt).")
        update(jid, stage="done")
    background(jid, run)
    return jsonify(ok=True)


@app.get("/api/jobs/<jid>/epub")
@login_required
def download(jid):
    j = get_job(jid)
    path = os.path.join(work_dir(jid), "out.epub")
    if not os.path.exists(path):
        abort(404)
    return send_file(path, as_attachment=True, download_name=(j["title"] or j["name"]) + ".epub",
                     mimetype="application/epub+zip")


@app.get("/api/jobs/<jid>/toc")
@login_required
def toc(jid):
    j = get_job(jid)
    nav = os.path.join(work_dir(jid), "book", "EPUB", "nav.xhtml")
    if not os.path.exists(nav):
        abort(404)
    seen, items = set(), []
    for href, label in re.findall(r'<a href="([^"#]+)(?:#[^"]*)?">([^<]*)</a>', open(nav, encoding="utf-8").read()):
        if href not in seen:
            seen.add(href)
            items.append({"href": "EPUB/" + href, "title": re.sub(r"\s+", " ", label).strip()})
    return jsonify(title=j["title"], items=items)


@app.get("/api/jobs/<jid>/book/<path:sub>")
@login_required
def book_file(jid, sub):
    get_job(jid)
    resp = send_from_directory(os.path.join(work_dir(jid), "book"), sub)  # safe_join refuses ../
    if sub.endswith(".xhtml"):
        resp.mimetype = "application/xhtml+xml"
    return resp


@app.delete("/api/jobs/<jid>")
@login_required
def delete_job(jid):
    j = get_job(jid)
    if j["stage"] in BUSY:
        abort(409, "Hãy dừng việc trước khi xóa")
    with db_lock, db() as con:
        con.execute("DELETE FROM jobs WHERE id=?", (jid,))
    shutil.rmtree(work_dir(jid), ignore_errors=True)
    return jsonify(ok=True)


@app.errorhandler(400)
@app.errorhandler(404)
@app.errorhandler(409)
@app.errorhandler(413)
def api_error(e):
    msg = "File quá lớn (tối đa 300 MB)" if e.code == 413 else e.description
    return (jsonify(error=msg), e.code) if request.path.startswith("/api/") else (msg, e.code)


if not PASSWORD:
    print("CẢNH BÁO: chưa đặt APP_PASSWORD — ai vào được trang đều dùng được. Chỉ chạy kiểu này trên máy cá nhân.")

if __name__ == "__main__":
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", 8000)), threaded=True)
