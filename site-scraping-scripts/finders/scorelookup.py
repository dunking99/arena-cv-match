"""The fixed scorer (relevance/score.py) as the finder pages use it: read a site's scores, run the scorer for one site.
   Each site's Score button writes its own file, relevance/scores_<site>.sqlite, because score.py replaces its whole output
   file on every run (running one site into scores.sqlite would wipe every other site's scores).
   A site's own file wins over the shared scores.sqlite. Reads are read-only and reload when the file changes."""
import json
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

REL = Path(__file__).resolve().parent.parent / "relevance"
SHARED_DB = REL / "scores.sqlite"
_CACHE = {}   # site key -> (file path, file stamp, {job id: score})
_RUNS = {}    # site key -> {"proc", "started", "log"}


def _file(key):
    own = REL / f"scores_{key}.sqlite"
    return own if own.exists() else SHARED_DB


def _site(key):
    f = _file(key) if key else None
    if not f or not f.exists():
        return {}
    stamp = f.stat().st_mtime
    hit = _CACHE.get(key)
    if hit and hit[0] == f and hit[1] == stamp:
        return hit[2]
    con = sqlite3.connect(f"file:{f.as_posix()}?mode=ro", uri=True)
    try:
        data = {str(j): s for j, s in con.execute("SELECT job_id, score FROM scores WHERE site=?", (key,))}
    finally:
        con.close()
    _CACHE[key] = (f, stamp, data)
    return data


def of(key, job_id):
    """score 0-100 for a page id like 'site|123', or None"""
    return _site(key).get(str(job_id).split("|", 1)[-1])


def why(key, job_id):
    """the breakdown behind one job's score: {score, band, confidence, reasons: [[points, text], ...]}, or None.
       The reasons are the ones score.py stored (relevance/score.py encode_reasons); they add up to the score."""
    f = _file(key) if key else None
    if not f or not f.exists():
        return None
    con = sqlite3.connect(f"file:{f.as_posix()}?mode=ro", uri=True)
    try:
        r = con.execute("SELECT score, band, confidence, reasons FROM scores WHERE site=? AND job_id=?",
                        (key, str(job_id).split("|", 1)[-1])).fetchone()
        if not r:
            return None
        texts = dict(con.execute("SELECT id, text FROM reason_text"))
    finally:
        con.close()
    reasons = []
    for item in (r[3] or "").split(","):
        if item:
            p, i = item.split(":")
            reasons.append([int(p), texts.get(int(i), "?")])
    return {"score": r[0], "band": r[1], "confidence": r[2], "reasons": reasons}


def _grouped(terms, limit=4):
    """{term: points} -> [(points, 'a, b, c, +N more')] biggest penalty/bonus first"""
    by = {}
    for t, p in terms.items():
        by.setdefault(p, []).append(t)
    out = []
    for p in sorted(by, key=lambda x: (-abs(x), x)):
        ts = by[p]
        out.append((p, ", ".join(ts[:limit]) + (f", +{len(ts) - limit} more" if len(ts) > limit else "")))
    return out


PROFILE = REL / "profile.json"
# how each editable number is shown, and its allowed range: fmt -> (shown as, low, high, whole numbers only)
FMT = {"sign": (lambda n: f"{n:+d}", -100, 100, True), "cap": (lambda n: f"cap {n}", 0, 100, True),
       "max": (lambda n: f"max {n}", 0, 100, True), "from": (lambda n: f"from {n}", 0, 100, True),
       "x": (lambda n: f"x{n:g}", 0, 1, False)}


def _get(d, path):
    for k in path:
        d = d[k]
    return d


def rules():
    """How score.py scores, read from relevance/profile.json (the one place its points live), as
       {sections: [{title, lines: [{pts, text, path?, value?, fmt?}]}]}. A line with a `path` is a number the
       "How it scores" tab lets you edit (save_rules); the rest (word lists) is shown only."""
    P = json.loads(PROFILE.read_text(encoding="utf-8"))

    def num(text, path, fmt):                      # an editable number
        v = _get(P, path)
        return {"pts": FMT[fmt][0](v), "text": text, "path": list(path), "value": v, "fmt": fmt}

    def note(pts, text):                           # shown only
        return {"pts": pts, "text": text}

    sg = lambda n: f"{n:+d}"
    fr, lv, pl, av, sec = P["field_rules"], P["level"], P["places"], P["avoid"], P["sectors"]
    fields = " / ".join(P["fields"])
    strong = "; ".join(f"{n}: " + ", ".join(f["title_strong"][:3]) for n, f in P["fields"].items())
    field = [num(f"strong word for {fields} in the title ({strong})", ["field_rules", "title_strong_points"], "sign"),
             num("weaker field word in the title", ["field_rules", "title_weak_points"], "sign")]
    field += [num(f"{k}+ different field words in the advert (best field counts)", ["field_rules", "description_points", k], "sign")
              for k in sorted(fr["description_points"], key=int)]
    field += [num("most the field part can give", ["field_rules", "max_points"], "max"),
              num(f"no clear field evidence (needs a strong title word or {fr.get('evidence_min_description_terms', 3)}+ different advert words)",
                  ["field_rules", "no_field_cap"], "cap")]
    level = [num(f"{n} in the title", ["level", "wanted_labels", n], "sign")
             for n, _ in sorted(lv["wanted_labels"].items(), key=lambda x: -x[1])]
    level += [note(sg(p), f"{t} in the title (junior hint)") for p, t in _grouped(lv["junior_hint_terms"])]
    level += [num("job is on a graduate job site", ["level", "graduate_site_points"], "sign"),
              num("advert has 1 graduate / entry level / early careers phrase", ["level", "description_points", "1"], "sign"),
              num("advert has 2+ of those phrases", ["level", "description_points", "2"], "sign"),
              num("advert says no experience needed", ["level", "no_experience_points"], "sign"),
              num(f"asks for up to {lv['max_years']} years' experience", ["level", "years_within_points"], "sign"),
              num(f"asks for {lv['max_years'] + 1}-{lv['max_years'] + 2} years' experience", ["level", "years_over_small_points"], "sign"),
              num(f"asks for more than {lv['max_years'] + 2} years' experience", ["level", "years_over_big_points"], "sign")]
    level += [note(sg(p), f"{t} in the title (sounds senior)") for p, t in _grouped(lv["soft_senior_terms"])]
    level += [num("graduate/junior word and a senior word in the same title", ["level", "senior_with_early_points"], "sign"),
              num("most the level part can give", ["level", "max_points"], "max")]
    place = [num("in the UK", ["places", "in_country_points"], "sign"),
             num("location unclear", ["places", "unclear_points"], "sign")]
    place += [num(f"preferred place ({w})", ["places", "preferred", w], "sign") for w in pl["preferred"]]
    place += [num("UK job outside the preferred places (remote jobs exempt; 0 = off)", ["places", "outside_preferred_points"], "sign")]
    sector = [num(f"{n} company", ["sectors", "liked", n], "sign") for n, _ in sorted(sec["liked"].items(), key=lambda x: -x[1])]
    sector += [num(f"{n} company", ["sectors", "disliked", n], "sign") for n, _ in sorted(sec["disliked"].items(), key=lambda x: x[1])]
    avoid = [note(sg(p), f"{t} in the title (job type you avoid)") for p, t in _grouped(av["title_terms"])]
    avoid += [num("multiply those by this when the title also has a strong field word", ["avoid", "field_title_factor"], "x")]
    avoid += [note(sg(p), f"{t} in the advert") for p, t in _grouped(av["description_terms"])]
    avoid += [num("most the avoid part can take off", ["avoid", "max_penalty"], "sign")]
    return {"sections": [
        {"title": "Field", "lines": field}, {"title": "Level", "lines": level}, {"title": "Place", "lines": place},
        {"title": "Company sector", "lines": sector}, {"title": "Avoid", "lines": avoid},
        {"title": "Hard filters", "lines": [num("not in the UK, or a clearly senior title (Director, AVP, CEO...): band No, never dropped. Score is capped at",
                                                ["hard_no_score_cap"], "cap")]},
        {"title": "Bands", "lines": [num("Strong", ["bands", "Strong"], "from"), num("Possible", ["bands", "Possible"], "from"),
                                      num("Weak", ["bands", "Weak"], "from"), note("below Weak", "No")]}]}


def save_rules(body):
    """Write edited numbers into profile.json. body = {changes: [{path, value}]}. Only numbers that rules() lists as
       editable are accepted, each within its range; the old file is kept as profile.json.bak. Returns {ok} or {error}."""
    allowed = {tuple(l["path"]): l["fmt"] for s in rules()["sections"] for l in s["lines"] if "path" in l}
    changes = body.get("changes") if isinstance(body, dict) else None
    if not isinstance(changes, list) or not changes:
        return {"error": "no changes"}
    P = json.loads(PROFILE.read_text(encoding="utf-8"))
    for c in changes:
        path, v = tuple(c.get("path") or ()), c.get("value")
        fmt = allowed.get(path)
        if not fmt:
            return {"error": f"not an editable number: {' / '.join(map(str, path))}"}
        _, lo, hi, whole = FMT[fmt]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not lo <= v <= hi or (whole and v != int(v)):
            return {"error": f"{' / '.join(map(str, path))}: needs {'a whole number' if whole else 'a number'} from {lo} to {hi}"}
        _get(P, path[:-1])[path[-1]] = int(v) if whole else v
    b = P["bands"]
    if not b["Strong"] > b["Possible"] > b["Weak"]:
        return {"error": "bands must go Strong > Possible > Weak"}
    tmp = PROFILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(P, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    PROFILE.with_suffix(".json.bak").write_bytes(PROFILE.read_bytes())
    tmp.replace(PROFILE)
    return {"ok": True, "saved": len(changes)}


def bands(key, rows):
    """[low, mid, high] counts over the listed jobs (low <50, mid 50-69, high 70+), or None when the site has no scores"""
    if not _site(key):
        return None
    b = [0, 0, 0]
    for j in rows:
        s = of(key, j["id"])
        if s is not None:
            b[0 if s < 50 else 1 if s < 70 else 2] += 1
    return b


def narrow(key, rows, minscore, sort):
    """the list after the score dropdown: jobs at or above minscore, and 'score_desc' / 'score_asc' order (unscored last).
       Returns (rows, True) when it sorted, so the caller skips its own sort."""
    if minscore:
        rows = [j for j in rows if (of(key, j["id"]) if of(key, j["id"]) is not None else -1) >= minscore]
    if sort not in ("score_desc", "score_asc"):
        return rows, False
    sign = -1 if sort == "score_desc" else 1
    rows = sorted(rows, key=lambda j: (of(key, j["id"]) is None, sign * (of(key, j["id"]) or 0)))
    return rows, True


def start(key):
    """run the scorer for this one site in the background; one run at a time per site"""
    if not key:
        return {"error": "this site has no scorer"}
    cur = _RUNS.get(key)
    if cur and cur["proc"].poll() is None:
        return status(key)
    out, log = REL / f"scores_{key}.sqlite", REL / f"scores_{key}.log"
    fh = open(log, "w", encoding="utf-8")
    proc = subprocess.Popen([sys.executable, "-u", str(REL / "score.py"), "--sites", key, "--out", str(out)],
                            stdout=fh, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, cwd=str(REL))
    _RUNS[key] = {"proc": proc, "started": time.time(), "log": log}
    return status(key)


def status(key):
    cur = _RUNS.get(key)
    if not cur:
        return {"running": False, "state": "idle"}
    code = cur["proc"].poll()
    try:
        last = [l for l in cur["log"].read_text(encoding="utf-8", errors="replace").splitlines() if l.strip()][-1:]
    except OSError:
        last = []
    return {"running": code is None, "state": "running" if code is None else ("done" if code == 0 else "failed"),
            "seconds": int(time.time() - cur["started"]), "last": last[0] if last else ""}
