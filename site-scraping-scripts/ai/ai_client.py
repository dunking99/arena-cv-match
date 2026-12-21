"""Shared AI helper for the job dashboard (OpenAI-style chat service, here OmniRoute). Standard library only.

    sys.path.insert(0, os.path.join(SCRIPTS, "ai")); import ai_client
    text = ai_client.ask("...", system="...", feature="gym")
    data = ai_client.ask_json("...", feature="job_reader", check=lambda d: "level" in d)
    found = ai_client.search("...", feature="dossiers")   # web search: {"text": ..., "sources": [{"title", "url"}]}

Settings: environment variables, else lines NAME=value in ai/.env (or the file named by AI_ENV_FILE):
    OMNIROUTE_API_KEY, AI_BASE_URL, AI_MODEL, AI_DAILY_LIMIT, AI_MIN_INTERVAL (seconds), AI_DB, AI_CONNECTION, AI_LOG
AI_CONNECTION is an OmniRoute account id to use (blank = OmniRoute chooses). Mission Control's two dropdowns save
the account and model in account.json next to .env, which wins over both.
Replies are saved in ai/ai.sqlite, so the same question is not sent twice. Prompts are not saved there.
AI_LOG=on writes every prompt and reply, with the time, to a text file in ai/job-history/. It is off by default,
and the file holds the CV and details in plain text. The file is named for the time the first logged request of that run was made.
    python ai_client.py status     is it set up? (sends nothing)
    python ai_client.py ping       one tiny real request
"""
import hashlib
import json
import os
import re
import sqlite3
import sys
import threading
import time
import urllib.error
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime

HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULTS = {"OMNIROUTE_API_KEY": "", "AI_BASE_URL": "http://127.0.0.1:20128/v1",
            "AI_MODEL": "agy/gemini-3.5-flash-lite", "AI_DAILY_LIMIT": "300", "AI_CONNECTION": "",
            "AI_MIN_INTERVAL": "1", "AI_DB": os.path.join(HERE, "ai.sqlite"), "AI_LOG": "off"}
LOG_DIR = os.path.join(HERE, "job-history")


class AIError(Exception):
    """Any AI failure. Catch this and carry on without AI."""


class AIOff(AIError):
    """Not set up, not reachable, or the key was refused."""


class AILimit(AIError):
    """Our daily limit, or the service's, has been reached."""


class AIBadReply(AIError):
    """The reply was empty, cut off or not in the expected form."""


_fake = None
_lock = threading.Lock()
_last_sent = 0.0


def set_fake(function):
    """For tests: function(prompt, system) -> reply text. Nothing is sent. set_fake(None) switches it off."""
    global _fake
    _fake = function


def settings():
    values = dict(DEFAULTS)
    path = os.environ.get("AI_ENV_FILE") or os.path.join(HERE, ".env")
    try:
        with open(path, encoding="utf-8-sig") as f:
            for line in f:
                name, eq, value = line.strip().partition("=")
                if eq and name.strip() in values:
                    values[name.strip()] = value.strip().strip('"').strip("'")
    except OSError:
        pass
    for name in values:
        if os.environ.get(name):
            values[name] = os.environ[name]
    try:
        with open(os.path.join(os.path.dirname(os.path.abspath(path)), "account.json"), encoding="utf-8") as f:
            saved = json.load(f)
        for field, name in (("connection", "AI_CONNECTION"), ("model", "AI_MODEL")):
            if field in saved and (saved[field] or field == "connection"):
                values[name] = str(saved[field])
    except (OSError, ValueError, TypeError):
        pass
    return values


def _db(s):
    con = sqlite3.connect(s["AI_DB"], timeout=30)
    con.execute("CREATE TABLE IF NOT EXISTS answers(key TEXT PRIMARY KEY, feature TEXT, model TEXT, reply TEXT, made_at TEXT)")
    con.execute("CREATE TABLE IF NOT EXISTS usage(day TEXT, feature TEXT, requests INTEGER, failed INTEGER, "
                "tokens INTEGER, PRIMARY KEY(day, feature))")
    return con


def _run(s, sql, args=()):
    con = _db(s)
    try:
        with con:
            return con.execute(sql, args).fetchall()
    finally:
        con.close()


def used_today(s=None):
    s = s or settings()
    return _run(s, "SELECT COALESCE(SUM(requests), 0) FROM usage WHERE day=?", (date.today().isoformat(),))[0][0]


def status():
    """Dictionary for a settings panel. Sends nothing, so 'ready' does not prove the service answers."""
    s = settings()
    used, limit = used_today(s), int(s["AI_DAILY_LIMIT"])
    reason = "" if s["OMNIROUTE_API_KEY"] else "no OMNIROUTE_API_KEY in ai/.env"
    if not reason and used >= limit:
        reason = "daily limit reached"
    return {"ready": not reason, "reason": reason, "model": s["AI_MODEL"], "base_url": s["AI_BASE_URL"],
            "used_today": used, "daily_limit": limit}


def _reserve(s, feature):
    """Count one request before it is sent, refusing if today's limit is used up (safe across processes)."""
    con = _db(s)
    try:
        con.isolation_level = None
        con.execute("BEGIN IMMEDIATE")
        day = date.today().isoformat()
        used = con.execute("SELECT COALESCE(SUM(requests), 0) FROM usage WHERE day=?", (day,)).fetchone()[0]
        if used >= int(s["AI_DAILY_LIMIT"]):
            con.execute("ROLLBACK")
            raise AILimit(f"daily limit of {s['AI_DAILY_LIMIT']} AI requests reached")
        con.execute("INSERT INTO usage VALUES (?,?,1,0,0) ON CONFLICT(day, feature) DO UPDATE SET requests=requests+1",
                    (day, feature))
        con.execute("COMMIT")
    finally:
        con.close()


def _read_reply(raw):
    """(text, tokens, finish reason) from a normal JSON reply, or from a streamed one if the service streams anyway."""
    if raw.lstrip().startswith(("data:", "event:", ":")):
        parts, finish = [], None
        for line in raw.splitlines():
            if line.startswith("data:") and line[5:].strip() != "[DONE]":
                for choice in json.loads(line[5:]).get("choices") or []:
                    parts.append((choice.get("delta") or {}).get("content") or "")
                    finish = choice.get("finish_reason") or finish
        return "".join(parts), 0, finish
    body = json.loads(raw)
    choice = body["choices"][0]
    text = choice["message"].get("content") or ""
    if isinstance(text, list):
        text = "".join(p.get("text", "") for p in text if isinstance(p, dict))
    return text, (body.get("usage") or {}).get("total_tokens") or 0, choice.get("finish_reason")


def _send(s, prompt, system, temperature, max_tokens, feature):
    global _last_sent
    key = s["OMNIROUTE_API_KEY"]
    if not key:
        raise AIOff("AI is not set up: no OMNIROUTE_API_KEY in ai/.env")
    messages = ([{"role": "system", "content": system}] if system else []) + [{"role": "user", "content": prompt}]
    data = json.dumps({"model": s["AI_MODEL"], "messages": messages, "temperature": temperature,
                       "max_tokens": max_tokens, "stream": False}).encode()
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "PersonalJobFinder/1.0"}
    if s["AI_CONNECTION"]:
        headers["x-omniroute-connection"] = s["AI_CONNECTION"]
    request = urllib.request.Request(s["AI_BASE_URL"].rstrip("/") + "/chat/completions", data=data, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in (1, 2):
        _reserve(s, feature)
        with _lock:
            time.sleep(max(0.0, _last_sent + float(s["AI_MIN_INTERVAL"]) - time.monotonic()))
            _last_sent = time.monotonic()
        try:
            with opener.open(request, timeout=90) as response:
                raw = response.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace").replace(key, "[key]")[:200]
            _failed(s, feature)
            if e.code in (401, 403):
                raise AIOff(f"the AI service refused the key (HTTP {e.code}) {detail}") from None
            if e.code == 429:
                raise AILimit(f"the AI service says too many requests (HTTP 429) {detail}") from None
            if e.code >= 500 and attempt == 1:
                time.sleep(3)
                continue
            raise (AIOff if e.code == 404 else AIError)(f"AI request failed (HTTP {e.code}) {detail}") from None
        except OSError as e:                      # connection refused, timeout, dropped connection
            _failed(s, feature)
            raise AIOff(f"could not reach the AI service at {s['AI_BASE_URL']}: {e}") from None
    try:
        text, tokens, finish = _read_reply(raw)
    except (ValueError, KeyError, IndexError, TypeError, AttributeError):
        _failed(s, feature)
        raise AIBadReply("the AI service sent something unreadable") from None
    if tokens:
        _run(s, "UPDATE usage SET tokens=tokens+? WHERE day=? AND feature=?", (tokens, date.today().isoformat(), feature))
    if finish == "length":
        raise AIBadReply("the reply was cut off: ask for less, or raise max_tokens")
    if not text.strip():
        raise AIBadReply("the reply was empty")
    return text.strip()


def _failed(s, feature):
    _run(s, "UPDATE usage SET failed=failed+1 WHERE day=? AND feature=?", (date.today().isoformat(), feature))


_log_file = None
_log_lock = threading.Lock()


def _log_entry(s, feature, model, system, prompt, reply, outcome):
    """Append one request and its reply to this run's file in LOG_DIR. Does nothing unless AI_LOG=on."""
    global _log_file
    if s["AI_LOG"].strip().lower() != "on":
        return
    with _log_lock:
        if _log_file is None:
            os.makedirs(LOG_DIR, exist_ok=True)
            stamp = datetime.now().strftime("%d-%m-%Y - %H_%M_%S")
            path, n = os.path.join(LOG_DIR, stamp + ".txt"), 2
            while os.path.exists(path):              # two runs in the same second
                path, n = os.path.join(LOG_DIR, f"{stamp} ({n}).txt"), n + 1
            _log_file = path
        with open(_log_file, "a", encoding="utf-8") as f:
            f.write(f"\n===== {datetime.now().strftime('%H:%M:%S')} | {feature} | {model} | {outcome} =====\n"
                    f"--- system\n{system}\n--- prompt\n{prompt}\n--- reply\n{reply}\n")


def ask(prompt, system="", feature="other", temperature=0.2, max_tokens=2000, cache=True, check=None):
    """Reply text. check(text) -> bool rejects a bad reply (rejected replies are never saved)."""
    s = settings()
    model = "fake" if _fake else s["AI_MODEL"]
    key = hashlib.sha256(json.dumps([model, system, prompt, temperature, max_tokens]).encode()).hexdigest()
    if cache:
        for (old,) in _run(s, "SELECT reply FROM answers WHERE key=?", (key,)):
            if _passes(check, old):
                _log_entry(s, feature, model, system, prompt, old, "from saved copy (no request sent)")
                return old
    try:
        text = _fake(prompt, system) if _fake else _send(s, prompt, system, temperature, max_tokens, feature)
    except AIError as e:
        _log_entry(s, feature, model, system, prompt, "", f"error: {e}")
        raise
    if not _passes(check, text):
        _log_entry(s, feature, model, system, prompt, text, "rejected by check")
        raise AIBadReply("the reply did not pass the check")
    _log_entry(s, feature, model, system, prompt, text, "ok")
    if cache:
        _run(s, "INSERT OR REPLACE INTO answers VALUES (?,?,?,?,?)",
             (key, feature, model, text, datetime.now().isoformat(timespec="seconds")))
    return text


def _passes(check, value):
    if check is None:
        return True
    try:
        return bool(check(value))
    except Exception:
        return False


def search(prompt, system="", feature="other", max_tokens=2500):
    """Ask with web search switched on: {"text": reply, "sources": [{"title", "url"}]}. Never answered from a saved copy."""
    s = settings()
    model = "fake" if _fake else s["AI_MODEL"]
    try:
        result = _search(prompt, system, feature, max_tokens)
    except AIError as e:
        _log_entry(s, feature, model, system, prompt, "", f"error: {e}")
        raise
    _log_entry(s, feature, model, system, prompt, result["text"], "ok")
    return result


def _search(prompt, system="", feature="other", max_tokens=2500):
    """The web-search request itself. Uses OmniRoute's /messages format with streaming, the one that passes the search sources back."""
    if _fake:
        reply = _fake(prompt, system)
        if isinstance(reply, dict):
            return reply
        if not reply:
            raise AIBadReply("the reply was empty")
        return {"text": reply, "sources": []}
    s = settings()
    key = s["OMNIROUTE_API_KEY"]
    if not key:
        raise AIOff("AI is not set up: no OMNIROUTE_API_KEY in ai/.env")
    body = {"model": s["AI_MODEL"], "max_tokens": max_tokens, "temperature": 0.1, "stream": True,
            "tools": [{"type": "web_search_20250305", "name": "web_search", "max_uses": 5}],
            "messages": [{"role": "user", "content": prompt}]}
    if system:
        body["system"] = system
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": "PersonalJobFinder/1.0",
               "Accept": "text/event-stream", "anthropic-version": "2023-06-01", "x-omniroute-no-cache": "true"}
    if s["AI_CONNECTION"]:
        headers["x-omniroute-connection"] = s["AI_CONNECTION"]
    request = urllib.request.Request(s["AI_BASE_URL"].rstrip("/") + "/messages", data=json.dumps(body).encode(), headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    for attempt in (1, 2):
        _reserve(s, feature)
        try:
            with opener.open(request, timeout=120) as response:
                raw = response.read().decode("utf-8", errors="replace")
            break
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", errors="replace").replace(key, "[key]")[:200]
            _failed(s, feature)
            if e.code in (401, 403):
                raise AIOff(f"the AI service refused the key (HTTP {e.code}) {detail}") from None
            if e.code == 429:
                raise AILimit(f"the AI service says too many requests (HTTP 429) {detail}") from None
            if e.code >= 500 and attempt == 1:
                time.sleep(3)
                continue
            raise AIError(f"AI search failed (HTTP {e.code}) {detail}") from None
        except OSError as e:
            _failed(s, feature)
            raise AIOff(f"could not reach the AI service at {s['AI_BASE_URL']}: {e}") from None
    try:
        text, sources = _read_search(raw)
    except (ValueError, KeyError, TypeError, AttributeError):
        _failed(s, feature)
        raise AIBadReply("the AI service sent something unreadable") from None
    if not text.strip():
        _failed(s, feature)
        raise AIBadReply("the reply was empty")
    return {"text": text.strip(), "sources": _real_addresses(sources)}


def _read_search(raw):
    """(text, sources) from a streamed /messages reply."""
    text, sources = [], []
    for line in raw.splitlines():
        if not line.startswith("data:") or line[5:].strip() in ("", "[DONE]"):
            continue
        event = json.loads(line[5:])
        delta, block = event.get("delta") or {}, event.get("content_block") or {}
        if delta.get("type") == "text_delta":
            text.append(delta.get("text") or "")
        if block.get("type") == "text":
            text.append(block.get("text") or "")
        if block.get("type") == "web_search_tool_result":
            sources += [{"title": str(r.get("title") or ""), "url": str(r.get("url") or "")}
                        for r in block.get("content") or [] if str(r.get("url") or "").startswith(("https://", "http://"))]
    return "".join(text), sources


class _Stay(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def _real_address(source):
    """Search sources arrive as Google forwarding links, which expire: swap in the address of the page itself."""
    if "grounding-api-redirect" not in source["url"]:
        return source
    try:
        urllib.request.build_opener(_Stay).open(urllib.request.Request(
            source["url"], method="HEAD", headers={"User-Agent": "PersonalJobFinder/1.0"}), timeout=8).close()
    except urllib.error.HTTPError as e:
        target = e.headers.get("Location") or ""
        if target.startswith(("https://", "http://")):
            return {"title": source["title"], "url": target}
    except OSError:
        pass
    return source


def _real_addresses(sources):
    with ThreadPoolExecutor(max_workers=6) as pool:
        found = list(pool.map(_real_address, sources[:12]))
    return list({x["url"]: x for x in found}.values())


def parse_json(text):
    """The first JSON object or list in a reply, ignoring code fences and chatter around it."""
    start = re.search(r"[\[{]", text)
    if not start:
        raise AIBadReply("no JSON in the reply")
    try:
        return json.JSONDecoder().raw_decode(text[start.start():])[0]
    except ValueError:
        raise AIBadReply("the JSON in the reply is broken") from None


def ask_json(prompt, system="", feature="other", check=None, **options):
    """Parsed JSON. check(value) -> bool. A bad reply is asked for once more, then AIBadReply is raised."""
    system = (system + "\n" if system else "") + "Reply with one JSON value only, with no other text."
    good = lambda text: _passes(check, parse_json(text))
    try:
        return parse_json(ask(prompt, system, feature, check=good, **options))
    except AIBadReply:
        again = prompt + "\n\nYour previous reply was invalid. Follow the requested JSON form exactly."
        return parse_json(ask(again, system, feature, check=good, **options))


def main(argv):
    if argv == ["status"]:
        print(json.dumps(status(), indent=2))
        return 0
    if argv == ["ping"]:
        try:
            print("Reply:", ask("Reply with the single word OK.", feature="ping", cache=False)[:200])
            return 0
        except AIError as e:
            print(f"{type(e).__name__}: {e}")
            return 1
    print(__doc__)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
