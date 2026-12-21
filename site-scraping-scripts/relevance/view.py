"""Small viewer for relevance/scores.sqlite.  Standard library only (no Streamlit).

Run:   venv-mac/bin/python site-scraping-scripts/relevance/view.py        then open http://127.0.0.1:8512
       (--port N to use another port).  Read-only: it never changes scores.sqlite.  After a new score.py run,
       just reload the page."""
import argparse
import json
import os
import sqlite3
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

HERE = os.path.dirname(os.path.abspath(__file__))
DB = os.path.join(HERE, "scores.sqlite")
BANDS = ["Strong", "Possible", "Weak", "No"]
_cache = {"stamp": None, "texts": {}, "sites": {}}


def con():
    return sqlite3.connect(f"file:{DB}?mode=ro", uri=True)


def texts(c):
    stamp = os.path.getmtime(DB)
    if _cache["stamp"] != stamp:
        _cache["texts"] = dict(c.execute("SELECT id, text FROM reason_text"))
        _cache["sites"] = dict(c.execute("SELECT site, label FROM sites"))
        _cache["stamp"] = stamp
    return _cache["texts"]


def decode(code, tx):
    out = []
    for item in (code or "").split(","):
        if item:
            p, i = item.split(":")
            out.append([int(p), tx.get(int(i), "?")])
    return out


def where(q, skip_band=False):
    w, a = ["1=1"], []
    one = lambda k: (q.get(k) or [""])[0]
    if one("band") and not skip_band:
        w.append("band=?"); a.append(one("band"))
    if one("site"):
        w.append("site=?"); a.append(one("site"))
    if one("conf"):
        w.append("confidence=?"); a.append(one("conf"))
    if one("uk") == "uk":
        w.append("uk='UK'")
    elif one("uk") == "uk_unclear":
        w.append("uk!='Not UK'")
    if one("field"):
        w.append("field=?"); a.append(one("field"))
    if one("dups") != "1":
        w.append("dup=0")
    s = one("q").strip()
    if s:
        for word in s.split():
            w.append("(title LIKE ? OR company LIKE ? OR location LIKE ?)")
            a += [f"%{word}%"] * 3
    return " AND ".join(w), a


def api_jobs(q):
    c = con()
    try:
        tx = texts(c)
        w, a = where(q)
        off = int((q.get("offset") or ["0"])[0])
        lim = min(500, int((q.get("limit") or ["100"])[0]))
        total = c.execute(f"SELECT COUNT(*) FROM scores WHERE {w}", a).fetchone()[0]
        rows = c.execute(f"""SELECT site, job_id, title, company, location, job_url, score, band, confidence, reasons, uk,
                             sector, level, field, years, dup_count FROM scores WHERE {w}
                             ORDER BY score DESC, confidence='high' DESC, title LIMIT ? OFFSET ?""", a + [lim, off]).fetchall()
        sites = _cache["sites"]
        out = [{"site": r[0], "site_label": sites.get(r[0], r[0]), "job_id": r[1], "title": r[2], "company": r[3],
                "location": r[4], "url": r[5], "score": r[6], "band": r[7], "confidence": r[8], "reasons": decode(r[9], tx),
                "uk": r[10], "sector": r[11], "level": r[12], "field": r[13], "years": r[14], "dups": r[15]} for r in rows]
        wb, ab = where(q, skip_band=True)
        bands = dict(c.execute(f"SELECT band, COUNT(*) FROM scores WHERE {wb} GROUP BY band", ab).fetchall())
        return {"total": total, "rows": out, "bands": bands}
    finally:
        c.close()


def api_meta():
    c = con()
    try:
        texts(c)
        meta = dict(c.execute("SELECT key, value FROM meta"))
        sites = [{"site": s, "label": _cache["sites"].get(s, s), "n": n}
                 for s, n in c.execute("SELECT site, COUNT(*) FROM scores WHERE dup=0 AND band!='No' GROUP BY site ORDER BY 2 DESC")]
        fields = [f for (f,) in c.execute("SELECT DISTINCT field FROM scores WHERE field IS NOT NULL ORDER BY 1")]
        return {"meta": meta, "sites": sites, "fields": fields}
    finally:
        c.close()


PAGE = r"""<!DOCTYPE html>
<html lang="en"><head><meta charset="utf-8"><title>Job relevance</title>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
:root{--ink:#1d2430;--muted:#667085;--line:#e4e7ec;--bg:#f7f8fa;--strong:#0f7b45;--possible:#9a6700;--weak:#6b7280;--no:#b42318}
*{box-sizing:border-box}body{margin:0;font:14px/1.45 -apple-system,BlinkMacSystemFont,"Segoe UI",Roboto,sans-serif;color:var(--ink);background:var(--bg)}
header{background:#fff;border-bottom:1px solid var(--line);padding:14px 24px;position:sticky;top:0;z-index:2}
h1{font-size:18px;margin:0 0 2px}.sub{color:var(--muted);font-size:12px}
.filters{display:flex;flex-wrap:wrap;gap:8px;margin-top:10px;align-items:center}
select,input{font:inherit;padding:6px 8px;border:1px solid #d0d5dd;border-radius:6px;background:#fff}
input[type=search]{width:260px}label.chk{color:var(--muted);font-size:13px;display:flex;gap:4px;align-items:center}
.bands{display:flex;gap:6px;margin-top:10px;flex-wrap:wrap}
.bands button{font:inherit;border:1px solid #d0d5dd;background:#fff;border-radius:999px;padding:4px 12px;cursor:pointer}
.bands button.on{background:var(--ink);color:#fff;border-color:var(--ink)}
main{padding:16px 24px;max-width:1300px}
table{width:100%;border-collapse:collapse;background:#fff;border:1px solid var(--line);border-radius:8px;overflow:hidden}
th,td{text-align:left;padding:8px 10px;border-bottom:1px solid var(--line);vertical-align:top}
th{font-size:12px;color:var(--muted);font-weight:600;background:#fcfcfd}
tr.job{cursor:pointer}tr.job:hover{background:#f9fafb}
.score{font-weight:700;font-variant-numeric:tabular-nums;width:48px}
.band{font-size:12px;font-weight:600}.Strong{color:var(--strong)}.Possible{color:var(--possible)}.Weak{color:var(--weak)}.No{color:var(--no)}
.conf{font-size:12px;color:var(--muted)}.t{font-weight:600}.c{color:var(--muted);font-size:13px}
tr.detail td{background:#fbfcfd;padding:10px 16px 14px}
ul.reasons{margin:0;padding:0;list-style:none;font-size:13px}ul.reasons li{padding:2px 0;display:flex;gap:10px}
.pts{width:36px;text-align:right;font-variant-numeric:tabular-nums;font-weight:600}.pos{color:var(--strong)}.neg{color:var(--no)}.zero{color:var(--muted)}
.facts{color:var(--muted);font-size:12px;margin-top:8px}a{color:#1d4ed8}
.pager{display:flex;gap:10px;align-items:center;margin:12px 0;color:var(--muted)}
.pager button{font:inherit;padding:5px 12px;border:1px solid #d0d5dd;border-radius:6px;background:#fff;cursor:pointer}
</style></head><body>
<header>
  <h1>Job relevance</h1><div class="sub" id="meta"></div>
  <div class="bands" id="bands"></div>
  <div class="filters">
    <input type="search" id="q" placeholder="Search title, company, place">
    <select id="site"><option value="">All sites</option></select>
    <select id="field"><option value="">Any field</option></select>
    <select id="conf"><option value="">Any confidence</option><option value="high">High (full advert)</option><option value="medium">Medium</option><option value="low">Low (title only)</option></select>
    <select id="uk"><option value="">All places</option><option value="uk_unclear">UK + unclear</option><option value="uk">UK only</option></select>
    <label class="chk"><input type="checkbox" id="dups"> show duplicates</label>
  </div>
</header>
<main>
  <div class="pager" id="pager1"></div>
  <table><thead><tr><th>Score</th><th>Job</th><th>Place</th><th>Site</th><th></th></tr></thead><tbody id="rows"></tbody></table>
  <div class="pager" id="pager2"></div>
</main>
<script>
const S={band:"Strong",offset:0,limit:100};
const $=id=>document.getElementById(id);
const esc=s=>String(s??"").replace(/[&<>"]/g,c=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;"}[c]));
async function meta(){
  const m=await (await fetch("api/meta")).json();
  $("meta").textContent=`Profile: ${m.meta.profile_name} · scored ${m.meta.scored_at} · click a row for its reasons`;
  for(const s of m.sites){const o=document.createElement("option");o.value=s.site;o.textContent=`${s.label} (${s.n.toLocaleString()} not No)`;$("site").append(o)}
  for(const f of m.fields){const o=document.createElement("option");o.value=f;o.textContent=f;$("field").append(o)}
}
function params(){const p=new URLSearchParams();for(const k of ["band"])if(S[k])p.set(k,S[k]);
  for(const k of ["q","site","field","conf","uk"])if($(k).value)p.set(k,$(k).value);if($("dups").checked)p.set("dups","1");
  p.set("offset",S.offset);p.set("limit",S.limit);return p}
async function load(){
  const d=await (await fetch("api/jobs?"+params())).json();
  const b=$("bands");b.innerHTML="";
  for(const name of ["Strong","Possible","Weak","No",""]){const n=name?(d.bands[name]||0):Object.values(d.bands).reduce((a,x)=>a+x,0);
    const x=document.createElement("button");x.textContent=`${name||"All bands"} ${n.toLocaleString()}`;x.className=S.band===name?"on":"";
    x.onclick=()=>{S.band=name;S.offset=0;load()};b.append(x)}
  const tb=$("rows");tb.innerHTML="";
  for(const r of d.rows){
    const tr=document.createElement("tr");tr.className="job";
    tr.innerHTML=`<td class="score">${r.score}<div class="band ${r.band}">${r.band}</div></td>
      <td><div class="t">${esc(r.title)}</div><div class="c">${esc(r.company)}</div></td>
      <td class="c">${esc((r.location||"").slice(0,60))}</td>
      <td class="c">${esc(r.site_label)}<div class="conf">${r.confidence} confidence</div></td>
      <td>${r.url?`<a href="${esc(r.url)}" target="_blank" rel="noopener" onclick="event.stopPropagation()">open</a>`:""}</td>`;
    const dt=document.createElement("tr");dt.className="detail";dt.hidden=true;
    const li=r.reasons.map(([p,t])=>`<li><span class="pts ${p>0?"pos":p<0?"neg":"zero"}">${p?(p>0?"+":"")+p:""}</span><span>${esc(t)}</span></li>`).join("");
    dt.innerHTML=`<td></td><td colspan="4"><ul class="reasons">${li}</ul><div class="facts">
      Level: ${esc(r.level||"-")} · field: ${esc(r.field||"-")} · experience asked: ${r.years??"not stated"} · company sector: ${esc(r.sector||"-")} · place: ${esc(r.uk)}
      ${r.dups?` · also on ${r.dups} other site(s)`:""} · ${esc(r.site)} ${esc(r.job_id)}</div></td>`;
    tr.onclick=()=>{dt.hidden=!dt.hidden};tb.append(tr,dt)}
  for(const id of ["pager1","pager2"]){const p=$(id);const from=d.total?S.offset+1:0,to=Math.min(S.offset+S.limit,d.total);
    p.innerHTML=`<button ${S.offset?"":"disabled"} data-d="-1">Previous</button><span>${from.toLocaleString()}-${to.toLocaleString()} of ${d.total.toLocaleString()}</span><button ${to<d.total?"":"disabled"} data-d="1">Next</button>`;
    p.querySelectorAll("button").forEach(x=>x.onclick=()=>{S.offset=Math.max(0,S.offset+S.limit*+x.dataset.d);load();window.scrollTo(0,0)})}
}
let tm;$("q").oninput=()=>{clearTimeout(tm);tm=setTimeout(()=>{S.offset=0;load()},300)};
for(const k of ["site","field","conf","uk","dups"])$(k).onchange=()=>{S.offset=0;load()};
meta().then(load);
</script></body></html>"""


class H(BaseHTTPRequestHandler):
    def send(self, body, ctype="application/json; charset=utf-8", code=200):
        b = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(b)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        u = urlparse(self.path)
        try:
            if u.path in ("/", "/index.html"):
                self.send(PAGE, "text/html; charset=utf-8")
            elif u.path == "/api/meta":
                self.send(json.dumps(api_meta()))
            elif u.path == "/api/jobs":
                self.send(json.dumps(api_jobs(parse_qs(u.query))))
            else:
                self.send('{"error":"not found"}', code=404)
        except Exception as e:  # show the problem instead of a blank page
            self.send(json.dumps({"error": str(e)}), code=500)

    def log_message(self, *a):
        pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8512)
    args = ap.parse_args()
    if not os.path.exists(DB):
        sys.exit(f"{DB} not found: run score.py first")
    srv = ThreadingHTTPServer(("127.0.0.1", args.port), H)
    print(f"Job relevance viewer: http://127.0.0.1:{args.port}", flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
