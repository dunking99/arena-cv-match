"""All Jobs: every open job from the All Sites sites on one page, filtered by the categories in categories.py.

Run:  python server.py        (then open http://127.0.0.1:8524; All Sites starts it and shows it as its first tab)
Needs nothing installed. It keeps NO copy of the data: it loads each site finder's own server.py and uses that
finder's own rules for reading its database (read-only) and for deciding which jobs are still open. A job's
description is asked from the site's finder when you open the job. It re-reads a site after that site is updated.

Your Love / Like / Okay / No ratings are saved here and relevance/learn.py turns them into the Match score on each job.
"""
import importlib.util
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.request
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import scorelookup, logolookup   # the fixed scorer and company logos, shared with the site finders
import categories
from description_tags import description_tags

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
STATIC = HERE / "static"
sys.path.insert(0, str(ROOT))
import live_reload
sys.path.append(str(ROOT / "brightnetwork"))
import apply_link
PORT = int(os.environ.get("FINDER_PORT", "8524"))
sys.path.append(str(ROOT))
import uk_filter                                   # the location rules the browse dashboard uses
sys.path.append(str(ROOT / "relevance"))
try:
    import learn                                   # the learning scorer; the page still works without it
except Exception as e:
    learn = None
    print(f"  Learning is off: {type(e).__name__}: {e}")

UK_SITES = {"nhsjobs", "nhsscotland", "jobsgopublic", "public_bodies", "w4mp"}     # these sites only list UK jobs
PLACES = {}                                        # place -> [UK rows, foreign rows], learned once
# British towns the rules take for foreign ones (checked against the adverts, 30 Nov)
UK_TOWNS = {"boston", "castle cary", "irvine", "malvern", "media city", "melrose", "stamford", "washington"}


def learn_places():
    """which bare place names are UK, learned from the browse database if it is there"""
    db = ROOT / "jobs_browse.sqlite"
    rows = []
    if db.exists():
        con = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)
        rows = con.execute("select location, count(*) from jobs group by location").fetchall()
        con.close()
    PLACES.update(uk_filter.learn(rows))


def where(key, j):
    """UK / Not UK / Unclear. eFinancialCareers records the country; elsewhere the location text decides."""
    if key in UK_SITES:
        return "UK"
    if j.get("country"):
        return "UK" if j["country"] == "United Kingdom" else "Not UK"
    if j["location"].strip().lower() in UK_TOWNS:
        return "UK"
    return uk_filter.classify(j["location"], PLACES)

# source key (also what the Apply Desk uses), folder in finders/ (or the site name for finders/server.py), finder port
SITES = [("bright", "bright", 8505), ("unihub", "unihub", 8506), ("prospects", "prospects", 8508),
         ("targetjobs", "targetjobs", 8509), ("milkround", "milkround", 8510),
         ("efinancialcareers", "efinancialcareers", 8511), ("nhsjobs", "nhsjobs", 8520),
         ("nhsscotland", "nhsscotland", 8521), ("jobsgopublic", "jobsgopublic", 8522),
         ("public_bodies", "public_bodies", 8523),
         ("prosple", "prosple", 8527), ("giveagradago", "giveagradago", 8526), ("gradfind", "gradfind", 8525),
         ("w4mp", "w4mp", 8528), ("civilservice", "civilservice", 8529), ("policy_orgs", "policy_orgs", 8530),
         ("jobteaser", "jobteaser", 8531)]
DESK_KEY = {"bright": "brightnetwork"}          # the Apply Desk's name for a source, where it differs
LABEL = {"bright": "Bright Network", "unihub": "UniHub", "prospects": "Prospects", "targetjobs": "TARGETjobs",
         "milkround": "Milkround", "efinancialcareers": "eFinancialCareers", "nhsjobs": "NHS Jobs",
         "nhsscotland": "NHS Scotland Jobs", "jobsgopublic": "Jobs Go Public", "public_bodies": "Public bodies",
         "prosple": "Prosple", "giveagradago": "Give a Grad a Go", "gradfind": "GradFind",
         "w4mp": "W4MP", "civilservice": "Civil Service Jobs", "policy_orgs": "Policy organisations",
         "jobteaser": "JobTeaser"}

MODS, BY_SITE, STORED, SIGNS = {}, {}, {}, {}
# relevance scores (relevance/score.py): read through scorelookup, which uses each site's own scores_<site>.sqlite first
SCORE_KEY = {"bright": "brightnetwork", "unihub": "unihub", "prospects": "prospects", "targetjobs": "targetjobs",
             "milkround": "milkround", "efinancialcareers": "efinancialcareers", "nhsjobs": "nhsjobs",
             "nhsscotland": "nhsscotland", "jobsgopublic": "jobsgopublic", "public_bodies": "public_bodies",
             "prosple": "prosple", "giveagradago": "giveagradago", "gradfind": "gradfind", "w4mp": "w4mp",
             "civilservice": "civilservice", "policy_orgs": "policy_orgs", "jobteaser": "jobteaser"}


# "Score all": the fixed scorer on every site, one after the other, each into its own scores_<site>.sqlite
SCORE_ALL = {"running": False, "i": 0, "n": 0, "site": "", "failed": [], "t0": 0, "last": ""}
def _score_all(keys):
    for i, (k, sk) in enumerate(keys):
        SCORE_ALL.update(i=i, site=LABEL[k])
        scorelookup.start(sk)
        while True:
            st = scorelookup.status(sk)
            SCORE_ALL["last"] = st.get("last", "")
            if not st.get("running"):
                break
            time.sleep(1)
        if st.get("state") != "done":
            SCORE_ALL["failed"].append(LABEL[k])
    SCORE_ALL.update(running=False, i=len(keys), site="")

def score_all_start(_b=None):
    if not SCORE_ALL["running"]:
        keys = [(k, SCORE_KEY[k]) for k, _, _ in SITES if SCORE_KEY.get(k)]
        SCORE_ALL.update(running=True, i=0, n=len(keys), failed=[], t0=time.time(), last="")
        threading.Thread(target=_score_all, args=(keys,), daemon=True).start()
    return 200, score_all_status()

def score_all_status():
    return {k: SCORE_ALL[k] for k in ("running", "i", "n", "site", "failed", "last")} | {"seconds": int(time.time() - SCORE_ALL["t0"]) if SCORE_ALL["t0"] else 0}


def score_of(j):
    """(score, band) for one job, or (None, None) when it has none. Band from the score (Strong 70+, Possible 50+, Weak 30+)."""
    s = scorelookup.of(SCORE_KEY.get(j.get("key")), j["id"])
    return (None, None) if s is None else (s, "Strong" if s >= 70 else "Possible" if s >= 50 else "Weak" if s >= 30 else "No")


JOBS, BY_ID = [], {}
TODAY = date.today().isoformat()
LOCK = threading.Lock()


# the learning scorer: one object, replaced whole after every change so readers never see half an update
LEARNED = {"model": None, "ratings": {}, "keys": set(), "forgotten": set(), "stamp": None}
LEARN_LOCK = threading.RLock()


def relearn():
    """read your ratings and work the points out again"""
    global LEARNED
    if not learn:
        return
    with LEARN_LOCK:
        try:
            ratings = learn.load_ratings()
            missing = {r["id"]: BY_ID[r["id"]] for r in ratings if not r["job"] and r["id"] in BY_ID}
            if missing:                                   # rated on another dashboard: keep a copy of the job
                learn.add_snapshots(missing)
                ratings = learn.load_ratings()
            forgotten = learn.load_forgotten()
            LEARNED = {"model": learn.learn(ratings, forgotten), "ratings": {r["id"]: r for r in ratings},
                       "keys": {learn.same_job(r["job"]) for r in ratings if r["job"]},
                       "forgotten": forgotten, "stamp": ratings_stamp()}
        except Exception as e:
            print(f"  Could not learn from your ratings: {type(e).__name__}: {e}")


def ratings_stamp():
    try:
        return learn.USER_DB.stat().st_mtime_ns
    except OSError:
        return None


def module(key, folder):
    """the site finder's server.py, loaded under its own name (it does not start a server when imported)"""
    own = ROOT / "finders" / folder / "server.py"
    spec = importlib.util.spec_from_file_location("finder_site_" + key, own if own.is_file() else ROOT / "finders" / "server.py")
    mod = importlib.util.module_from_spec(spec)
    mod.SITE_KEY = folder
    spec.loader.exec_module(mod)
    return mod


def signature(mod):
    """changes when the site's database or its record of the last full update changes"""
    paths = list(getattr(mod, "SITES", {}).values()) if not hasattr(mod, "DB_PATH") else [mod.DB_PATH]
    full = getattr(mod, "FULL_RUN", None) or (Path(paths[0]).parent / "last_full_run.json")
    out = []
    for p in [*paths, full]:
        try:
            out.append(Path(p).stat().st_mtime)
        except OSError:
            out.append(0)
    return tuple(out)


def described(key, j):
    """-> (the site's own job type words, the extra ones, the job's main facts including our categories)"""
    terms = list(j.get("types") or ([j["type"]] if j.get("type") else []))
    extra = [j["jobtype"]] if j.get("jobtype") else []
    if key == "nhsscotland":
        extra += list(j.get("sectors") or [])          # where NHS Scotland keeps "Work Placement"
    return terms, extra, {"title": j["title"], "company": j["company"], "location": j["location"],
                          "types": categories.categorise(key, j["title"], terms + extra),
                          "uk": where(key, j), "site": LABEL[key]}


def slim(key, mod, rows):
    """the open jobs of one site, keeping only what the list and the filters need"""
    mod.TODAY = TODAY
    out = []
    # Bright Network's finder has no is_open(): there a job is closed only once its closing date has passed
    is_open = getattr(mod, "is_open", lambda j: not (j["closing"] and j["closing"] < TODAY))
    for j in rows:
        if not is_open(j):
            continue
        terms, extra, facts = described(key, j)
        site = facts["site"]
        row = facts | {
            "id": j["id"], "key": key, "loc": j.get("loc") or j["location"], "salary": j["salary"],
            "posted": j["posted"], "closing": j["closing"], "deadline_text": j.get("deadline_text", ""),
            "first_seen": j.get("first_seen", ""), "terms": terms + [t for t in extra if t not in terms],
            "url": j.get("url", ""), "apply_url": j.get("apply_url", ""),
            "_search": " ".join([j["title"], j["company"], j["location"], site]).lower(),
            "_sort_date": j["posted"] or j.get("first_seen", ""),
        }
        row["_f"] = learn.features(row) if learn else frozenset()
        out.append(row)
    return out


def load_site(key, folder):
    try:
        if key not in MODS:
            mod = MODS[key] = module(key, folder)          # importing already reads the jobs once
            sign, rows = signature(mod), mod.JOBS
        else:
            mod = MODS[key]
            sign, rows = signature(mod), mod.load_jobs()
        BY_SITE[key] = slim(key, mod, rows)
        if learn:                                          # older ratings need a copy of the job, even a closed one
            missing = {r["id"] for r in learn.load_ratings() if not r["job"]}
            found = {j["id"]: described(key, j)[2] for j in rows if j["id"] in missing}
            if found:
                learn.add_snapshots(found)
        STORED[key], SIGNS[key] = len(rows), sign
        mod.JOBS, mod.BY_ID = [], {}                       # free the full copy
        print(f"  {LABEL[key]}: {len(BY_SITE[key]):,} open of {STORED[key]:,}")
    except Exception as e:                                 # one broken site must not take the page down
        print(f"  {LABEL[key]}: could not load ({type(e).__name__}: {e})")


def publish():
    global JOBS, BY_ID
    rows = [j for key, _, _ in SITES for j in BY_SITE.get(key, [])]
    rows.sort(key=lambda j: j["_sort_date"], reverse=True)
    rows.sort(key=lambda j: not j["_sort_date"])           # unknown dates last
    JOBS, BY_ID = rows, {j["id"]: j for j in rows}


def refresh():
    """load everything once, then re-read a site when it changes (or everything when the day changes)"""
    global TODAY
    global learn
    learn_places()
    if learn:
        try:
            learn.setup()
        except Exception as e:
            print(f"  Learning is off: {type(e).__name__}: {e}")
            learn = None
    for key, folder, _ in SITES:
        load_site(key, folder)
        publish()                                          # sites appear as they load
        relearn()
    print(f"Ready: {len(JOBS):,} open jobs")
    while True:
        time.sleep(3)
        if learn and ratings_stamp() != LEARNED["stamp"]:  # rated on another dashboard, or synced from the PC
            relearn()
        new_day = date.today().isoformat() != TODAY
        TODAY = date.today().isoformat()
        for key, folder, _ in SITES:
            if new_day or key not in MODS or signature(MODS[key]) != SIGNS.get(key):
                load_site(key, folder)
                publish()


def counts(rows, key, order=None):
    out = {}
    for j in rows:
        for v in (j[key] if isinstance(j[key], list) else [j[key]]):
            if v:
                out[v] = out.get(v, 0) + 1
    if order:
        return [(n, out[n]) for n in order if n in out]
    return sorted(out.items(), key=lambda kv: (-kv[1], kv[0]))


def logo_fields(company):
    e = logolookup._entry(company)
    return {"logo": e.get("file", ""), "logo_plain": bool(e.get("plain")), "logo_fill": bool(e.get("fill")),
            "logo_box": bool(e.get("box")), "logo_crop": e.get("crop"), "logo_size": e.get("size")}


def summary(j):
    state = LEARNED
    mine = state["ratings"].get(j["id"])
    return {k: j[k] for k in ("id", "site", "title", "company", "location", "salary", "posted", "closing",
                              "deadline_text", "types", "first_seen")} | {
        "sector": j["site"], "type": j["types"][0], "gone": False, "has_desc": True,
        "rating": mine["label"] if mine else "", "reasons": mine["reasons"] if mine else [],
        "match": state["model"].score(j["_f"]) if state["model"] else None,
        "score": score_of(j)[0], "band": score_of(j)[1]} | logo_fields(j["company"])


def filtered(params):
    """the jobs the filters show -> (rows, the facet counts' pool and tests)"""
    g = lambda k, d="": (params.get(k) or [d])[0]
    words = g("q").strip().lower().split()
    types, sites, locs = set(params.get("type", [])), set(params.get("site", [])), set(params.get("location", []))
    min_score = int(g("minscore") or g("min_score") or 0)
    pool = [j for j in JOBS if all(w in j["_search"] for w in words)] if words else JOBS
    uk_only = g("uk", "1") == "1"                 # hides only the jobs known to be outside the UK
    everywhere = pool
    if uk_only:
        pool = [j for j in pool if j["uk"] != "Not UK"]
    has_type = lambda j: not types or any(t in types for t in j["types"])
    has_site = lambda j: not sites or j["site"] in sites
    has_loc = lambda j: not locs or j["loc"] in locs
    rows = [j for j in pool if has_type(j) and has_site(j) and has_loc(j)]
    if min_score:                                  # jobs with no score are left out when a minimum is set
        rows = [j for j in rows if score_of(j)[0] is not None and score_of(j)[0] >= min_score]
    hidden = sum(1 for j in everywhere if j["uk"] == "Not UK" and has_type(j) and has_site(j) and has_loc(j)) if uk_only else 0
    return rows, pool, hidden, (has_type, has_site, has_loc)


def query(params):
    g = lambda k, d="": (params.get(k) or [d])[0]
    sort, offset, limit = g("sort", "newest"), int(g("offset", "0") or 0), min(int(g("limit", "80") or 80), 200)
    rows, pool, hidden, (has_type, has_site, has_loc) = filtered(params)
    model = LEARNED["model"]
    if sort == "match" and model:                  # ties stay newest first
        rows = sorted(rows, key=lambda j: -model.points(j["_f"]))
    elif sort in ("score", "score_desc", "score_asc"):     # unscored jobs always last
        sign = 1 if sort == "score_asc" else -1
        rows = sorted(rows, key=lambda j: (score_of(j)[0] is None, sign * (score_of(j)[0] or 0)))
    elif sort == "closing":
        rows = sorted(rows, key=lambda j: (not j["closing"], j["closing"] or "9999"))
    elif sort == "company":
        rows = sorted(rows, key=lambda j: (j["company"].lower() or "~", j["title"].lower()))
    elif sort == "title":
        rows = sorted(rows, key=lambda j: j["title"].lower())
    loading = [LABEL[k] for k, _, _ in SITES if k not in BY_SITE]
    return {
        "total": len(rows), "all": sum(STORED.values()), "closed_hidden": 0,
        "jobs": [summary(j) for j in rows[offset:offset + limit]],
        # each filter's counts ignore its own ticks, so you can see what ticking adds
        "types": counts([j for j in pool if has_site(j) and has_loc(j)], "types", categories.ORDER),
        "sites": counts([j for j in pool if has_type(j) and has_loc(j)], "site"),
        "locations": counts([j for j in pool if has_type(j) and has_site(j)], "loc"),
        "bands": bands(rows), "soon": soon(rows),
        "sectors": [], "today": TODAY, "loading": loading, "uk_hidden": hidden,
    }


def bands(rows):
    """{"b": [<50, 50-69, 70+]} over the listed jobs, or None when none has a score"""
    b, any_ = [0, 0, 0], False
    for j in rows:
        s = score_of(j)[0]
        if s is not None:
            any_ = True
            b[0 if s < 50 else 1 if s < 70 else 2] += 1
    return {"b": b} if any_ else None


def soon(rows):
    """jobs closing within 7 days"""
    last = (date.fromisoformat(TODAY) + timedelta(days=7)).isoformat()
    return sum(1 for j in rows if j["closing"] and TODAY <= j["closing"] <= last)


def detail(j):
    port = next(p for k, _, p in SITES if k == j["key"])
    full = {}
    try:   # the description lives in the site's own finder
        with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/job?id={quote(j['id'])}", timeout=8) as r:
            full = json.load(r)
    except Exception:
        pass
    jid = j["id"].split("|", 1)[1]
    return summary(j) | {
        "description": full.get("description", ""), "url": full.get("url") or j["url"],
        "apply_url": full.get("apply_url") or "", "contract": full.get("contract", ""),
        "commences": full.get("commences", ""), "gone_note": full.get("gone_note", ""),
        "last_seen": full.get("last_seen", ""), "terms": j["terms"],
        "desc_tags": description_tags(full.get("description", "")),
        "desk_key": f"{DESK_KEY.get(j['key'], j['key'])}:{jid}",
        "why": LEARNED["model"].why(j["_f"]) if LEARNED["model"] else [],
    }


def want_link(body):
    """the employer's link for a Bright Network job, fetched the first time you do something with the job"""
    j = BY_ID.get(str(body.get("id", "")))
    if not j or j["key"] != "bright":
        return 404, {}
    return 200, {"url": apply_link.get(j["id"].split("|", 1)[1])}


def ask(params):
    """the next 25 jobs worth rating, following the filters"""
    state = LEARNED
    if not state["model"]:
        return {"jobs": []}
    rows = [j for j in filtered(params)[0] if j["id"] not in state["ratings"]]
    everything = [j for j in JOBS if j["id"] not in state["ratings"]]
    return {"jobs": [summary(j) for j in learn.queue(rows, everything, state["model"], state["keys"])]}


def learned_list():
    """what it has learned, strongest first, and what you told it to forget"""
    state = LEARNED
    model = state["model"]
    if not model:
        return {"on": False}
    line = lambda d, w: {"key": d, "name": learn.NAMES.get(d, d.split(":", 1)[1]), "kind": d.split(":", 1)[0],
                         "points": int(round(w)), "ratings": model.counts[d]}
    lines = sorted((line(d, w) for d, w in model.weights.items() if abs(w) >= 0.5),
                   key=lambda x: (-abs(x["points"]), x["name"]))
    marks = [r["label"] for r in state["ratings"].values()]
    return {"on": True, "ratings": {k: marks.count(k) for k in ("love", "like", "okay", "no")},
            "up": [x for x in lines if x["points"] > 0][:40], "down": [x for x in lines if x["points"] < 0][:40],
            "forgotten": [line(d, 0) for d in sorted(state["forgotten"])]}


def rate(body):
    """save (or clear) one rating -> (status, answer)"""
    jid, label, reasons = body.get("id"), body.get("label"), body.get("reasons") or []
    if label not in ("love", "like", "okay", "no", "") or not isinstance(reasons, list) \
            or not all(isinstance(r, str) and r in learn.REASONS for r in reasons):
        return 400, {"error": "unknown rating"}
    with LEARN_LOCK:
        old = LEARNED["ratings"].get(jid) if isinstance(jid, str) else None
        job = BY_ID.get(jid) if isinstance(jid, str) else None
        job = job or (old["job"] if old else None)      # a rating can be changed after its job has closed
        if not job:
            return 404, {"error": "unknown job"}
        if label in ("love", "like"):
            reasons = [r for r in reasons if r == "level"]      # the only "but" a liked job can have
        learn.save_rating(jid, label, reasons, job)
        relearn()
    return 200, {"ok": True, "rating": label}


def forget(body):
    feature, on = body.get("feature"), body.get("on", True)
    with LEARN_LOCK:
        model = LEARNED["model"]
        if not isinstance(feature, str) or not model or not (feature in model.counts or feature in LEARNED["forgotten"]):
            return 404, {"error": "unknown detail"}
        learn.set_forgotten(feature, bool(on))
        relearn()
    return 200, {"ok": True}


MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp", ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2", ".svg": "image/svg+xml"}
STARTED = str(time.time())


def version():
    m = max([f.stat().st_mtime for f in STATIC.rglob("*") if f.is_file() and f.suffix in (".html", ".css", ".js")] or [0])
    return STARTED + "-" + str(m)


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def json(self, obj):
        self.send(200, json.dumps(obj).encode(), "application/json")

    def do_GET(self):
        u = urlparse(self.path)
        qs = parse_qs(u.query)
        if u.path == "/api/jobs":
            if "limit" in qs and qs["limit"] == ["1"] and len(qs) == 1:   # the All Sites tab counter
                return self.json({"total": sum(1 for j in JOBS if j["uk"] != "Not UK"), "all": sum(STORED.values())})
            return self.json(query(qs))
        if u.path == "/api/queue":
            return self.json(ask(qs))
        if u.path == "/api/learned":
            return self.json(learned_list())
        if u.path == "/api/score/status":
            return self.json(score_all_status())
        if u.path == "/api/score/rules":
            return self.json(scorelookup.rules())
        if u.path == "/api/score/why":
            j = BY_ID.get((qs.get("id") or [""])[0])
            return self.json(scorelookup.why(SCORE_KEY.get(j["key"]), j["id"]) if j else None)
        if u.path.startswith("/logos/"):
            f = logolookup.logo_path(unquote(u.path[len("/logos/"):]))
            if f:
                return self.send(200, f.read_bytes(), MIME.get(f.suffix.lower(), "application/octet-stream"))
        if u.path == "/api/version":
            return self.json({"v": version()})
        if u.path == "/api/job":
            j = BY_ID.get((qs.get("id") or [""])[0])
            return self.json(detail(j)) if j else self.send(404, b"{}", "application/json")
        rel = "index.html" if u.path in ("/", "") else u.path.lstrip("/")
        f = (STATIC / rel).resolve()
        if STATIC.resolve() in f.parents and f.is_file():
            return self.send(200, f.read_bytes(), MIME.get(f.suffix, "application/octet-stream"))
        self.send(404, b"Not found", "text/plain")

    def do_POST(self):
        path = urlparse(self.path).path
        action = {"/api/rate": rate, "/api/forget": forget, "/api/apply-link": want_link, "/api/score/rules": lambda b: (200, scorelookup.save_rules(b)), "/api/score/start": score_all_start}.get(path)
        length = int(self.headers.get("Content-Length") or 0)
        # JSON only: another website open in your browser cannot send that here without permission it never gets
        if not action or (not learn and path not in ("/api/apply-link", "/api/score/rules", "/api/score/start")) or self.headers.get_content_type() != "application/json" or not 0 < length <= 20000:
            return self.send(400, b"{}", "application/json")
        try:
            body = json.loads(self.rfile.read(length))
            if not isinstance(body, dict):
                raise ValueError("not an object")
            code, answer = action(body)
        except ValueError:
            code, answer = 400, {"error": "bad request"}
        except Exception as e:
            print(f"  Could not save: {type(e).__name__}: {e}")
            code, answer = 500, {"error": "could not save"}
        self.send(code, json.dumps(answer).encode(), "application/json")


if __name__ == "__main__":
    live_reload.watch(busy=lambda: False)
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Handler)
    threading.Thread(target=refresh, daemon=True).start()
    print(f"Job Finder (all jobs) running at http://127.0.0.1:{PORT}  (Ctrl+C to stop)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
