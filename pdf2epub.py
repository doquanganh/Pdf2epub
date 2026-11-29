#!/usr/bin/env python3
"""pdf2epub — convert a (Vietnamese) PDF book into a clean EPUB.

Pipeline:
  1. extract   pdftotext -layout + pdfimages            -> WORK/layout.txt, WORK/img/
  2. markdown  paragraphs, chapter headings, drop page numbers / repeated headers
  3. autofix   deterministic OCR fixes (ừ/ứ/ữ->tr, ỉ->l, sẻ->sẽ, ...)
  4. chunk     split by chapter (large chapters split at paragraph breaks) -> WORK/chunks/NNN.md
  5. proofread one assistant per chunk, in parallel, models assigned round-robin -> WORK/corr/NNN.jsonl
  6. apply     apply fixes whose "old" occurs exactly once; fixes that change digits are skipped
  7. build     pandoc -> EPUB with embedded Vietnamese-capable font and UTF-8 metadata

Commands:
  convert IN.pdf [-o OUT.epub] [--models m1,m2] [--workers N]   everything; proofreading via Anthropic API
  prepare IN.pdf [--work DIR]                                   steps 1-4 (then proofread with Claude Code subagents)
  proofread --work DIR [--models ...] [--workers N]             step 5 via Anthropic API (resumable)
  build --work DIR -o OUT.epub                                  steps 6-7
  selftest                                                      offline checks

Needs: poppler-utils (pdftotext, pdfimages, pdfinfo), pandoc, fontconfig;
`pip install anthropic` + ANTHROPIC_API_KEY only for the API proofreading step.
"""
import argparse, collections, concurrent.futures as cf, glob, html, json, os, re, shutil, subprocess, sys, time, unicodedata, zipfile

HERE = os.path.dirname(os.path.abspath(__file__))

# ---------------------------------------------------------------- Vietnamese syllables
TONES = {"\u0300", "\u0301", "\u0303", "\u0309", "\u0323"}
ONSETS = sorted("b c ch d đ g gh gi h k kh l m n ng ngh nh p ph qu r s t th tr v x".split(), key=len, reverse=True)
RIMES = set("""a ai ao au ay an ang anh am ap at ac ach ăn ăng ăm ăp ăt ăc âu ây ân âng âm âp ât âc
e eo en eng em ep et ec ê êu ên ênh êm êp êt êch êng i ia iu in inh im ip it ich iêu iên iêng iêm iêp iêt iêc
yêu yên yêm yêt yêng uyên uyêt o oi on ong om op ot oc oa oai oay oan oang oanh oam oap oat oac oach
oăn oăng oăm oăt oăc oe oeo oen oet oong ooc ô ôi ôn ông ôm ôp ôt ôc ơ ơi ơn ơm ơp ơt
u ua ui un ung um up ut uc uân uâng uât uây uê uêch uênh uy uya uyu uyn uynh uyt uych uơ
uôi uôn uông uôm uôt uôc ư ưa ưi ưu ưn ưng ưm ưt ưc ươi ươu ươn ương ươm ươp ươt ươc y""".split())


def valid(w):
    """True if w is a well-formed Vietnamese syllable."""
    d = unicodedata.normalize("NFD", w.lower())
    tones = [c for c in d if c in TONES]
    base = unicodedata.normalize("NFC", "".join(c for c in d if c not in TONES))
    if len(tones) > 1:
        return False
    if base in ("gi", "gin", "gip", "git", "gich"):
        return True
    for on in ONSETS + [""]:
        if not base.startswith(on):
            continue
        rime = base[len(on):]
        if rime not in RIMES:
            continue
        if on in ("k", "gh", "ngh") and rime[0] not in "ieêy":
            continue
        if on in ("c", "g", "ng") and rime[0] in "ieêy":
            continue
        if on == "qu" and rime.startswith("u"):
            continue
        if (rime[-1] in "ptc" or rime.endswith("ch")) and tones and tones[0] not in ("\u0301", "\u0323"):
            return False
        return True
    return False


def strip_marks(w):
    d = unicodedata.normalize("NFD", w.lower().replace("đ", "d"))
    return "".join(c for c in d if unicodedata.category(c) != "Mn")


def run(cmd, **kw):
    # pandoc turns non-ASCII command-line args into U+FFFD without a UTF-8 locale
    return subprocess.run(cmd, check=True, env=dict(os.environ, LANG="C.UTF-8", LC_ALL="C.UTF-8"), **kw)


def need(*tools):
    miss = [t for t in tools if not shutil.which(t)]
    if miss:
        sys.exit(f"Thiếu công cụ: {', '.join(miss)} (cài poppler-utils, pandoc, fontconfig)")

# ---------------------------------------------------------------- 1. extract
def extract(pdf, work):
    need("pdftotext", "pdfimages", "pdfinfo")
    os.makedirs(f"{work}/img", exist_ok=True)
    run(["pdftotext", "-layout", pdf, f"{work}/layout.txt"])
    run(["pdfimages", "-j", "-p", pdf, f"{work}/img/i"])
    info = subprocess.run(["pdfinfo", pdf], capture_output=True, text=True).stdout
    pages = int(re.search(r"Pages:\s+(\d+)", info).group(1))
    text = open(f"{work}/layout.txt", encoding="utf-8").read()
    if sum(c.isalpha() for c in text) < 60 * pages:
        sys.exit("PDF gần như không có lớp chữ (bản scan). Nhận dạng chữ trước:\n"
                 "  ocrmypdf -l vie --force-ocr IN.pdf IN_ocr.pdf\nrồi chạy lại với IN_ocr.pdf")
    m = re.search(r"^Title:\s*(.+)$", info, re.M)
    return m.group(1).strip() if m else ""

# ---------------------------------------------------------------- 2. markdown
HEAD = re.compile(r"^\W*((?:Chương|CHƯƠNG|Phần|PHẦN|Chapter|CHAPTER|Hồi|HỒI|Quyển|QUYỂN)\s+[\dIVXLC]+\b.*)$")
FRONT = {"LỜI GIỚI THIỆU", "NHỮNG LỜI KHEN NGỢI", "LỜI NÓI ĐẦU", "LỜI TỰA", "PHẦN MỞ ĐẦU", "MỞ ĐẦU", "DẪN NHẬP",
         "LỜI BẠT", "LỜI KẾT", "KẾT LUẬN", "PHỤ LỤC", "LỜI CẢM ƠN", "CHÚ THÍCH", "GHI CHÚ", "TÀI LIỆU THAM KHẢO"}
TOC_LINE = re.compile(r"(\.{3,}|\s{4,})\s*\d+\s*$")  # "Chương 1 ........ 15" in a printed table of contents


def is_upper(s):
    letters = [c for c in s if c.isalpha()]
    return bool(letters) and all(c.isupper() for c in letters)


def to_markdown(work, skip_cover_image=True):
    pages = open(f"{work}/layout.txt", encoding="utf-8").read().split("\f")
    # lines repeated on many pages = running headers / watermarks
    seen = collections.Counter(s for p in pages for s in {l.strip() for l in p.split("\n") if l.strip()})
    junk = {s for s, c in seen.items() if c >= max(5, 0.15 * len(pages)) and len(s) < 90}
    widths = sorted(len(l.rstrip()) for p in pages for l in p.split("\n") if l.strip())
    # ponytail: width heuristic for paragraph ends; may split a few paragraphs early
    short = 0.75 * widths[int(len(widths) * 0.9)] if widths else 60

    imgs = collections.defaultdict(list)
    for p in sorted(glob.glob(f"{work}/img/i-*.jpg")):
        pg = int(os.path.basename(p).split("-")[1])
        if not (skip_cover_image and pg == 1):
            imgs[pg].append(os.path.relpath(p, work))

    out, para = [], []
    prev, notes = "", False

    def flush():
        if para:
            out.append(html.escape(" ".join(para), quote=False).replace("*", r"\*").replace("#", r"\#"))
            para.clear()

    for n, page in enumerate(pages, 1):
        lines = page.split("\n")
        i = 0
        while i < len(lines):
            raw = lines[i].rstrip()
            i += 1
            s = raw.strip()
            if not s or s in junk or re.fullmatch(r"[-–—\s]*\d{1,4}[-–—\s]*", s):
                continue
            m = HEAD.match(s)
            if (m and len(s) < 120 and not TOC_LINE.search(s)) or (s.upper() in FRONT and len(s) < 40):
                flush()
                title = m.group(1) if m else s
                while m and i < len(lines) and lines[i].strip() and is_upper(lines[i].strip()) and len(lines[i].strip()) < 60:
                    title += " " + lines[i].strip()
                    i += 1
                out.append("# " + re.sub(r"\s*:\s*", ": ", title, count=1))
                notes = notes or s.upper() in ("CHÚ THÍCH", "GHI CHÚ")
                prev = ""
                continue
            if s.startswith("[←") and not notes:
                flush()
                out.append("# Chú thích")
                notes = True
            if raw.startswith("   ") or s.startswith("[←") or (prev and len(prev) < short and prev[-1] in ".?!”\"…:"):
                flush()
            para.append(s)
            prev = raw
        for p in imgs.get(n, []):
            flush()
            out.append(f"![]({p})")
    flush()
    return "\n\n".join(out) + "\n"

# ---------------------------------------------------------------- 3. autofix
# word -> (replacement, previous words that keep it, next words that keep it)
CONTEXT = {
    "ờ": ("ở", set(), set()), "sẻ": ("sẽ", {"chia"}, set()), "củng": ("cũng", set(), {"cố"}),
    "nhũng": ("những", {"tham"}, {"nhiễu", "lạm"}), "gỉ": ("gì", set(), {"sét"}), "sê": ("sẽ", set(), set()),
    "khỉ": ("khi", {"con", "loài"}, set()), "dược": ("được", set(), {"phẩm", "liệu", "sĩ"}),
    "dã": ("đã", {"hoang"}, {"man", "tâm", "chiến", "ngoại", "thú", "sử"}), "ồng": ("ông", set(), set()),
    "vói": ("với", set(), set()), "sụ": ("sự", set(), set()), "đố": ("đó", {"câu", "trò", "toán"}, {"kỵ", "chữ"}),
}
WORD = r"(?<![^\W\d_])%s(?![^\W\d_])"


def rule_fix(w):
    """Fix a non-syllable token from common OCR confusions (ừ/ứ/ữ = tr, ỉ = l)."""
    cands = []
    if w[0] in "ừứữ":
        cands.append("tr" + w[1:])
    if w[0] in "ỉỈ":
        cands.append(("l" if w[0] == "ỉ" else "L") + w[1:])
    return next((c for c in cands if valid(c)), None)


def autofix(text):
    log = []
    for w in set(re.findall(r"[^\W\d_]+", text)):
        if not valid(w) and (c := rule_fix(w)):
            text = re.sub(WORD % re.escape(w), c, text)
            log.append(f"{w}->{c}")
    words = list(re.finditer(r"[^\W\d_]+", text))
    out, last = [], 0
    for i, m in enumerate(words):
        w = m.group()
        if w.lower() not in CONTEXT:
            continue
        rep, keep_prev, keep_next = CONTEXT[w.lower()]
        prev = words[i - 1].group().lower() if i else ""
        nxt = words[i + 1].group().lower() if i + 1 < len(words) else ""
        if prev in keep_prev or nxt in keep_next:
            continue
        out += [text[last:m.start()], rep[0].upper() + rep[1:] if w[0].isupper() else rep]
        last = m.end()
        log.append(f"{prev} [{w}->{rep}] {nxt}")
    text = "".join(out) + text[last:]
    text = bigram_fix(text, log)
    text = re.sub(r"(?<![A-Z])([.!?][\"”]?\s+)([^\W\d_])", lambda m: m.group(1) + m.group(2).upper(), text)
    text = re.sub(r"(?m)^- ", "— ", text)  # review credits etc., not list items
    return text, log


def bigram_fix(text, log):
    """Swap a rare word for a same-letters/different-diacritics variant that the book's own bigrams strongly prefer."""
    toks = re.findall(r"[^\W\d_]+|[^\w\s]|\d+", text)
    low = [t.lower() for t in toks]
    freq, bi = collections.Counter(low), collections.Counter(zip(low, low[1:]))
    groups = collections.defaultdict(list)
    for w, c in freq.items():
        if c >= 20 and valid(w):
            groups[strip_marks(w)].append(w)
    repl = set()
    for i in range(1, len(low) - 1):
        w, p, n = low[i], low[i - 1], low[i + 1]
        orig = bi[(p, w)] + bi[(w, n)]
        if not toks[i][0].isalpha() or orig > 2:
            continue
        cands = [c for c in groups.get(strip_marks(w), []) if c != w and bi[(p, c)] >= 2 and bi[(c, n)] >= 2]
        best = max(cands, key=lambda c: bi[(p, c)] + bi[(c, n)], default=None)
        if best and bi[(p, best)] + bi[(best, n)] >= 10 * max(orig, 1) and freq[best] >= 5 * freq[w]:
            repl.add((p, w, n, best))
    for p, w, n, best in repl:
        pat = WORD % ("(%s)(\\s*)(%s)(\\s*)(%s)" % (re.escape(p), re.escape(w), re.escape(n)))

        def fix(m, best=best):
            o = m[3]
            new = best.upper() if o.isupper() and len(o) > 1 else (best[0].upper() + best[1:] if o[0].isupper() else best)
            return m[1] + m[2] + new + m[4] + m[5]
        text, k = re.subn(pat, fix, text, flags=re.I)
        if k:
            log.append(f"{p} [{w}->{best}] {n}")
    return text

# ---------------------------------------------------------------- 4. chunk
def chunk(md, max_chars=60000, min_chars=8000):
    idx = [m.start() for m in re.finditer(r"(?m)^# ", md)]
    bounds = sorted(set([0] + idx + [len(md)]))
    parts = [md[a:b] for a, b in zip(bounds, bounds[1:]) if md[a:b].strip()]
    merged = []
    for p in parts:  # glue small sections to their neighbour
        if merged and (len(p) < min_chars or len(merged[-1]) < min_chars) and len(merged[-1]) + len(p) <= max_chars:
            merged[-1] += p
        else:
            merged.append(p)
    out = []
    for p in merged:  # split big ones at paragraph breaks
        while len(p) > max_chars:
            cut = p.rfind("\n\n", 0, max_chars)
            cut = cut + 2 if cut > 0 else max_chars
            out.append(p[:cut])
            p = p[cut:]
        out.append(p)
    return out


def prepare(pdf, work, max_chars=60000):
    title = extract(pdf, work)
    md, log = autofix(to_markdown(work))
    open(f"{work}/book.md", "w", encoding="utf-8").write(md)
    open(f"{work}/autofix.log", "w", encoding="utf-8").write("\n".join(log) + "\n")
    shutil.rmtree(f"{work}/chunks", ignore_errors=True)
    os.makedirs(f"{work}/chunks")
    os.makedirs(f"{work}/corr", exist_ok=True)
    parts = chunk(md, max_chars)
    for i, p in enumerate(parts):
        open(f"{work}/chunks/{i:03d}.md", "w", encoding="utf-8").write(p)
    title = title or os.path.splitext(os.path.basename(pdf))[0].replace("_", " ")
    json.dump({"title": title, "chunks": len(parts)}, open(f"{work}/meta.json", "w", encoding="utf-8"), ensure_ascii=False)
    print(f"{len(parts)} phần, {len(re.findall(r'(?m)^# ', md))} tiêu đề, {len(log)} sửa tự động -> {work}/chunks/")

# ---------------------------------------------------------------- 5. proofread (API)
def parse_fixes(reply):
    fixes = []
    for line in reply.splitlines():
        line = line.strip().rstrip(",")
        if not (line.startswith("{") and '"old"' in line):
            continue
        try:
            f = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(f.get("old"), str) and isinstance(f.get("new"), str) and f["old"] != f["new"]:
            fixes.append({"old": f["old"], "new": f["new"]})
    return fixes


# USD per million tokens (input, output), Claude API list prices
PRICES = {"claude-opus-5-5": (4.0, 20.0), "claude-sonnet-5-5": (2.0, 10.0), "claude-haiku-5-5": (0.10, 0.50)}


def cost(model, tokens_in, tokens_out):
    p_in, p_out = PRICES.get(model, (0.0, 0.0))
    return (tokens_in * p_in + tokens_out * p_out) / 1e6


def estimate(work, models):
    """Rough pre-run estimate: Vietnamese text runs ~2.5 chars/token; fixes output ~15% of input."""
    # ponytail: heuristic ratios; exact numbers come from the API usage after the run
    prompt_chars = len(open(os.path.join(HERE, "proofread_prompt.md"), encoding="utf-8").read())
    total_in = total_out = usd = 0
    for i, p in enumerate(sorted(glob.glob(f"{work}/chunks/*.md"))):
        t_in = int((len(open(p, encoding="utf-8").read()) + prompt_chars) / 2.5)
        t_out = int(t_in * 0.15)
        total_in, total_out = total_in + t_in, total_out + t_out
        usd += cost(models[i % len(models)], t_in, t_out) if models else 0
    return {"tokens_in": total_in, "tokens_out": total_out, "usd": round(usd, 2)}


def usage(work):
    """Actual tokens and cost so far, from WORK/usage/NNN.json written after each chunk."""
    t_in = t_out = usd = 0
    for p in glob.glob(f"{work}/usage/*.json"):
        u = json.load(open(p, encoding="utf-8"))
        t_in, t_out, usd = t_in + u["in"], t_out + u["out"], usd + cost(u["model"], u["in"], u["out"])
    return {"tokens_in": t_in, "tokens_out": t_out, "usd": round(usd, 4)}


def proofread_one(client, model, path, out_path, prompt, cancel=None, retries=4):
    if cancel is not None and cancel.is_set():
        return None
    text = open(path, encoding="utf-8").read()
    msg = prompt.replace("{{CHUNK}}", text)
    for attempt in range(retries):
        try:
            with client.messages.stream(model=model, max_tokens=32000, messages=[{"role": "user", "content": msg}]) as s:
                final = s.get_final_message()
            break
        except Exception as e:  # rate limit / overload: back off and retry
            if attempt == retries - 1 or (cancel is not None and cancel.is_set()):
                raise
            print(f"  thử lại {os.path.basename(path)} sau lỗi {e.__class__.__name__}", file=sys.stderr)
            time.sleep(20 * (attempt + 1))
    reply = "".join(b.text for b in final.content if getattr(b, "type", "") == "text")
    fixes = [f for f in parse_fixes(reply) if text.count(f["old"]) == 1]
    stem = os.path.basename(path)[:-3]
    work = os.path.dirname(os.path.dirname(os.path.abspath(path)))
    os.makedirs(f"{work}/usage", exist_ok=True)
    json.dump({"model": model, "in": final.usage.input_tokens, "out": final.usage.output_tokens},
              open(f"{work}/usage/{stem}.json", "w", encoding="utf-8"))
    with open(out_path + ".tmp", "w", encoding="utf-8") as fh:  # write-then-rename: a half file never counts as done
        fh.writelines(json.dumps(f, ensure_ascii=False) + "\n" for f in fixes)
    os.replace(out_path + ".tmp", out_path)
    return len(fixes)


def proofread(work, models, workers, api_key=None, log=print, cancel=None):
    """Proofread every unfinished chunk in parallel (resumable); returns the number of failed chunks.
    `log` gets one progress line per event; setting the `cancel` threading.Event stops starting new chunks."""
    try:
        import anthropic
    except ImportError:
        sys.exit("Cần: pip install anthropic  và đặt ANTHROPIC_API_KEY")
    prompt = open(os.path.join(HERE, "proofread_prompt.md"), encoding="utf-8").read()
    client = anthropic.Anthropic(api_key=api_key) if api_key else anthropic.Anthropic()
    chunks = sorted(glob.glob(f"{work}/chunks/*.md"))
    todo = [(i, p, f"{work}/corr/{os.path.basename(p)[:-3]}.jsonl") for i, p in enumerate(chunks)]
    todo = [t for t in todo if not os.path.exists(t[2])]  # finished chunks are skipped
    log(f"Soát {len(todo)}/{len(chunks)} phần, {workers} trợ lý song song, model: {', '.join(models)}")
    failed = 0
    with cf.ThreadPoolExecutor(workers) as ex:
        # model chosen by chunk index, so a resumed run gives each chunk the same model
        futs = {ex.submit(proofread_one, client, models[i % len(models)], p, o, prompt, cancel): (p, models[i % len(models)])
                for i, p, o in todo}
        for f in cf.as_completed(futs):
            p, model = futs[f]
            try:
                n = f.result()
                if n is not None:
                    log(f"  {os.path.basename(p)} [{model}]: {n} sửa")
            except Exception as e:
                failed += 1
                log(f"  {os.path.basename(p)} [{model}] LỖI: {e}")
    if cancel is not None and cancel.is_set():
        log("Đã dừng. Các phần đã soát được giữ lại; bấm chạy tiếp để soát nốt.")
    elif failed:
        log(f"{failed} phần lỗi — chạy tiếp để thử lại các phần đó")
    return failed

# ---------------------------------------------------------------- 6-7. apply + build
def load_fixes(work):
    """All proposed fixes in book order: [{id: "NNN:i", chunk, old, new, auto_skip: reason or None}]."""
    out = []
    for path in sorted(glob.glob(f"{work}/chunks/*.md")):
        stem = os.path.basename(path)[:-3]
        text = open(path, encoding="utf-8").read()
        cp = f"{work}/corr/{stem}.jsonl"
        lines = open(cp, encoding="utf-8").read().splitlines() if os.path.exists(cp) else []
        for i, line in enumerate(lines):
            if not line.strip():
                continue
            f = json.loads(line)
            n = text.count(f["old"])
            why = ("đổi số/ngày" if re.findall(r"\d", f["old"]) != re.findall(r"\d", f["new"])
                   else None if n == 1 else f"khớp {n} chỗ")
            out.append({"id": f"{stem}:{i}", "chunk": stem, "old": f["old"], "new": f["new"], "auto_skip": why})
    return out


def apply_fixes(work, rejected=()):
    """Apply fixes except auto-skipped ones and those whose id is in `rejected`; writes book_final.md."""
    rejected = set(rejected)
    texts = {os.path.basename(p)[:-3]: open(p, encoding="utf-8").read() for p in sorted(glob.glob(f"{work}/chunks/*.md"))}
    skipped, applied = [], 0
    for f in load_fixes(work):
        why = f["auto_skip"] or ("người duyệt bỏ" if f["id"] in rejected else None)
        if not why and texts[f["chunk"]].count(f["old"]) != 1:  # an earlier fix in the chunk may have changed the text
            why = "không còn khớp"
        if why:
            skipped.append(f"{f['chunk']}\t{why}\t{f['old']!r} -> {f['new']!r}")
            continue
        texts[f["chunk"]] = texts[f["chunk"]].replace(f["old"], f["new"])
        applied += 1
    md = "".join(texts.values())
    open(f"{work}/book_final.md", "w", encoding="utf-8").write(md)
    open(f"{work}/skipped.log", "w", encoding="utf-8").write("\n".join(skipped) + "\n")
    print(f"Áp dụng {applied} sửa, bỏ qua {len(skipped)} (xem {work}/skipped.log)")
    return md


def find_font():
    """First installed serif family with Vietnamese coverage; returns (family, {""|"bold"|"italic"|"bolditalic": path})."""
    for fam in ("Liberation Serif", "DejaVu Serif", "Noto Serif"):
        out = subprocess.run(["fc-list", f":family={fam}", "file", "style"], capture_output=True, text=True).stdout
        files = {}
        for line in sorted(out.splitlines()):
            path, _, style = line.partition(":")
            st = style.lower()
            if any(x in st for x in ("condensed", "light", "thin", "black", "medium", "semi", "extra")):
                continue
            key = ("bold" if "bold" in st else "") + ("italic" if "italic" in st or "oblique" in st else "")
            files.setdefault(key, path.strip())
        if "" in files:
            return fam, files
    return None, {}


def build(work, out, title=None, author=None, cover=None, rejected=()):
    need("pandoc")
    apply_fixes(work, rejected)
    meta = json.load(open(f"{work}/meta.json", encoding="utf-8"))
    yaml = f"---\ntitle: {json.dumps(title or meta['title'], ensure_ascii=False)}\nlang: vi\n"
    yaml += (f"author: {json.dumps(author, ensure_ascii=False)}\n" if author else "") + "---\n"
    open(f"{work}/meta.yaml", "w", encoding="utf-8").write(yaml)  # metadata via file, never via argv
    fam, files = find_font()
    css = "".join(
        f'@font-face {{ font-family: "{fam}"; font-weight: {"bold" if "bold" in k else "normal"}; '
        f'font-style: {"italic" if "italic" in k else "normal"}; src: url("../fonts/{os.path.basename(p)}"); }}\n'
        for k, p in files.items())
    css += f"""body {{ font-family: {'"' + fam + '", ' if fam else ''}serif; line-height: 1.5; }}
p {{ text-indent: 1.5em; margin: 0 0 0.4em 0; text-align: justify; }}
h1 {{ text-align: center; font-size: 1.4em; margin: 1.5em 0 1em; }}
img {{ max-width: 100%; display: block; margin: 1em auto; }}
"""
    open(f"{work}/epub.css", "w", encoding="utf-8").write(css)
    cover = cover or next(iter(sorted(glob.glob(f"{work}/img/i-001-*.jpg"))), None)
    out = os.path.abspath(out)
    cmd = ["pandoc", "meta.yaml", "book_final.md", "-o", out, "--toc", "--split-level=1", "--css", "epub.css"]
    cmd += [f"--epub-embed-font={p}" for p in files.values()]
    if cover:
        cmd.append(f"--epub-cover-image={os.path.abspath(cover)}")
    run(cmd, cwd=work, stderr=subprocess.DEVNULL)
    z = zipfile.ZipFile(out)
    bad = sum(z.read(n).decode("utf-8").count("\ufffd") for n in z.namelist() if n.endswith((".xhtml", ".opf", ".ncx")))
    if bad:
        sys.exit(f"LỖI: EPUB có {bad} ký tự hỏng (U+FFFD)")
    print(f"Xong: {out} ({os.path.getsize(out) // 1024} KB, font: {fam or 'mặc định của máy đọc'})")

# ---------------------------------------------------------------- selftest
def selftest():
    assert all(valid(w) for w in "Trung Quốc người nghiêng giữa gì khuya thuyết quyền ký mỹ được giềng".split())
    assert not any(valid(w) for w in "Revieiv Kissinger cè ngé quu".split())
    assert rule_fix("ừường") == "trường" and rule_fix("ỉớn") == "lớn"
    t, _ = autofix("Ông ta ờ Hà Nội. chia sẻ ý kiến, củng cố và sẻ đi. tham nhũng")
    assert t == "Ông ta ở Hà Nội. Chia sẻ ý kiến, củng cố và sẽ đi. Tham nhũng", t
    parts = chunk("# A\n\n" + "x " * 100 + "\n\n# B\n\n" + ("đoạn văn dài. " * 50 + "\n\n") * 40, 5000, 500)
    assert all(len(p) <= 5000 for p in parts) and "".join(parts).count("# ") == 2
    assert parse_fixes('x\n{"old": "a b", "new": "a c"}\n{"old":"z","new":"z"}\nbad {') == [{"old": "a b", "new": "a c"}]
    print("selftest OK")

# ---------------------------------------------------------------- CLI
def main():
    ap = argparse.ArgumentParser(description="PDF -> EPUB (tiếng Việt), soát lỗi song song bằng nhiều model Claude")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def add_prepare(p):
        p.add_argument("pdf")
        p.add_argument("--work", help="thư mục làm việc (mặc định: <tên pdf>_work)")
        p.add_argument("--max-chars", type=int, default=60000, help="cỡ tối đa mỗi phần giao cho một trợ lý (ký tự)")

    def add_proofread(p):
        p.add_argument("--models", default="claude-sonnet-5-5",
                       help="model, cách nhau dấu phẩy; các phần được chia vòng tròn cho từng model")
        p.add_argument("--workers", type=int, default=8, help="số trợ lý chạy song song")

    def add_build(p, required):
        p.add_argument("-o", "--output", required=required)
        p.add_argument("--title")
        p.add_argument("--author")
        p.add_argument("--cover", help="ảnh bìa (mặc định: ảnh ở trang 1)")

    p = sub.add_parser("convert", help="chạy toàn bộ, soát bằng Anthropic API")
    add_prepare(p); add_proofread(p); add_build(p, False)
    p.add_argument("--no-proofread", action="store_true", help="bỏ bước soát bằng AI")
    add_prepare(sub.add_parser("prepare", help="bước 1-4: tách chữ, sửa tự động, chia phần"))
    p = sub.add_parser("proofread", help="bước 5: soát song song qua Anthropic API")
    p.add_argument("--work", required=True); add_proofread(p)
    p = sub.add_parser("build", help="bước 6-7: ghép sửa, xuất EPUB")
    p.add_argument("--work", required=True); add_build(p, True)
    sub.add_parser("selftest")
    a = ap.parse_args()

    if a.cmd == "selftest":
        return selftest()
    if a.cmd in ("convert", "prepare"):
        a.work = a.work or os.path.splitext(a.pdf)[0] + "_work"
        prepare(a.pdf, a.work, a.max_chars)
    if a.cmd == "proofread" or (a.cmd == "convert" and not a.no_proofread):
        proofread(a.work, [m.strip() for m in a.models.split(",") if m.strip()], a.workers)
    if a.cmd in ("convert", "build"):
        build(a.work, a.output or os.path.splitext(a.pdf)[0] + ".epub", a.title, a.author, a.cover)


if __name__ == "__main__":
    main()
