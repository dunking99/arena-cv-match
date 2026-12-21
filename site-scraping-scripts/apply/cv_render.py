"""Tailored one-page CV from apply/me/cv.json, by rules only (it never writes new text).

  cv_render.py SITE:JOB_ID [--cv path/to/cv.json] [--html-only]    writes apply/cv_out/<site>_<job_id>.pdf (and .html)

What "tailored" means here:
  - summary: the drafted cv_summary for this job if there is one, else the summaries entry with the most words in common
    with the job advert
  - each bullet slot: of its variants, the one with most words in common with the advert (+ the job's cv_focus words)
  - skills: the same, per skills line
  - items inside a section are re-ordered by relevance only if that section says "reorder": true
  - one A4 page: font size steps down (10.5pt -> 9pt); if it still does not fit, the least relevant bullets are dropped
PDF: headless Google Chrome with a throw-away profile (never Alex's own Chrome).
"""
import argparse
import html
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CV_JSON = Path(os.environ.get("DESK_CV") or HERE / "me" / "cv.json")
OUT = HERE / "cv_out"
CHROME = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"

STOP = set("""a an and are as at be been but by can for from has have in into is it its of on or our that the their this to was
were will with we you your they them who what when which while also about across all any more most other over such than then
there these those through under up very within without work working role team teams use using used new each per via based""".split())


def words(text):
    out = set()
    for w in re.findall(r"[a-z][a-z0-9+#&-]{2,}", (text or "").lower()):
        w = w.strip("-&")
        if w in STOP or len(w) < 3:
            continue
        if len(w) > 4 and w.endswith("s") and not w.endswith("ss"):
            w = w[:-1]
        out.add(w)
    return out


class Matcher:
    def __init__(self, job_text, focus):
        self.job = words(job_text)
        self.focus = [f.lower().strip() for f in (focus or []) if f and f.strip()]
        self.focus_words = set().union(*[words(f) for f in self.focus]) if self.focus else set()

    def score(self, text):
        w = words(text)
        low = (text or "").lower()
        s = len(w & self.job) + 3 * len(w & self.focus_words)
        s += sum(2 for f in self.focus if " " in f and f in low)       # whole phrases count extra
        return s

    def best(self, variants):
        """(index, score) of the best variant; ties keep the first (Alex's default wording)."""
        best_i, best_s = 0, -1
        for i, v in enumerate(variants):
            s = self.score(v)
            if s > best_s:
                best_i, best_s = i, s
        return best_i, max(best_s, 0)


def load_cv(path=None):
    p = Path(path or CV_JSON)
    if not p.exists():
        raise FileNotFoundError(f"No CV file yet: {p}")
    return json.loads(p.read_text(encoding="utf-8"))


def tailor(cv, job_text, summary=None, focus=None):
    """The chosen CV content as plain data (no HTML). Every text in it comes from cv.json or the given summary."""
    m = Matcher(job_text, focus)
    if summary and summary.strip():
        summ, summ_from = summary.strip(), "drafted for this job"
    else:
        sums = cv.get("summaries") or {}
        if sums:
            names = list(sums)
            i, _ = m.best([sums[n] for n in names])
            summ, summ_from = sums[names[i]], f"summary '{names[i]}'"
        else:
            summ, summ_from = "", "none"
    sections = []
    for sec in cv.get("sections") or []:
        items = []
        for pos, it in enumerate(sec.get("items") or []):
            bullets = []
            for slot, variants in enumerate(it.get("bullets") or []):
                if isinstance(variants, str):
                    variants = [variants]
                if not variants:
                    continue
                i, s = m.best(variants)
                bullets.append({"text": variants[i], "score": s, "slot": slot, "variant": i, "of": len(variants)})
            rel = sum(b["score"] for b in bullets) + m.score(" ".join(str(it.get(k, "")) for k in ("org", "role")))
            items.append({**{k: it.get(k, "") for k in ("org", "role", "place", "dates")}, "bullets": bullets, "rel": rel, "pos": pos})
        if sec.get("reorder"):
            items.sort(key=lambda x: (-x["rel"], x["pos"]))
        sections.append({"title": sec.get("title", ""), "items": items, "reorder": bool(sec.get("reorder"))})
    skills = []
    for sk in cv.get("skills") or []:
        v = sk.get("variants") or []
        if isinstance(v, str):
            v = [v]
        if v:
            i, _ = m.best(v)
            skills.append({"label": sk.get("label", ""), "text": v[i]})
    return {"header": cv.get("header") or {}, "summary": summ, "summary_from": summ_from, "sections": sections, "skills": skills}


CSS = """
@page{size:A4;margin:0}
*{box-sizing:border-box}
html,body{margin:0;padding:0}
body{font-family:"Charter","Georgia","Times New Roman",serif;color:#1d1d1f;font-size:%(fs)spt;line-height:1.28;
  -webkit-print-color-adjust:exact;print-color-adjust:exact}
.page{width:210mm;min-height:297mm;padding:12mm 14mm 10mm;background:#fff;margin:0 auto}
h1{font-size:2.05em;font-weight:700;letter-spacing:.01em;margin:0;text-align:center}
.contact{text-align:center;font-size:.93em;margin:3px 0 7px;color:#333}
.contact span+span:before{content:"  \\00b7  ";color:#888;white-space:pre}
.summary{margin:0 0 4px;text-align:justify}
h2{font-size:1.02em;font-weight:700;text-transform:uppercase;letter-spacing:.09em;margin:8px 0 3px;padding-bottom:1.5px;border-bottom:.8px solid #1d1d1f}
.item{margin:0 0 4px;break-inside:avoid}
.row{display:flex;justify-content:space-between;gap:12px}
.org{font-weight:700}
.place,.dates{white-space:nowrap}
.dates{font-style:normal}
.role{font-style:italic}
ul{margin:1px 0 0;padding-left:15px}
li{margin:0 0 1px;text-align:left}
.skills p{margin:0 0 2px}
.skills b{font-weight:700}
"""


def render_html(t, font_pt=10.5):
    e = html.escape
    h = t["header"]
    contact = [h.get(k) for k in ("location", "phone", "email", "linkedin") if h.get(k)]
    out = [f"<!DOCTYPE html><html><head><meta charset='utf-8'><title>{e(h.get('name', 'CV'))}</title>",
           f"<style>{CSS % {'fs': font_pt}}</style></head><body><div class='page'>",
           f"<h1>{e(h.get('name', ''))}</h1>",
           "<div class='contact'>" + "".join(f"<span>{e(c)}</span>" for c in contact) + "</div>"]
    if t["summary"]:
        out.append(f"<p class='summary'>{e(t['summary'])}</p>")
    for sec in t["sections"]:
        if not sec["items"]:
            continue
        out.append(f"<h2>{e(sec['title'])}</h2>")
        for it in sec["items"]:
            out.append("<div class='item'><div class='row'>"
                       f"<span class='org'>{e(it['org'])}</span><span class='place'>{e(it['place'])}</span></div>")
            if it["role"] or it["dates"]:
                out.append(f"<div class='row'><span class='role'>{e(it['role'])}</span><span class='dates'>{e(it['dates'])}</span></div>")
            if it["bullets"]:
                out.append("<ul>" + "".join(f"<li>{e(b['text'])}</li>" for b in it["bullets"]) + "</ul>")
            out.append("</div>")
    if t["skills"]:
        out.append("<h2>Skills</h2><div class='skills'>")
        out += [f"<p><b>{e(s['label'])}:</b> {e(s['text'])}</p>" if s["label"] else f"<p>{e(s['text'])}</p>" for s in t["skills"]]
        out.append("</div>")
    out.append("</div></body></html>")
    return "\n".join(out)


def pdf_pages(path):
    data = Path(path).read_bytes()
    return len(re.findall(rb"/Type\s*/Page(?![a-zA-Z])", data))


def html_to_pdf(html_path, pdf_path):
    if not os.path.exists(CHROME):
        raise RuntimeError("Google Chrome not found at " + CHROME)
    prof = tempfile.mkdtemp(prefix="cv_chrome_")
    try:
        r = subprocess.run([CHROME, "--headless=new", "--disable-gpu", "--no-first-run", "--no-default-browser-check",
                            f"--user-data-dir={prof}", "--no-pdf-header-footer", f"--print-to-pdf={pdf_path}",
                            Path(html_path).resolve().as_uri()], capture_output=True, text=True, timeout=90)
    finally:
        shutil.rmtree(prof, ignore_errors=True)
    if not os.path.exists(pdf_path):
        raise RuntimeError("Chrome made no PDF: " + (r.stderr or "")[-400:])


def drop_one(t):
    """Remove the least relevant bullet (never the first bullet of an item). False if nothing is left to drop."""
    cands = [(b["score"], -si, -ii, -bi) for si, s in enumerate(t["sections"]) for ii, it in enumerate(s["items"])
             for bi, b in enumerate(it["bullets"]) if bi > 0]
    if not cands:
        return False
    _, si, ii, bi = min(cands)
    t["sections"][-si]["items"][-ii]["bullets"].pop(-bi)
    return True


def safe_name(key):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", key.replace(":", "_", 1))[:150]


def build(key, job_text, summary=None, focus=None, cv_path=None, out_dir=None, pdf=True):
    """Returns dict(html, html_path, pdf_path, pages, font, dropped, tailored). Writes <out>/<site>_<job_id>.html/.pdf."""
    cv = load_cv(cv_path)
    t = tailor(cv, job_text, summary, focus)
    out_dir = Path(out_dir or OUT)
    out_dir.mkdir(parents=True, exist_ok=True)
    base = out_dir / safe_name(key)
    hp, pp = base.with_suffix(".html"), base.with_suffix(".pdf")
    if not pdf:
        doc = render_html(t)
        hp.write_text(doc, encoding="utf-8")
        return {"html": doc, "html_path": str(hp), "pdf_path": None, "pages": None, "font": 10.5, "dropped": 0, "tailored": t}
    dropped, pages = 0, None
    for _ in range(40):
        for fs in (10.5, 10, 9.5, 9):
            doc = render_html(t, fs)
            hp.write_text(doc, encoding="utf-8")
            if pp.exists():
                pp.unlink()
            html_to_pdf(hp, pp)
            pages = pdf_pages(pp)
            if pages <= 1:
                return {"html": doc, "html_path": str(hp), "pdf_path": str(pp), "pages": pages, "font": fs, "dropped": dropped, "tailored": t}
        if not drop_one(t):
            break
        dropped += 1
    res = {"html": doc, "html_path": str(hp), "pdf_path": str(pp), "pages": pages, "font": 9, "dropped": dropped, "tailored": t}
    if pages is not None and pages > 1:
        res["warning"] = f"CV is {pages} pages, not 1"
        res["oversize"] = True
    return res


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("key")
    ap.add_argument("--cv")
    ap.add_argument("--job-text", help="file with the advert text (default: read it from the job's source database)")
    ap.add_argument("--html-only", action="store_true")
    a = ap.parse_args()
    if a.job_text:
        text, summ, focus = Path(a.job_text).read_text(encoding="utf-8"), None, None
    else:
        sys.path.insert(0, str(HERE))
        import desk
        j = desk.job_text_for(a.key)
        text, summ, focus = j["text"], j["summary"], j["focus"]
    r = build(a.key, text, summ, focus, a.cv, pdf=not a.html_only)
    print(f"HTML: {r['html_path']}")
    if r["pdf_path"]:
        print(f"PDF:  {r['pdf_path']}  ({r['pages']} page, font {r['font']}pt, {r['dropped']} bullets dropped to fit)")
        if r.get("pages") and r["pages"] > 1:
            print(f"WARNING: CV is {r['pages']} pages (could not fit on 1 page even at 9pt and after dropping bullets!)", file=sys.stderr)


if __name__ == "__main__":
    main()
