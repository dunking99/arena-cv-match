"""Learning job scorer: learns what you like from your Love / Like / Okay / No ratings. No AI, standard library only.

Every job starts at 50. Each job is split into details (title words, company, industry, job type, senior title, town,
area). Your ratings give points to details; a job's score is 50 plus the points of its details. Nothing is stored
except your ratings (user_data/user.sqlite), so the points are always worked out fresh from them.

    venv-mac/bin/python site-scraping-scripts/relevance/learn.py selftest     checks the rules on made-up jobs
    venv-mac/bin/python site-scraping-scripts/relevance/learn.py report       how well it predicts your own ratings

The combined Jobs page (finder_combined/server.py) uses this file. The older score (score.py) is separate.
"""
import json
import math
import os
import random
import re
import sqlite3
import sys
from collections import Counter, namedtuple
from contextlib import closing
from datetime import date, datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
SCRIPTS = HERE.parent
sys.path.insert(0, str(HERE))

from score import key_of, load_sectors  # noqa: E402  (also puts site-scraping-scripts on the path)
import browse_terms  # noqa: E402
import level_rules  # noqa: E402

# ---------------------------------------------------------------------------------------------- settings
START = 50                       # every job's score before it has learned anything
TARGET = {"love": 40, "like": 22, "okay": 5, "no": -35}
TAGGED = {"okay": -15, "no": -35}     # when you tap a reason: only that group of details learns
MIN_RATINGS = 3                  # a detail needs this many ratings before it counts
RIDGE = 3.0                      # bigger = more cautious
CAP = 15.0                       # most one detail can move a score
HALF_LIFE_DAYS = 180             # an old rating counts half as much after this long

# reason button -> which kinds of detail it teaches
REASONS = {"place": ("town", "area"), "role": ("word",), "industry": ("industry",), "company": ("company",),
           "level": ("type", "senior"), "pay": (), "just": ()}

# title words that say the level or the date, not the role (level is learned from job type instead)
NOT_ROLE = set("graduate internship placement trainee apprentice junior jr entry level scheme programme program "
               "job role opportunity vacancy january february march april may june july august september october "
               "november december spring summer autumn winter".split())
NATIONS = {"england", "scotland", "wales", "northern ireland"}
NOT_A_TOWN = NATIONS | {
    "", "_unknown_", "uk", "united kingdom", "great britain", "various", "various locations", "nationwide", "remote",
    "hybrid", "multiple locations", "location not specified", "east midlands", "west midlands", "east of england",
    "north east", "north west", "south east", "south west", "yorkshire and the humber"}

SECTORS = {}                     # company (lower case) -> sector
NAMES = {}                       # detail -> how to show it


def setup():
    """load company sectors, and learn from the whole job table which title words are really place names"""
    SECTORS.update(load_sectors())
    db = SCRIPTS / "jobs_browse.sqlite"
    if db.exists():
        with closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)) as con:
            rows = con.execute("select title, location from jobs").fetchall()
        browse_terms.setup([r[0] or "" for r in rows], [r[1] or "" for r in rows])


# ---------------------------------------------------------------------------------------------- details
def _detail(kind, value, shown):
    key = sys.intern(f"{kind}:{value}")
    NAMES.setdefault(key, shown)
    return key


def town_of(location):
    """'London, ENG, UK' -> 'London'. 'England, West Midlands, Staffordshire, Stoke-on-Trent' -> 'Stoke-on-Trent'."""
    first = re.sub(r"\([^)]*\)?", " ", (location or "").split(";")[0].split("|")[0])
    parts = [p.strip() for p in first.split(",") if p.strip()]
    if len(parts) > 2 and parts[0].lower() in NATIONS:
        parts = parts[::-1]                         # written biggest-first: the town is last
    for p in parts:
        low = " ".join(p.lower().split())
        if low not in NOT_A_TOWN and not low.startswith("across ") and not any(c.isdigit() for c in low):
            return " ".join(p.split())
    return ""


def features(job):
    """the details of one job. job needs: title, company, location, types (job type names), uk"""
    title, company, location = job.get("title") or "", (job.get("company") or "").strip(), job.get("location") or ""
    out = []
    for term in browse_terms.terms(title):
        if not NOT_ROLE.intersection(term.split()):
            out.append(_detail("word", term, term))
    if company and company != "_unknown_":
        plain = " ".join(re.sub(r"\b(ltd|limited|plc|llp)\b|[.,]", " ", company.lower()).split())
        if plain:
            out.append(_detail("company", plain, company))
        for sector in SECTORS.get(company.lower(), "").split(" / "):
            if sector and sector != "Unsorted":
                out.append(_detail("industry", sector, sector + " (industry)"))
    for t in job.get("types") or []:
        if t != "Other":
            out.append(_detail("type", t, t))
    if level_rules.has_label(title, "Experienced"):
        out.append(_detail("senior", "title", "senior job title"))
    town = town_of(location)
    if town and town.lower() != "london":       # London is already an area: do not count it twice
        out.append(_detail("town", town.lower(), town))
    low = location.lower()
    area = ("Abroad" if job.get("uk") == "Not UK" else "Remote" if "remote" in low else
            "London" if "london" in low else "Rest of UK" if job.get("uk") == "UK" else "")
    if area:
        out.append(_detail("area", area, area if area == "London" else area + " (area)"))
    return frozenset(out)


# ---------------------------------------------------------------------------------------------- learning
def utc_now():
    return datetime.now(timezone.utc).replace(tzinfo=None)       # ratings are stamped in UTC


Row = namedtuple("Row", "target details base weight")     # base: also uses the shared "how you rate in general" level


def rows_for(label, reasons, details, age_days=0):
    """one rating -> the rows it teaches (none when it teaches nothing)"""
    if label not in TARGET:
        return []
    weight = 0.5 ** (max(age_days, 0) / HALF_LIFE_DAYS)
    of = lambda kinds: frozenset(d for d in details if d.split(":", 1)[0] in kinds)
    if label in ("love", "like"):
        if "level" not in reasons:
            return [Row(TARGET[label], details, True, weight)]
        level = of(REASONS["level"])        # good job, wrong level: the level goes down, everything else goes up
        rows = [Row(TARGET[label], details - level, True, weight)]
        return rows + [Row(TAGGED["no"], level, False, weight)] if level else rows
    if not reasons:
        return [Row(TARGET[label], details, True, weight)]
    if "just" in reasons:
        return []
    used = of({k for r in reasons for k in REASONS.get(r, ())})
    return [Row(TAGGED[label], used, False, weight)] if used else []


class Model:
    def __init__(self, weights=None, counts=None):
        self.weights, self.counts = weights or {}, counts or Counter()

    def points(self, details):
        return sum(self.weights.get(d, 0.0) for d in details)

    def score(self, details):
        return int(round(min(100, max(0, START + self.points(details)))))

    def why(self, details, limit=5):
        """the biggest reasons behind a score: [(name, points)]"""
        parts = sorted(((self.weights.get(d, 0.0), d) for d in details), key=lambda p: (-abs(p[0]), p[1]))
        return [(NAMES.get(d, d), int(round(w))) for w, d in parts if abs(w) >= 0.5][:limit]


def fit(rows, forgotten=()):
    """ridge regression, one detail at a time until nothing moves"""
    counts = Counter(d for r in rows for d in r.details)
    members = {d: [] for d, n in counts.items() if n >= MIN_RATINGS}
    for i, r in enumerate(rows):
        for d in r.details:
            if d in members:
                members[d].append(i)
    left = [float(r.target) for r in rows]          # what is not yet explained, per rating
    base = [i for i, r in enumerate(rows) if r.base]
    base_total = sum(rows[i].weight for i in base)
    weights = dict.fromkeys(sorted(members), 0.0)
    for _ in range(300):
        moved = 0.0
        if base_total:
            step = sum(rows[i].weight * left[i] for i in base) / base_total
            for i in base:
                left[i] -= step
            moved = abs(step)
        for d in weights:
            old, idx = weights[d], members[d]
            new = sum(rows[i].weight * (left[i] + old) for i in idx) / (sum(rows[i].weight for i in idx) + RIDGE)
            new = min(CAP, max(-CAP, new))
            if new != old:
                for i in idx:
                    left[i] -= new - old
                weights[d] = new
                moved = max(moved, abs(new - old))
        if moved < 0.01:
            break
    return Model({d: w for d, w in weights.items() if d not in forgotten}, counts)


def same_job(job):
    return key_of(job.get("company"), job.get("title"), job.get("location"))


def latest_per_job(ratings):
    """ratings that have job details, one per job (the same job on two sites counts once: the latest wins)"""
    out = {}
    for r in sorted((r for r in ratings if r["job"]), key=lambda r: r["rated_at"]):
        out[same_job(r["job"])] = r
    return list(out.values())


def _age(rated_at):
    try:
        return (utc_now() - datetime.fromisoformat(rated_at)).total_seconds() / 86400
    except ValueError:
        return 0


def training(ratings):
    return [row for r in latest_per_job(ratings)
            for row in rows_for(r["label"], r["reasons"], features(r["job"]), _age(r["rated_at"]))]


def learn(ratings, forgotten=()):
    return fit(training(ratings), forgotten)


# ---------------------------------------------------------------------------------------------- which to ask about
def queue(pool, everything, model, rated, n=25, rng=None):
    """n jobs worth rating. pool = what the current filters show, everything = all jobs (for the wildcards),
    rated = same_job() keys already rated. One per company and per title."""
    rng = rng or random.Random()
    companies, titles, chosen = set(), set(), []

    def take(candidates, want):
        got = 0
        for j in candidates:
            if got >= want:
                break
            company = (j["company"] or j["id"]).strip().lower()
            title = j["title"].strip().lower()
            if company in companies or title in titles or same_job(j) in rated:
                continue
            companies.add(company)
            titles.add(title)
            chosen.append(j)
            got += 1

    def shuffled(rows, size=4000):
        return rng.sample(rows, min(size, len(rows)))

    wild = n // 5
    if not model.weights:                       # nothing learned yet: spread over job types, then sites
        groups = {}
        for j in shuffled(pool, len(pool)):
            groups.setdefault(j["types"][0], {}).setdefault(j["site"], []).append(j)
        lanes = []
        for sites in groups.values():
            queues = list(sites.values())
            rng.shuffle(queues)
            lanes.append([q[i] for i in range(50) for q in queues if i < len(q)])
        take((lane[i] for i in range(200) for lane in lanes if i < len(lane)), n - wild)
    else:
        top = n * 2 // 5
        take(sorted(pool, key=lambda j: -model.points(j["_f"])), top)
        # jobs whose details are common but not yet rated: rating them teaches the most
        sample = shuffled(pool, 3000)
        common = Counter(d for j in sample for d in j["_f"] if d.split(":", 1)[0] in ("word", "industry", "type", "town"))
        known = Counter(model.counts)

        def gain(j):
            return sum(sorted(min(common[d], 30) / (1 + known[d]) ** 2 for d in j["_f"])[-3:])

        for _ in range(n - wild - top):
            before = len(chosen)
            take(sorted(sample, key=lambda j: -gain(j)), 1)
            if len(chosen) == before:
                break
            known.update(chosen[-1]["_f"])
    take(shuffled(everything), wild)            # wildcards from anywhere, including abroad and senior
    take(shuffled(pool), n - len(chosen))       # fill any gap
    rng.shuffle(chosen)
    return chosen


# ---------------------------------------------------------------------------------------------- your ratings
USER_DB = Path(os.environ.get("FINDER_USER_DB") or SCRIPTS.parent / "user_data" / "user.sqlite")


def _backup():
    """one copy of the ratings file a day, before the first change"""
    if not USER_DB.exists():
        return
    dest = USER_DB.parent / "backups" / f"{USER_DB.stem}-{date.today().isoformat()}.sqlite"
    if dest.exists():
        return
    dest.parent.mkdir(exist_ok=True)
    with closing(sqlite3.connect(USER_DB)) as src, closing(sqlite3.connect(dest)) as dst:
        src.backup(dst)


def _open():
    USER_DB.parent.mkdir(parents=True, exist_ok=True)
    _backup()
    con = sqlite3.connect(USER_DB, timeout=10)
    # ratings is shared with the Bright Network dashboard, which writes it by column position: never change its shape
    con.execute("create table if not exists ratings (id text primary key, label text not null, rated_at text not null)")
    con.execute("create table if not exists rating_info "
                "(id text primary key, reasons text not null, snapshot text not null, rated_at text not null)")
    con.execute("create table if not exists forgotten (feature text primary key)")
    return con


def load_ratings():
    with closing(_open()) as con:
        rows = con.execute("select r.id, r.label, r.rated_at, i.reasons, i.snapshot, i.rated_at from ratings r "
                           "left join rating_info i on i.id = r.id").fetchall()
    out = []
    for jid, label, rated_at, reasons, snapshot, info_at in rows:
        # reasons only count if they belong to this rating (it may have been changed on the Bright Network dashboard)
        out.append({"id": jid, "label": label, "rated_at": rated_at,
                    "reasons": json.loads(reasons) if reasons and info_at == rated_at else [],
                    "job": json.loads(snapshot) if snapshot else None})
    return out


def snapshot_of(job):
    """the copy kept with a rating, so it still teaches after the job has closed"""
    return {k: job.get(k) for k in ("title", "company", "location", "types", "uk", "site")}


def save_rating(jid, label, reasons, job):
    """label "" removes the rating"""
    with closing(_open()) as con, con:
        if not label:
            con.execute("delete from ratings where id=?", (jid,))
            con.execute("delete from rating_info where id=?", (jid,))
            return
        con.execute("insert or replace into ratings (id, label, rated_at) values (?,?,datetime('now'))", (jid, label))
        rated_at = con.execute("select rated_at from ratings where id=?", (jid,)).fetchone()[0]
        con.execute("insert or replace into rating_info values (?,?,?,?)",
                    (jid, json.dumps(reasons), json.dumps(snapshot_of(job)), rated_at))


def add_snapshots(jobs):
    """{id: job} for ratings made without a saved copy (the older ones)"""
    with closing(_open()) as con, con:
        for jid, job in jobs.items():
            hit = con.execute("select rated_at from ratings where id=?", (jid,)).fetchone()
            if hit:
                con.execute("insert or ignore into rating_info values (?,?,?,?)",
                            (jid, "[]", json.dumps(snapshot_of(job)), hit[0]))


def load_forgotten():
    with closing(_open()) as con:
        return {r[0] for r in con.execute("select feature from forgotten")}


def set_forgotten(feature, on=True):
    with closing(_open()) as con, con:
        if on:
            con.execute("insert or ignore into forgotten values (?)", (feature,))
        else:
            con.execute("delete from forgotten where feature=?", (feature,))


# ---------------------------------------------------------------------------------------------- report
OLD_KEY = {"Bright Network": "brightnetwork", "UniHub": "unihub", "Prospects": "prospects", "TARGETjobs": "targetjobs",
           "Milkround": "milkround", "eFinancialCareers": "efinancialcareers", "Jobs Go Public": "jobsgopublic"}


def pairs_right(scores):
    """of every (Love or Like, No) pair, the share where the liked one scored higher (a tie counts half)"""
    loves = [s for label, s in scores if label in ("love", "like")]
    nos = [s for label, s in scores if label == "no"]
    if not loves or not nos:
        return None, 0
    wins = sum((a > b) + 0.5 * (a == b) for a in loves for b in nos)
    return wins / (len(loves) * len(nos)), len(loves) * len(nos)


def report():
    setup()
    everything = load_ratings()
    ratings = latest_per_job(everything)
    print(f"Ratings: {len(everything)}, usable: {len(ratings)} {dict(Counter(r['label'] for r in ratings))}")
    if len(ratings) < len(everything):
        print("  (some have no saved job copy yet, or are the same job twice: open the Jobs page once to fill copies in)")
    old = {}
    db = HERE / "scores.sqlite"
    if db.exists():
        with closing(sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True)) as con:
            old = {(s, str(j)): sc for s, j, sc in con.execute("select site, job_id, score from scores")}
    new_scores, old_scores = [], []
    forgotten = load_forgotten()
    for r in ratings:
        if r["label"] in ("love", "like") and "level" in r["reasons"]:
            continue                                    # liked but wrong level: neither a yes nor a no
        key = (OLD_KEY.get(r["job"].get("site")), r["id"].split("|", 1)[-1])
        model = learn([o for o in ratings if o is not r], forgotten)     # hide this one, then predict it
        new_scores.append((r["label"], model.points(features(r["job"]))))
        if key in old:
            old_scores.append((r["label"], old[key]))
    for name, scores in (("New (learned)", new_scores), ("Old (hand-written)", old_scores)):
        share, n = pairs_right(scores)
        print(f"{name:20} Love/Like above No: " + ("not enough ratings" if share is None else f"{share:.0%} of {n} pairs"))
    print("50% = coin toss. Swap only when New beats Old and you like its top 20.")


# ---------------------------------------------------------------------------------------------- selftest
def selftest():
    import tempfile
    global USER_DB
    job = lambda title, town="London", company="Acme", uk="UK", **kw: dict(
        title=title, company=company, location=town, types=["Graduate Jobs"], uk=uk, site="Test", **kw)
    rated = lambda label, j, reasons=(), n=[0]: (n.__setitem__(0, n[0] + 1), {
        "id": f"Test|{n[0]}", "label": label, "reasons": list(reasons), "job": j,
        "rated_at": utc_now().isoformat(sep=" ", timespec="seconds")})[1]

    empty = learn([])
    assert empty.score(features(job("Analyst"))) == 50, "no ratings -> 50"
    assert empty.score(features(job("Director of Sales", "Paris, France", uk="Not UK"))) == 50, "abroad and senior start equal"
    assert "senior:title" in features(job("Senior Analyst")), "senior titles are spotted"
    assert "town:london" not in features(job("Analyst")), "London counts once"
    assert town_of("England, West Midlands, Staffordshire, Stoke-on-Trent") == "Stoke-on-Trent"
    assert town_of("Manchester (M1)") == "Manchester" and town_of("Multiple locations") == ""

    others = [rated("love", job(f"Policy Analyst {c}", company=c)) for c in ("Alpha", "Beta", "Gamma")]
    leeds = [rated("no", job("Research Officer", "Leeds", company=c), ["place"]) for c in ("Delta", "Echo", "Foxtrot")]
    m = learn(others + leeds)
    assert not {"word:research", "word:officer", "company:delta"} & set(m.weights), "No + Place leaves title and company alone"
    assert m.score(features(job("Research Officer", "London", company="Zed"))) >= 50, "the same title elsewhere is not marked down"
    assert m.score(features(job("Tax Adviser", "Leeds", company="Zed"))) < 50, "No + Place lowers the place"

    eng = [rated("no", job("Civil Engineer", town, company=c)) for town, c in
           (("Hull", "Golf"), ("York", "Hotel"), ("Bath", "India"))]
    m = learn(others + eng)
    assert m.score(features(job("Engineer", "Derby", company="Zed"))) < 50, "three engineer Nos lower engineers"
    assert m.score(features(job("Policy Analyst", "Derby", company="Zed"))) > 50, "Loves raise similar titles"
    assert all(abs(w) <= CAP for w in m.weights.values()), "no detail moves more than the cap"
    one = learn(others + eng[:1])
    assert one.score(features(job("Engineer", "Derby", company="Zed"))) == 50, "one rating is not a pattern"

    just = [rated("no", job("Chef", company=c), ["just"]) for c in "abc"] + \
           [rated("no", job("Porter", company=c), ["pay"]) for c in "def"]
    assert not learn(just).weights, "Just this job / Pay teach nothing"
    assert "word:engineer" not in learn(others + eng, forgotten={"word:engineer"}).weights, "forget works"
    twice = [rated("love", job("Clerk")), rated("no", job("Clerk"))]
    assert len(latest_per_job(twice)) == 1, "same job twice counts once"

    firms = ("Alpha", "Beta", "Gamma")
    scores = {}
    for label in ("love", "like", "okay"):
        mine = [rated(label, job("Tax Adviser", company=c)) for c in firms]
        scores[label] = learn(mine + eng).score(features(job("Tax Adviser", company="Zed")))
    assert scores["love"] > scores["like"] > scores["okay"], f"Like sits between Love and Okay: {scores}"
    interns = [rated("love", dict(job("Risk Consultant", company=c), types=["Internships"]), ["level"]) for c in firms]
    m = learn(interns + eng)
    assert m.weights["word:risk"] > 0 > m.weights["type:Internships"], "Love + Level: role up, level down"

    pool = [dict(job(f"Role {i}", company=f"Co {i % 40}"), id=f"Test|q{i}", types=["Graduate Jobs"]) for i in range(200)]
    for j in pool:
        j["_f"] = features(j)
    for model in (Model(), m):
        got = queue(pool, pool, model, set(), rng=random.Random(1))
        assert len(got) == 25 and len({j["company"] for j in got}) == 25, "25 jobs, one per company"
    assert same_job(pool[0]) not in {same_job(j) for j in queue(pool, pool, Model(), {same_job(pool[0])})}

    real = USER_DB
    with tempfile.TemporaryDirectory() as tmp:
        USER_DB = Path(tmp) / "user.sqlite"
        try:
            save_rating("Test|1", "no", ["place"], job("Chef"))
            assert load_ratings()[0]["reasons"] == ["place"] and load_ratings()[0]["job"]["title"] == "Chef"
            with closing(sqlite3.connect(USER_DB)) as con, con:      # the Bright Network dashboard changes it
                con.execute("insert or replace into ratings values (?,?,?)", ("Test|1", "okay", "2030-01-01 00:00:00"))
            assert load_ratings()[0]["reasons"] == [], "old reasons do not carry over"
            assert list((Path(tmp) / "backups").glob("*.sqlite")), "a daily backup is made"
            save_rating("Test|1", "", [], {})
            assert load_ratings() == [], "removing works"
        finally:
            USER_DB = real
    print("selftest passed")


if __name__ == "__main__":
    {"selftest": selftest, "report": report}.get((sys.argv[1:] or [""])[0], lambda: print(__doc__))()
