"""Small shared helpers for the government / public-sector connectors (built 25 Nov 2026):
nhsjobs, nhsscotland, jobsgopublic_full, public_bodies, scotgov, parliament ...

It only wraps common.py (init_db / save_job / is_known / export_csv) so every connector behaves the same way:
  - polite HTTP (honest User-Agent, a minimum delay between requests, retries with back-off, "blocked" detection)
  - one printed line per job:  [n/N] new|refreshed|seen  title | company
  - a final "Summary:" line, exit codes 0 ok / 1 some failures / 2 blocked
  - a job_order table holding the ids the site listed at the last COMPLETE run (the finder uses it to hide closed jobs)
"""
import html
import json
import re
import sqlite3
import sys
import time
from datetime import date, datetime
from pathlib import Path

import requests

sys.path.insert(0, str(Path(__file__).resolve().parent))
import common  # noqa: E402

UNK = common.UNK
UA = "PersonalJobFinder/1.0 (personal job search; contact via site owner)"
BROWSER_UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) "
              "Chrome/131.0.0.0 Safari/537.36 PersonalJobFinder/1.0")


class Blocked(Exception):
    pass


def txt(v, limit=None):
    """Clean text or _unknown_."""
    if v is None:
        return UNK
    s = common.clean(str(v)) if ("<" in str(v) or "&" in str(v)) else str(v)
    s = re.sub(r"[ \t\r\f\v]+", " ", s).strip()
    if not s:
        return UNK
    return s[:limit] if limit else s


def html_to_text(v, limit=None):
    """HTML description -> plain text with paragraph breaks kept."""
    if not v:
        return UNK
    s = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</h\d>|</div>", "\n", str(v))
    s = re.sub(r"(?i)<li[^>]*>", "- ", s)
    s = html.unescape(re.sub(r"<[^>]+>", "", s)).replace("\xa0", " ")
    s = re.sub(r"[ \t]+", " ", s)
    s = re.sub(r"\n\s*\n+", "\n\n", s).strip()
    if not s:
        return UNK
    return s[:limit] if limit else s


def iso(v):
    """Many date shapes -> YYYY-MM-DD, else _unknown_."""
    if not v:
        return UNK
    s = str(v).strip()
    m = re.match(r"(\d{4})-(\d{2})-(\d{2})", s)
    if m:
        return m.group(0)
    m = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", s)
    if m:
        return f"{m.group(3)}-{int(m.group(2)):02d}-{int(m.group(1)):02d}"
    for fmt in ("%d %B %Y", "%d %b %Y", "%A %d %B %Y", "%a %d %b %Y", "%d-%b-%Y", "%d %B, %Y", "%B %d, %Y"):
        try:
            return datetime.strptime(re.sub(r"(\d)(st|nd|rd|th)\b", r"\1", s), fmt).date().isoformat()
        except ValueError:
            pass
    return UNK


class Http:
    def __init__(self, delay, min_delay, ua=UA, headers=None):
        self.delay = max(float(delay), float(min_delay))
        self.s = requests.Session()
        self.s.headers.update({"User-Agent": ua, "Accept-Language": "en-GB,en;q=0.9"})
        if headers:
            self.s.headers.update(headers)
        self.last = 0.0
        self.requests = 0

    def _wait(self):
        gap = time.time() - self.last
        if gap < self.delay:
            time.sleep(self.delay - gap)
        self.last = time.time()

    def get(self, url, method="GET", tries=3, **kw):
        kw.setdefault("timeout", 40)
        for attempt in range(1, tries + 1):
            self._wait()
            self.requests += 1
            try:
                r = self.s.request(method, url, **kw)
            except requests.RequestException as e:
                if attempt == tries:
                    raise
                print(f"  network error ({type(e).__name__}), retry {attempt}/{tries - 1} in {10 * attempt}s", flush=True)
                time.sleep(10 * attempt)
                continue
            if r.status_code in (429, 503) and attempt < tries:
                wait = 30 * attempt
                print(f"  HTTP {r.status_code}: waiting {wait}s then retrying", flush=True)
                time.sleep(wait)
                continue
            if r.status_code in (401, 403, 429):
                raise Blocked(f"HTTP {r.status_code} from {url[:100]}")
            r.raise_for_status()
            return r
        raise Blocked(f"gave up on {url[:100]}")


class Run:
    """One connector run: DB, counters, printing, job_order, CSV, exit code."""

    def __init__(self, source, label, folder, db_name, csv_name, args):
        self.source, self.label, self.args = source, label, args
        self.folder = Path(folder)
        self.db_file = str(self.folder / db_name)
        self.csv_file = str(self.folder / csv_name)
        self.conn = common.init_db(self.db_file)
        self.conn.execute("CREATE TABLE IF NOT EXISTS job_order (job_id TEXT PRIMARY KEY, pos INTEGER NOT NULL)")
        self.conn.execute("CREATE TABLE IF NOT EXISTS runs (started TEXT, finished TEXT, complete INTEGER, "
                          "site_total INTEGER, seen INTEGER, new INTEGER, refreshed INTEGER, failed INTEGER, note TEXT)")
        self.conn.commit()
        self.started = datetime.now().isoformat(timespec="seconds")
        self.t0 = time.time()
        self.new = self.refreshed = self.seen = self.failed = 0
        self.order = []           # ids in site order, this run
        self.site_total = None
        self.n = 0

    # -- printing ------------------------------------------------------------------
    def total(self, n):
        self.site_total = n
        print(f"{n} matching jobs on {self.label}", flush=True)

    def known(self, job_id):
        return common.is_known(self.conn, self.source, str(job_id))

    def listed(self, job_id):
        """Record that the site lists this job (site order)."""
        self.order.append(str(job_id))

    def save(self, job, refresh=False, of=None):
        """job: dict with the 11 fields (missing ones become _unknown_); raw_record may be a dict."""
        self.n += 1
        jid = str(job["job_id"])
        was = refresh or self.known(jid)
        row = {k: job.get(k) for k in ("title", "company", "location", "salary", "description", "posted_date",
                                        "closing_date", "job_url", "apply_url")}
        row = {k: (UNK if v in (None, "") else v) for k, v in row.items()}
        raw = job.get("raw_record")
        row.update(job_id=jid, source=self.source,
                   raw_record=json.dumps(raw, ensure_ascii=False, default=str) if not isinstance(raw, str) else raw)
        common.save_job(self.conn, row)
        if was:
            self.refreshed += 1
        else:
            self.new += 1
        tag = "refreshed" if was else "new"
        print(f"[{self.n}/{of or self.site_total or '?'}] {tag} {row['title']} | {row['company']}", flush=True)

    def skip(self, title, company, of=None):
        self.n += 1
        self.seen += 1
        print(f"[{self.n}/{of or self.site_total or '?'}] stored {title} | {company}", flush=True)

    def fail(self, what, err):
        self.failed += 1
        print(f"  FAILED {what}: {err}", flush=True)

    # -- finish --------------------------------------------------------------------
    def finish(self, complete, blocked=False, note=""):
        if complete and self.order:
            (self.folder / "last_full_run.json").write_text(
                json.dumps({"date": date.today().isoformat(), "site_total": self.site_total}), encoding="utf-8")
            self.conn.execute("DELETE FROM job_order")
            self.conn.executemany("INSERT OR IGNORE INTO job_order VALUES (?, ?)",
                                  [(j, i) for i, j in enumerate(dict.fromkeys(self.order))])
        common.flush_seen(self.conn)
        self.conn.execute("INSERT INTO runs VALUES (?,?,?,?,?,?,?,?,?)",
                          (self.started, datetime.now().isoformat(timespec="seconds"), int(bool(complete)),
                           self.site_total, len(set(self.order)), self.new, self.refreshed, self.failed, note))
        self.conn.commit()
        rows = common.export_csv(self.conn, self.source, self.csv_file)
        stored = self.conn.execute("SELECT COUNT(*) FROM jobs WHERE source=?", (self.source,)).fetchone()[0]
        self.conn.close()
        mins = (time.time() - self.t0) / 60
        listed = len(set(self.order))
        print(f"Listed by the site this run: {listed}" + (f" of {self.site_total}" if self.site_total else "")
              + (" (complete run: live list saved)" if complete else " (partial run: live list not changed)"), flush=True)
        if note:
            print(note, flush=True)
        print(f"Summary: New jobs saved: {self.new}  Refreshed: {self.refreshed}  Already stored: {self.seen}  "
              f"Failed: {self.failed}  Stored in total: {stored}  CSV rows: {rows}  Time: {mins:.1f} min", flush=True)
        if blocked:
            return 2
        return 1 if self.failed else 0


def base_args(desc, min_delay, default_delay=None):
    import argparse
    p = argparse.ArgumentParser(description=desc)
    p.add_argument("--limit", type=int, default=0, help="stop after this many jobs (a test run; the live list is not changed)")
    p.add_argument("--delay", type=float, default=default_delay or min_delay,
                   help=f"seconds between requests (minimum {min_delay})")
    p.add_argument("--force", action="store_true", help="re-save jobs that are already stored")
    p.add_argument("--all", action="store_true", help="no questions (accepted for the dashboard; this script asks none)")
    return p
