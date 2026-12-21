# Job Finder for Prospects: the same local web app as ../finder (Bright Network) and ../finder_unihub, showing the
# Prospects jobs.
#
# Run:  python ../server.py prospects        (then open http://127.0.0.1:8508)
# The page needs nothing installed (Python's standard library only) and reads prospects/prospects_jobs.sqlite read-only.
# The "Update jobs" button runs prospects/prospects_full.py (a copy of prospects.py, which is unchanged), which needs the `requests` package (in venv-mac / venv).
#
# Everything site-specific is in the SITE block below; the rest is the same in finder_prospects, finder_targetjobs and
# finder_milkround.
# Run by ../server.py, which executes this file inside itself (so ROOT, UNK, clean, JOBS etc. are available).

# =============================================================== SITE: Prospects
LABEL = "Prospects"
SOURCE = "prospects"
PORT = int(os.environ.get("FINDER_PORT", "8508"))
SITE_DIR = ROOT / "prospects"
DB_PATH = Path(os.environ.get("PROSPECTS_DB") or SITE_DIR / "prospects_jobs.sqlite")
USER_DB = Path(os.environ.get("FINDER_USER_DB") or ROOT.parent / "user_data" / "user_prospects.sqlite")   # your ratings, kept apart from the other finders'
SCRAPER = SITE_DIR / "prospects_full.py"   # copy of prospects.py that also updates stored jobs' closing dates from the list
LOGO_SCRIPT = SITE_DIR / "prospects_logos.py"   # one request per company: the employer profile, or a job page if the profile is empty
NEEDS_CHROME = False
DEFAULT_RATE_TYPES = ["Graduate scheme", "Graduate job"]
TOTAL_RE = r"^(\d+) matching jobs on Prospects"            # the site's own count, printed by prospects.py
COUNTS_RE = r"New jobs saved: (\d+)\s+Refreshed: (\d+)"   # prospects.py prints no [new]/[refreshed] per job: read the summary
ALL_UK = 10                                               # a job listed in this many regions or more is shown as "Across the UK"


def cap(s):
    return s[:1].upper() + s[1:] if s else s


def site_extras(con):
    """Read once per load: the site's own sector tags and the list of jobs live at the last full run."""
    tags = {}
    try:
        for jid, facet, value in con.execute("select job_id, facet, value from job_tags where facet in ('sector','type')"):
            tags.setdefault((jid, facet), []).append(cap(value))
    except sqlite3.Error:
        pass
    try:
        live = {r[0] for r in con.execute("select job_id from job_order")}
    except sqlite3.Error:
        live = set()
    return {"tags": tags, "live": live}


def row_to_job(r, ex):
    """One database row -> what the page shows. Prospects keeps its extras in raw_record (the API item and the job
    page's JobPosting) and in the job_tags / job_order tables."""
    try:
        raw = json.loads(r["raw_record"] or "{}")
    except ValueError:
        raw = {}
    api, jp = raw.get("api") or {}, raw.get("job_posting") or {}
    jid = str(r["job_id"])
    jtype = cap((api.get("typeOfJob") or {}).get("text") or "")
    types = ex["tags"].get((jid, "type")) or ([jtype] if jtype else [])
    places = [p.strip() for p in clean(r["location"]).split(";") if p.strip()]
    location = f"Across the UK ({len(places)} regions)" if len(places) >= ALL_UK else ", ".join(places)
    emp = jp.get("employmentType")
    emp = emp if isinstance(emp, list) else [emp] if emp else []
    gone = bool(ex["live"]) and jid not in ex["live"]
    return {
        "location": location,
        "loc": "Across the UK" if len(places) >= ALL_UK else ("Several places" if len(places) > 1 else (places[0] if places else "")),
        "types": types,
        "sectors": sorted(ex["tags"].get((jid, "sector")) or []),
        "contract": ", ".join(cap(str(e).replace("-", " ").lower()) for e in emp),
        "commences": "",
        "deadline_text": "Recruiting all year" if api.get("continuousRecruitment") else "",
        "gone": gone,
        "gone_note": "Not in Prospects' list at the last full update: probably taken down." if gone else "",
    }


def update_form():
    """The options the Update panel offers (sent to the page)."""
    have = {}
    for j in JOBS:
        for t in j["types"]:
            have[t] = have.get(t, 0) + 1
    return {"types": [{"name": t, "have": n} for t, n in sorted(have.items())]}


def build_command(o):
    """Page options -> the prospects.py command line. A run with no type, keyword or limit is a full run: it also
    refreshes the list of live jobs (job_order) and, when anything is new, the sector/region/type tags."""
    cmd = [sys.executable, "-X", "utf8", "-u", str(SCRAPER), "--delay", str(o["delay"])]
    for t in o["types"]:
        cmd += ["--type", t.lower()]
    if o["keyword"]:
        cmd += ["--keyword", o["keyword"]]
    if o["limit"]:
        cmd += ["--limit", str(o["limit"])]
    if o["mode"] == "all":
        cmd.append("--force")
    return cmd


def build_logo_command(o):
    """Page options -> the prospects_logos.py command line (its own pause and company limit)."""
    cmd = [sys.executable, "-X", "utf8", "-u", str(LOGO_SCRIPT)]
    if o["logo_limit"]:
        cmd += ["--limit", str(o["logo_limit"])]
    return cmd


def parse_options(body, num):
    valid = {t for j in JOBS for t in j["types"]}
    return {"types": [t for t in (body.get("types") or []) if t in valid],
            "keyword": str(body.get("keyword") or "").strip()[:100],
            "limit": num("limit", 0, 0, 100000),
            "delay": max(0.25, min(10.0, float(body.get("delay") or 0.25))),
            "mode": "all" if body.get("mode") == "all" else "new",
            "backup": bool(body.get("backup", True)),
            "logos": body.get("logos") if body.get("logos") in ("after", "only") else "none",
            "logo_limit": num("logo_limit", 0, 0, 100000)}


def is_full(o):
    return not o["types"] and not o["keyword"] and not o["limit"]
# =============================================================== end of SITE
