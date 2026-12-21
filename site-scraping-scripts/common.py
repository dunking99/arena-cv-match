"""Shared helpers for connectors: .env loading, the jobs table, API call counting."""
import html
import os
import re
import sqlite3
from datetime import date
from pathlib import Path

DB_PATH = os.path.join(os.path.dirname(__file__), "totaljobs", "totaljobs_jobs.sqlite")


def load_env(folder):
    env_file = Path(folder) / ".env"
    if env_file.exists():
        for line in env_file.read_text().splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    return env_file


def init_db(path=DB_PATH):
    conn = sqlite3.connect(path)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS jobs (
            job_id        TEXT NOT NULL,
            source        TEXT NOT NULL,
            title         TEXT,
            company       TEXT,
            location      TEXT,
            salary        TEXT,
            description   TEXT,
            posted_date   TEXT,
            closing_date  TEXT,
            job_url       TEXT,
            apply_url     TEXT,
            raw_record    TEXT NOT NULL,
            first_seen    TEXT,
            last_seen     TEXT,
            PRIMARY KEY (source, job_id)
        )
        """
    )
    ensure_seen_columns(conn)
    conn.execute(
        "CREATE TABLE IF NOT EXISTS api_calls (source TEXT NOT NULL, day TEXT NOT NULL, "
        "calls INTEGER NOT NULL, PRIMARY KEY (source, day))"
    )
    conn.commit()
    return conn


_TOUCHES = {}         # id(conn) -> sightings written by is_known but not committed yet
TOUCH_COMMIT_EVERY = 100


def ensure_seen_columns(conn):
    """Lifecycle tracking: add first_seen / last_seen (ISO dates) to an older jobs table. Safe to call again.
    first_seen stays NULL for jobs stored before tracking began (we do not know when they appeared)."""
    cols = {r[1] for r in conn.execute("PRAGMA table_info(jobs)")}   # cheap; not cached (a closed connection's id can be reused)
    for c in ("first_seen", "last_seen"):
        if c not in cols:
            conn.execute(f"ALTER TABLE jobs ADD COLUMN {c} TEXT")


def is_known(conn, source, job_id):
    """True if the job is already stored.  A True answer also counts as a sighting today (last_seen), because every
    connector that skips stored jobs calls this when the job turns up in the site's list.  Never raises for the stamp."""
    known = conn.execute("SELECT 1 FROM jobs WHERE source = ? AND job_id = ?", (source, job_id)).fetchone() is not None
    if known:
        try:
            ensure_seen_columns(conn)
            today = date.today().isoformat()
            if conn.execute("UPDATE jobs SET last_seen = ? WHERE source = ? AND job_id = ? "
                            "AND (last_seen IS NULL OR last_seen < ?)", (today, source, job_id, today)).rowcount:
                _TOUCHES[id(conn)] = _TOUCHES.get(id(conn), 0) + 1
                if _TOUCHES[id(conn)] >= TOUCH_COMMIT_EVERY:
                    conn.commit()
                    _TOUCHES[id(conn)] = 0
        except sqlite3.Error:
            pass
    return known


def flush_seen(conn):
    """Commit sightings written by is_known that have not been committed yet (call before conn.close())."""
    if _TOUCHES.get(id(conn)):
        conn.commit()
        _TOUCHES[id(conn)] = 0


def save_job(conn, job):
    ensure_seen_columns(conn)
    conn.execute(
        """
        INSERT INTO jobs (job_id, source, title, company, location, salary,
                          description, posted_date, closing_date, job_url,
                          apply_url, raw_record, first_seen, last_seen)
        VALUES (:job_id, :source, :title, :company, :location, :salary,
                :description, :posted_date, :closing_date, :job_url,
                :apply_url, :raw_record, :_seen, :_seen)
        ON CONFLICT(source, job_id) DO UPDATE SET
            title=excluded.title, company=excluded.company, location=excluded.location,
            salary=excluded.salary, description=excluded.description,
            posted_date=excluded.posted_date, closing_date=excluded.closing_date,
            job_url=excluded.job_url, apply_url=excluded.apply_url,
            raw_record=excluded.raw_record, last_seen=excluded.last_seen
        """,
        {**job, "_seen": date.today().isoformat()},
    )
    conn.commit()
    _TOUCHES[id(conn)] = 0


def count_call(conn, source):
    conn.execute(
        "INSERT INTO api_calls (source, day, calls) VALUES (?, ?, 1) "
        "ON CONFLICT(source, day) DO UPDATE SET calls = calls + 1",
        (source, date.today().isoformat()),
    )
    conn.commit()


def calls_total(conn, source):
    return conn.execute("SELECT COALESCE(SUM(calls), 0) FROM api_calls WHERE source = ?", (source,)).fetchone()[0]


def clean(text):
    """Strip tags and decode entities (&amp; &nbsp; etc.)."""
    return html.unescape(re.sub(r"<[^>]+>", "", text or "")).replace("\xa0", " ").strip()


def conn_raw(conn, source, job_id):
    row = conn.execute("SELECT raw_record FROM jobs WHERE source = ? AND job_id = ?", (source, job_id)).fetchone()
    return row[0] if row else None


UNK = "_unknown_"
CSV_COLUMNS = ["job_id", "company", "title", "location", "salary", "posted_date", "closing_date", "job_url"]


def calls_today(conn, source):
    return conn.execute("SELECT COALESCE(SUM(calls), 0) FROM api_calls WHERE source = ? AND day = ?",
                        (source, date.today().isoformat())).fetchone()[0]


def money(lo, hi, symbol="£"):
    """'£30,000 - £35,000' / '£30,000' / '' (caller stores UNK) from numbers that may be None or 0."""
    lo, hi = lo or None, hi or None
    if not lo and not hi:
        return ""
    if lo and hi and lo != hi:
        return f"{symbol}{lo:,.0f} - {symbol}{hi:,.0f}"
    return f"{symbol}{(hi or lo):,.0f}"


def export_csv(conn, source, csv_file):
    """Write the source's jobs to csv_file in stored (scrape) order; return the row count."""
    import csv
    rows = conn.execute("SELECT " + ", ".join(CSV_COLUMNS) + " FROM jobs WHERE source = ? ORDER BY rowid ASC",
                        (source,)).fetchall()
    tmp = csv_file + ".tmp"
    with open(tmp, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(CSV_COLUMNS)
        w.writerows([["" if v is None else v for v in r] for r in rows])
    os.replace(tmp, csv_file)
    return len(rows)
