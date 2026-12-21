"""Job lifecycle: is each stored job still open?  Reads every per-source database (read-only) and writes
lifecycle.sqlite (tables runs, status, events) and lifecycle_report.md.

  python lifecycle.py update      recompute every job's status, print a table, write lifecycle_report.md
  python lifecycle.py selftest    fake data, no real database touched

Statuses (one per job, with a plain reason):
  open     confirmed recently: in the site's last full list (Prospects job_order, last_full_run.json), its job page was
           read and was live (Milkround), or seen in the source's latest run, and the closing date has not passed
  closed   real evidence it is gone: closing date passed (same rule as the site dashboards: closing date < today),
           the site said so (Milkround 410 page, connector_closed tables), not in the site's last FULL list, or a
           complete-feed source missed it in 2+ complete runs
  missing  complete-feed source, missed exactly 1 complete run (not closed yet)
  stale    not confirmed recently: a search source that did not see it in its latest run (absence proves nothing for
           a search), or the latest sighting is more than FRESH_DAYS old
  unknown  no evidence either way (no sightings recorded since tracking began, no closing date passed)

Site rules match the site dashboards (finder_prospects/, finder_targetjobs/, finder_milkround/ server.py):
  Prospects   open = in job_order (the list from the last full run)
  TARGETjobs  <dir>/last_full_run.json {"date"}: last_seen older than that date = gone
  Milkround   raw_record detail.gone (job page 410) = gone; last_full_run.json used too if it ever appears
  any site with <dir>/last_full_run.json gets the TARGETjobs rule (Bright Network, UniHub have none yet)
Generic sightings (first_seen/last_seen stamped by common.py): a "run day" is the newest last_seen; a run is complete
if it saw >= 70% of the usual count (median of earlier complete runs; for the first run, 70% of the jobs whose closing
date has not passed), so --limit tests and blocked runs close nothing.  Nothing is ever deleted from a source DB."""
import json
import os
import re
import sqlite3
import statistics
import sys
import tempfile
from datetime import date

HERE = os.path.dirname(os.path.abspath(__file__))
CENTRAL = os.path.join(HERE, "lifecycle.sqlite")
REPORT = os.path.join(HERE, "lifecycle_report.md")

# Every source with a database. Same labels as jobs_all / jobs_browse ("site" column), so other pages can join on them.
SOURCES = [
    ("Indeed", "indeed/indeed.sqlite"), ("eFinancialCareers", "efinancialcareers/efinancialcareers.sqlite"),
    ("Employer ATS", "ats/ats.sqlite"), ("SmartRecruiters", "smartrecruiters/smartrecruiters.sqlite"),
    ("CV-Library", "cvlibrary/cvlibrary.sqlite"), ("Adzuna", "adzuna/adzuna.sqlite"),
    ("Workable", "workable/workable.sqlite"), ("Milkround", "milkround/milkround.sqlite"),
    ("Bright Network", "brightnetwork/brightnetwork.sqlite"), ("TARGETjobs", "targetjobs/targetjobs.sqlite"),
    ("Reed", "reed/reed.sqlite"), ("CharityJob", "charityjob/charityjob.sqlite"),
    ("Civil Service Jobs", "civilservice/civilservice.sqlite"), ("Prospects", "prospects/prospects_jobs.sqlite"),
    ("UniHub", "unihub/unihub_jobs.sqlite"), ("Jooble (API)", "jooble/jooble.sqlite"),
    ("StudentJob", "studentjob/studentjob_jobs.sqlite"), ("W4MP", "w4mp/w4mp.sqlite"),
    ("LinkedIn", "linkedin/linkedin.sqlite"), ("Totaljobs", "totaljobs/totaljobs.sqlite"),
    ("Jooble (website)", "jooble/jooble_site.sqlite"), ("Jobs.ac.uk", "jobsac/jobsac.sqlite"),
    ("myjobscotland", "myjobscotland/myjobscotland.sqlite"), ("Jobs Go Public", "jobsgopublic/jobsgopublic.sqlite"),
    ("Gradcracker", "gradcracker/gradcracker.sqlite"),
]
NOT_SOURCES = {"totaljobs/totaljobs_jobs.sqlite": "old shared database from before 4 Nov (rows migrated), not used",
               "ats/slug_guess.sqlite": "slug guesses, not jobs", "smartrecruiters/employer_scan.sqlite": "employer scan",
               "workable/employer_scan.sqlite": "employer scan"}

# Sources whose run fetches the whole current list (absence = gone). Everything else is treated as a search source.
COMPLETE_FEED = {"Employer ATS", "SmartRecruiters", "Prospects", "Civil Service Jobs", "TARGETjobs", "CharityJob"}
MIN_SHARE = 0.7          # a run is complete if it saw at least this share of the usual number of jobs
CLOSE_AFTER_MISSED = 2   # complete-feed source: closed after this many missed complete runs
FRESH_DAYS = 7           # a sighting older than this is no longer "open", only "stale"
ISO = re.compile(r"^\d{4}-\d{2}-\d{2}")
ORDER = ("open", "missing", "stale", "closed", "unknown")


def kind_of(site):
    return "complete" if site in COMPLETE_FEED else "search"


def day(v):
    v = (v or "").strip()
    return v[:10] if ISO.match(v) else ""


def days_between(a, b):
    return (date.fromisoformat(b) - date.fromisoformat(a)).days


def ensure_tables(c):
    c.executescript("""
    CREATE TABLE IF NOT EXISTS runs(site TEXT, day TEXT, jobs_seen INTEGER, complete INTEGER, PRIMARY KEY(site, day));
    CREATE TABLE IF NOT EXISTS status(site TEXT, job_id TEXT, first_seen TEXT, last_seen TEXT, closing_date TEXT,
        status TEXT, reason TEXT, runs_missed INTEGER, closed_on TEXT, PRIMARY KEY(site, job_id)) WITHOUT ROWID;
    CREATE TABLE IF NOT EXISTS events(site TEXT, job_id TEXT, day TEXT, event TEXT);
    CREATE TABLE IF NOT EXISTS sites(site TEXT PRIMARY KEY, updated TEXT, rows INTEGER, rule TEXT, run_day TEXT,
        run_jobs INTEGER, run_complete INTEGER, last_complete TEXT, full_run TEXT, note TEXT);
    """)


def update_site(c, site, rows, kind=None, today=None, ev=None):
    """rows = [(job_id, first_seen, last_seen, closing_date)] for one source.
    ev = site evidence: {"gone": {job_id: (reason, closed_on)}, "full": {"date": D, "live": set or None} or None,
    "page_ok": {job_id: reason}}.  Returns run info + status counts."""
    kind = kind or kind_of(site)
    today = today or date.today().isoformat()
    ev = ev or {}
    gone, full, page_ok = ev.get("gone") or {}, ev.get("full"), ev.get("page_ok") or {}
    rows = [(str(j), day(f) or None, day(l) or None, day(cl)) for j, f, l, cl in rows]

    # ---- generic run detection from last_seen stamps
    stamped = [r[2] for r in rows if r[2]]
    run_day = max(stamped) if stamped else None
    n_seen = sum(1 for r in rows if r[2] == run_day) if run_day else 0
    if run_day:
        known = c.execute("SELECT MAX(day) FROM runs WHERE site=?", (site,)).fetchone()[0]
        if known is None or run_day >= known:
            prior = [r[0] for r in c.execute("SELECT jobs_seen FROM runs WHERE site=? AND day<? AND complete=1", (site, run_day))]
            if prior:
                complete = int(n_seen >= MIN_SHARE * statistics.median(prior))
            else:   # first run: must have seen most of the jobs that are not closed by date
                live = sum(1 for r in rows if not (r[3] and r[3] < run_day))
                complete = int(n_seen >= MIN_SHARE * max(live, 1))
            c.execute("INSERT OR REPLACE INTO runs VALUES (?,?,?,?)", (site, run_day, n_seen, complete))
    days = [r[0] for r in c.execute("SELECT day FROM runs WHERE site=? AND complete=1 ORDER BY day", (site,))]
    latest = days[-1] if days else None

    old = {r[0]: (r[1], r[2]) for r in c.execute("SELECT job_id, status, closed_on FROM status WHERE site=?", (site,))}
    out, events, counts = [], [], {}
    fd = full["date"] if full else None
    for job_id, first, last, closing in rows:
        missed = sum(1 for d in days if (not last) or d > last)
        st = why = closed_on = None
        if job_id in gone:
            st, (why, closed_on) = "closed", gone[job_id]
        elif closing and closing < today:
            st, closed_on = "closed", closing
            why = f"closing date {closing} has passed" + (f" (the site still listed it on {last})" if last and last > closing else "")
        elif full:
            in_list = (job_id in full["live"]) if full.get("live") is not None else bool(last and last >= fd)
            if not in_list:
                st, why, closed_on = "closed", f"not in the site's full list on {fd}", fd
            elif days_between(fd, today) > FRESH_DAYS:
                st, why = "stale", f"in the site's full list on {fd}, but that is {days_between(fd, today)} days ago"
            else:
                st, why = "open", f"in the site's full list on {fd}"
        elif job_id in page_ok:
            st, why = "open", page_ok[job_id]
        elif last and last == run_day:
            age = days_between(last, today)
            if age > FRESH_DAYS:
                st, why = "stale", f"last seen {last} ({age} days ago)"
            else:
                st, why = "open", f"seen in the latest run ({last})"
        elif latest is None:
            st, why = "unknown", ("no complete run recorded yet" if run_day else "no sightings recorded since tracking began")
        elif kind == "complete" and missed >= CLOSE_AFTER_MISSED:
            st, why, closed_on = "closed", f"missing from {missed} complete runs", latest
        elif kind == "complete" and missed:
            st, why = "missing", f"missing from {missed} complete run"
        else:
            st, why = "stale", f"not seen in the latest run ({missed} complete runs missed)" if missed else "not seen in the latest run"
        prev_status, prev_closed = old.get(job_id, (None, None))
        if st == "closed":
            if prev_status == "closed" and prev_closed:
                closed_on = prev_closed              # set once
            elif prev_status is not None:
                events.append((site, job_id, today, "closed"))
        else:
            closed_on = None
            if prev_status == "closed" and st == "open":
                events.append((site, job_id, today, "reopened"))
        if old and prev_status is None:
            events.append((site, job_id, today, "new"))
        counts[st] = counts.get(st, 0) + 1
        out.append((site, job_id, first, last, closing, st, why, missed, closed_on))
    c.execute("DELETE FROM status WHERE site=?", (site,))
    c.executemany("INSERT INTO status VALUES (?,?,?,?,?,?,?,?,?)", out)
    c.executemany("INSERT INTO events VALUES (?,?,?,?)", events)
    c.commit()
    return {"run_day": run_day, "jobs_seen": n_seen, "complete": bool(run_day and latest == run_day),
            "last_complete": latest, "counts": counts}


# ---------------------------------------------------------------- reading the real databases
def ro(path):
    return sqlite3.connect("file:" + path.replace("\\", "/") + "?mode=ro", uri=True)


def has_table(src, name):
    return src.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def read_full_run(dirpath):
    try:
        with open(os.path.join(dirpath, "last_full_run.json"), encoding="utf-8") as f:
            d = json.load(f)
        return d if day(d.get("date")) else None
    except (OSError, ValueError):
        return None


def read_source(site, path):
    """-> (rows, evidence, rule text, note).  Read-only."""
    src = ro(path)
    try:
        cols = {r[1] for r in src.execute("PRAGMA table_info(jobs)")}
        seen = "first_seen, last_seen" if {"first_seen", "last_seen"} <= cols else "NULL, NULL"
        rows = src.execute(f"SELECT job_id, {seen}, closing_date FROM jobs").fetchall()
        ev, rules, notes = {"gone": {}, "full": None, "page_ok": {}}, [], []
        if seen == "NULL, NULL" and site == "eFinancialCareers" and has_table(src, "job_seen"):
            js = dict((str(j), (f, l)) for j, f, l in src.execute("SELECT job_id, first_seen, last_seen FROM job_seen"))
            rows = [(j, *js.get(str(j), (None, None)), cl) for j, _, _, cl in rows]
            rules.append("sightings from its own job_seen table")
        if has_table(src, "connector_closed"):
            for j, why in src.execute("SELECT job_id, reason FROM connector_closed"):
                ev["gone"][str(j)] = (f"the connector marked it closed ({why})", None)
            if ev["gone"]:
                rules.append("connector_closed table")
        full = read_full_run(os.path.dirname(path))
        if site == "Prospects" and has_table(src, "job_order"):
            live = {str(r[0]) for r in src.execute("SELECT job_id FROM job_order")}
            if live:
                ev["full"] = {"date": (full or {}).get("date") or max((day(r[2]) for r in rows if r[2]), default=""),
                              "live": live}
                rules.append("open = in job_order (the last full list)")
        elif full:
            ev["full"] = {"date": day(full["date"]), "live": None, "site_total": full.get("site_total")}
            rules.append(f"last_full_run.json ({full['date']}): not seen since = gone")
        if site == "Milkround":
            raw = dict(src.execute("SELECT job_id, raw_record FROM jobs"))
            for j, r in raw.items():
                try:
                    det = (json.loads(r or "{}") or {}).get("detail") or {}
                except ValueError:
                    det = {}
                if det.get("gone"):
                    ev["gone"][str(j)] = ("Milkround's job page said it was taken down (410)" +
                                          (f", checked {det.get('checked', '')[:10]}" if det.get("checked") else ""),
                                          day(det.get("checked")) or None)
                elif det:
                    ev["page_ok"][str(j)] = "its job page was read and was live (latest job-page run)"
            rules.append("job page 410 = gone; job page read = open")
        if seen == "NULL, NULL" and not rules:
            notes.append("no last_seen column yet (its connector has not run since tracking began)")
    finally:
        src.close()
    return rows, ev, "; ".join(rules) or "closing dates + sightings", "; ".join(notes)


def finder_check(today):
    """Independent re-count of which jobs the site dashboards show as open (their is_open rules): {site: set of job_ids}."""
    out = {}

    def cl(v):
        v = (v or "").strip()
        return "" if v == "_unknown_" else v[:10]
    try:
        c = ro(os.path.join(HERE, "prospects/prospects_jobs.sqlite"))
        live = {r[0] for r in c.execute("SELECT job_id FROM job_order")}
        out["Prospects"] = {str(j) for j, cd in c.execute("SELECT job_id, closing_date FROM jobs")
                            if (not live or j in live) and not (cl(cd) and cl(cd) < today)}
        c.close()
    except sqlite3.Error:
        pass
    for site, rel in (("TARGETjobs", "targetjobs/targetjobs.sqlite"), ("Milkround", "milkround/milkround.sqlite"),
                      ("Bright Network", "brightnetwork/brightnetwork.sqlite"), ("UniHub", "unihub/unihub_jobs.sqlite")):
        try:
            p = os.path.join(HERE, rel)
            fr = (read_full_run(os.path.dirname(p)) or {}).get("date", "") if site in ("TARGETjobs", "Milkround") else ""
            c = ro(p)
            cols = {r[1] for r in c.execute("PRAGMA table_info(jobs)")}
            ls = "last_seen" if "last_seen" in cols else "NULL"
            n = set()
            for j, cd, last, raw in c.execute(f"SELECT job_id, closing_date, {ls}, "
                                              f"{'raw_record' if site == 'Milkround' else 'NULL'} FROM jobs"):
                gone = bool(fr) and (last or "")[:10] < fr
                if raw:
                    try:
                        gone = gone or bool((json.loads(raw).get("detail") or {}).get("gone"))
                    except ValueError:
                        pass
                if not gone and not (cl(cd) and cl(cd) < today):
                    n.add(str(j))
            out[site] = n
            c.close()
        except sqlite3.Error:
            pass
    return out


SURE = {
    "full": "Sure: the site's whole list was read on {d}; anything missing from it, or past its closing date, is closed.",
    "milkround": "Fairly sure: every job page was checked (410 = taken down); jobs never checked are closed only by closing date.",
    "fresh": "Partly sure: {seen:,} jobs were seen on {d}; the rest are judged only by closing date.",
    "old": "Weak: last checked {d} ({age} days ago); only closing dates say anything newer.",
    "dates": "Weak: no tracked runs yet; only closing dates ({cd:,} of {n:,} jobs have one) tell us anything.",
    "none": "Not known: no tracked runs and no closing dates, so every job is 'unknown'.",
}


def sureness(site, n, res, ev, rows, today):
    cd = sum(1 for r in rows if day(r[3]))
    if ev.get("full"):
        return SURE["full"].format(d=ev["full"]["date"])
    if ev.get("page_ok"):
        return SURE["milkround"]
    if res["run_day"]:
        age = days_between(res["run_day"], today)
        return (SURE["fresh"] if age <= FRESH_DAYS else SURE["old"]).format(seen=res["jobs_seen"], d=res["run_day"], age=age)
    return SURE["dates" if cd else "none"].format(cd=cd, n=n)


def update_all(today=None):
    today = today or date.today().isoformat()
    c = sqlite3.connect(CENTRAL)
    ensure_tables(c)
    print(f"{'site':20}{'rows':>8}{'run day':>12}{'seen':>8}  " + "".join(f"{o:>9}" for o in ORDER))
    results, skipped = [], []
    for site, rel in SOURCES:
        path = os.path.join(HERE, rel)
        if not os.path.exists(path):
            skipped.append((site, rel, "no database file"))
            continue
        try:
            rows, ev, rule, note = read_source(site, path)
        except sqlite3.Error as e:
            skipped.append((site, rel, f"could not read: {e}"))
            print(f"{site:20} could not read: {e}")
            continue
        res = update_site(c, site, rows, today=today, ev=ev)
        sure = sureness(site, len(rows), res, ev, rows, today)
        full = (ev.get("full") or {}).get("date")
        c.execute("INSERT OR REPLACE INTO sites VALUES (?,?,?,?,?,?,?,?,?,?)",
                  (site, today, len(rows), rule, res["run_day"], res["jobs_seen"], int(res["complete"]),
                   res["last_complete"], full, sure))
        c.commit()
        results.append((site, rel, len(rows), res, ev, rule, note, sure))
        print(f"{site:20}{len(rows):>8,}{res['run_day'] or '-':>12}{res['jobs_seen']:>8,}  "
              + "".join(f"{res['counts'].get(o, 0):>9,}" for o in ORDER))
    # databases on disk that are not in SOURCES (so nothing is silently missed)
    listed = {rel for _, rel in SOURCES}
    for d in sorted(os.listdir(HERE)):
        p = os.path.join(HERE, d)
        if not os.path.isdir(p) or d.startswith((".", "venv")):
            continue
        for f in sorted(os.listdir(p)):
            rel = f"{d}/{f}"
            if f.endswith(".sqlite") and rel not in listed:
                skipped.append(("-", rel, NOT_SOURCES.get(rel, "not in lifecycle.SOURCES: add it if it holds jobs")))
    check = finder_check(today)
    write_report(results, skipped, check, today)
    c.close()
    print(f"\nWrote {REPORT}")


def write_report(results, skipped, check, today):
    L = [f"# Open / closed tracking report ({today})", "",
         "Made by `python lifecycle.py update`. Reads every source database (read-only) and writes `lifecycle.sqlite`.",
         "", "**What the words mean:** open = confirmed recently; closed = real evidence it has gone (closing date passed, "
         "the site said so, or not in the site's last full list); missing = a full-list site missed it once; "
         "stale = not confirmed recently (search sites can't prove a job has gone); unknown = no evidence either way.", "",
         "| Source | Jobs | Open | Missing | Stale | Closed | Unknown | Last complete run | Rule used |",
         "| --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |"]
    tot = {o: 0 for o in ORDER}
    n_all = 0
    for site, rel, n, res, ev, rule, note, sure in results:
        k = res["counts"]
        for o in ORDER:
            tot[o] += k.get(o, 0)
        n_all += n
        full = (ev.get("full") or {}).get("date")
        last = full or res["last_complete"] or "none"
        if full:
            last += " (full list)"
        elif ev.get("page_ok"):
            chk = sorted(d for _, d in ev["gone"].values() if d)
            last = "job pages checked" + (f" (410s found {chk[0]} to {chk[-1]})" if chk else "")
        elif res["run_day"] and not res["complete"]:
            last += f" (latest run {res['run_day']} saw only {res['jobs_seen']:,}: partial)"
        L.append(f"| {site} | {n:,} | " + " | ".join(f"{k.get(o, 0):,}" for o in ORDER) + f" | {last} | {rule} |")
    L.append(f"| **Total** | **{n_all:,}** | " + " | ".join(f"**{tot[o]:,}**" for o in ORDER) + " | | |")
    L += ["", "## How sure we are, per source", ""]
    for site, rel, n, res, ev, rule, note, sure in results:
        L.append(f"- **{site}**: {sure}" + (f" ({note})" if note else ""))
    L += ["", "## Checked against the site dashboards", "",
          "The site dashboards (finders) hide a job when it is gone or its closing date is before today. "
          "This re-counts their 'open' number separately and compares it with the tracker.", "",
          "| Source | Dashboard rule recount | Tracker open | Same? |", "| --- | ---: | ---: | --- |"]
    by = {r[0]: r for r in results}
    c = sqlite3.connect(CENTRAL)
    for site, fopen in check.items():
        if site not in by:
            continue
        st = dict(c.execute("SELECT job_id, status FROM status WHERE site=?", (site,)))
        mine = {j for j, s in st.items() if s == "open"}
        notclosed = {j for j, s in st.items() if s != "closed"}
        bad1 = len(fopen - notclosed)          # dashboard shows it, tracker says closed
        bad2 = len(mine - fopen)               # tracker says open, dashboard hides it
        if mine == fopen:
            same = "yes, the same jobs"
        elif not bad1 and not bad2:
            same = f"no contradiction: the other {len(fopen) - len(mine):,} are stale/unknown in the tracker, not closed"
        else:
            same = f"NO: {bad1:,} shown by the dashboard but closed here, {bad2:,} open here but hidden there"
        L.append(f"| {site} | {len(fopen):,} | {len(mine):,} | {same} |")
    c.close()
    L += ["", "Notes:"]
    for site, rel, n, res, ev, rule, note, sure in results:
        full = ev.get("full")
        if full:
            listed = len(full["live"]) if full.get("live") is not None else res["jobs_seen"]
            tot = f" (the site itself said {full['site_total']:,})" if full.get("site_total") else ""
            L.append(f"- {site}: {listed:,} jobs were in its full list on {full['date']}{tot}; "
                     f"{listed - res['counts'].get('open', 0) - res['counts'].get('stale', 0):,} of them have passed "
                     "their closing date since, so the dashboard and the tracker both count them closed.")
    L += ["- Bright Network and UniHub keep no record of the site's full list (UniHub's finder only logs the count), "
          "so jobs there are open only if seen in the latest run; the others are 'unknown' unless the closing date "
          "has passed. The dashboards show every job whose closing date has not passed, so their number is higher.",
          "- Closed by closing date uses the same rule as the dashboards (closing date before today), even when the "
          "site still listed the job after its deadline.", ""]
    if skipped:
        L += ["## Databases not read", "", "| Source | File | Why |", "| --- | --- | --- |"]
        L += [f"| {s} | {rel} | {why} |" for s, rel, why in skipped]
    with open(REPORT, "w", encoding="utf-8") as f:
        f.write("\n".join(L) + "\n")


# ---------------------------------------------------------------- selftest
def selftest():
    import importlib
    tmp = tempfile.mkdtemp(prefix="lifecycle_test_")
    c = sqlite3.connect(os.path.join(tmp, "l.sqlite"))
    ensure_tables(c)

    def run(site, today_rows, today, ev=None):
        """today_rows: {job_id: (first_seen, last_seen, closing)} as the source DB would hold them."""
        return update_site(c, site, [(j, f, l, cl) for j, (f, l, cl) in today_rows.items()], today=today, ev=ev)

    def st(site, j):
        return c.execute("SELECT status, closed_on FROM status WHERE site=? AND job_id=?", (site, j)).fetchone()

    # complete-feed source using sightings only (no full-list evidence). F0..F9 are on the site every run;
    # A stays; B disappears; D has a past closing date; E was stored before tracking began (never stamped).
    S = "Employer ATS"
    d1, d2, d3, d4 = "2026-01-01", "2026-01-02", "2026-01-03", "2026-01-04"

    def feed(dd, **seen):
        rows = {f"F{i}": (d1, dd, "") for i in range(10)}
        rows.update({"A": (d1, seen.get("A", dd), ""), "B": (d1, seen.get("B", d1), ""), "E": (None, None, ""),
                     "D": (d1, seen.get("D", d1), "2025-12-01")})
        return rows

    run(S, feed(d1), d1)
    assert st(S, "A")[0] == "open" and st(S, "B")[0] == "open"
    assert st(S, "E")[0] == "missing", st(S, "E")      # pre-tracking job not seen in run 1: missed 1, not closed yet
    assert st(S, "D") == ("closed", "2025-12-01"), "closing date passed -> closed, same as the site dashboards"
    run(S, feed(d2, A=d2), d2)                          # B vanishes
    assert st(S, "B")[0] == "missing", "missed 1 complete run: not closed yet"
    assert st(S, "E")[0] == "closed", "missed 2 complete runs: closed"
    run(S, feed(d3, A=d3), d3)
    assert st(S, "B")[0] == "closed", "missed 2 complete runs"
    closed_on = st(S, "B")[1]
    run(S, feed(d4, A=d4), d4)
    assert st(S, "B")[1] == closed_on, "closed_on must not change"
    run(S, feed(d4, A=d4, B=d4), d4)                    # it comes back
    assert st(S, "B")[0] == "open" and st(S, "B")[1] is None
    evs = {e[0] for e in c.execute("SELECT event FROM events WHERE site=? AND job_id='B'", (S,))}
    assert evs == {"closed", "reopened"}, evs
    run(S, feed(d4, A=d4, B=d4), "2026-01-20")          # nothing new for 16 days: no longer "open"
    assert st(S, "A")[0] == "stale", st(S, "A")

    # partial run protection: usual run sees 10 jobs, then a run that sees 2 is ignored for closures
    P = "SmartRecruiters"
    ten = {f"J{i}": ("2026-02-01", "2026-02-01", "") for i in range(10)}
    run(P, ten, "2026-02-01")
    ten2 = {k: ("2026-02-01", "2026-02-02", "") for k in ten}
    run(P, ten2, "2026-02-02")
    part = {k: (f, ("2026-02-03" if k in ("J0", "J1") else l), cl) for k, (f, l, cl) in ten2.items()}
    r = run(P, part, "2026-02-03")
    assert r["complete"] is False, "2 of 10 jobs seen must be a partial run"
    assert st(P, "J5")[0] == "stale" and st(P, "J0")[0] == "open", "a partial run closes nothing"
    # a first run that saw only a few jobs is partial too
    r = run("Bright Network", {"x": ("2026-02-01", "2026-02-01", ""), **{f"y{i}": (None, None, "") for i in range(9)}}, "2026-02-01")
    assert r["complete"] is False and st("Bright Network", "x")[0] == "open" and st("Bright Network", "y1")[0] == "unknown"

    # search source: absence never closes, only a past closing date
    R = "Reed"

    def reed(dd, a):
        rows = {f"F{i}": ("2026-03-01", dd, "") for i in range(10)}
        rows.update({"a": ("2026-03-01", a, ""), "b": ("2026-03-01", "2026-03-01", "2026-03-10"),
                     "z": ("2026-03-01", "2026-03-01", "")})
        return rows

    run(R, reed("2026-03-01", "2026-03-01"), "2026-03-01")
    run(R, reed("2026-03-05", "2026-03-05"), "2026-03-05")
    run(R, reed("2026-03-20", "2026-03-20"), "2026-03-20")
    assert st(R, "z")[0] == "stale", "search source: unseen job is stale, never closed by absence"
    assert st(R, "b")[0] == "closed", "search source: closing date passed -> closed"
    assert st(R, "a")[0] == "open"
    r = run("Nothing", {"x": (None, None, ""), "y": (None, None, "2020-01-01")}, "2026-03-20")
    assert st("Nothing", "x")[0] == "unknown" and st("Nothing", "y")[0] == "closed", "no stamps: only dates count"

    # full-list sites (Prospects job_order, TARGETjobs last_full_run.json) and Milkround's 410 pages
    T = "2026-11-24"
    pr = {"in": (None, "2026-11-23", "2026-12-30"), "in_past": (None, "2026-11-23", "2026-11-23"),
          "out": (None, "2026-11-01", "2026-12-30")}
    run("Prospects", pr, T, {"full": {"date": "2026-11-23", "live": {"in", "in_past"}}})
    assert st("Prospects", "in")[0] == "open" and st("Prospects", "out") == ("closed", "2026-11-23")
    assert st("Prospects", "in_past")[0] == "closed", "listed on 23 Nov but closing 23 Nov: closed on 24 Nov, like the finder"
    tj = {"seen": (None, "2026-11-23", ""), "old": (None, "2026-11-10", ""), "never": (None, None, "")}
    run("TARGETjobs", tj, T, {"full": {"date": "2026-11-23", "live": None}})
    assert st("TARGETjobs", "seen")[0] == "open" and st("TARGETjobs", "old")[0] == "closed" and st("TARGETjobs", "never")[0] == "closed"
    run("TARGETjobs", tj, "2026-12-10", {"full": {"date": "2026-11-23", "live": None}})
    assert st("TARGETjobs", "seen")[0] == "stale", "an old full list no longer proves open"
    mk = {"g": (None, None, "2026-12-30"), "ok": (None, None, "2026-12-30"), "nod": (None, None, "2026-12-30")}
    run("Milkround", mk, T, {"gone": {"g": ("410", "2026-11-23")}, "page_ok": {"ok": "page read"}})
    assert st("Milkround", "g") == ("closed", "2026-11-23") and st("Milkround", "ok")[0] == "open"
    assert st("Milkround", "nod")[0] == "unknown"
    c.close()

    # the stamping in common.py: new DB, old-schema DB, is_known sighting
    sys.path.insert(0, HERE)
    common = importlib.import_module("common")
    db = os.path.join(tmp, "src.sqlite")
    conn = common.init_db(db)
    job = {k: "x" for k in ("title", "company", "location", "salary", "description", "posted_date", "closing_date",
                            "job_url", "apply_url", "raw_record")} | {"job_id": "1", "source": "T"}
    common.save_job(conn, job)
    today = date.today().isoformat()
    assert conn.execute("SELECT first_seen, last_seen FROM jobs").fetchone() == (today, today)
    conn.execute("UPDATE jobs SET first_seen='2020-01-01', last_seen='2020-01-01'")
    assert common.is_known(conn, "T", "1") and common.is_known(conn, "T", "nope") is False
    common.flush_seen(conn)
    assert conn.execute("SELECT first_seen, last_seen FROM jobs").fetchone() == ("2020-01-01", today), "is_known = sighting"
    common.save_job(conn, job)
    assert conn.execute("SELECT first_seen FROM jobs").fetchone()[0] == "2020-01-01", "first_seen never changes"
    conn.close()
    old = sqlite3.connect(os.path.join(tmp, "old.sqlite"))
    old.execute("""CREATE TABLE jobs(job_id TEXT NOT NULL, source TEXT NOT NULL, title TEXT, company TEXT, location TEXT,
        salary TEXT, description TEXT, posted_date TEXT, closing_date TEXT, job_url TEXT, apply_url TEXT,
        raw_record TEXT NOT NULL, PRIMARY KEY(source, job_id))""")
    old.execute("INSERT INTO jobs VALUES ('9','T','t','c','l','s','d','','','','','{}')")
    old.commit()
    common.save_job(old, job)   # adds the columns itself
    assert old.execute("SELECT first_seen FROM jobs WHERE job_id='9'").fetchone()[0] is None, "pre-tracking row stays NULL"
    assert old.execute("SELECT first_seen FROM jobs WHERE job_id='1'").fetchone()[0] == today
    assert common.is_known(old, "T", "9") and old.execute("SELECT last_seen FROM jobs WHERE job_id='9'").fetchone()[0] == today
    old.close()
    print("SELFTEST PASSED")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "update"
    if cmd == "selftest":
        selftest()
    elif cmd == "update":
        update_all()
    else:
        print(__doc__)
