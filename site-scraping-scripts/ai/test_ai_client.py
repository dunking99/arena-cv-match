"""Offline test of ai_client.py against a pretend service on this computer. Nothing leaves the machine.
    python test_ai_client.py
"""
import json
import os
import re
import sys
import tempfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ai_client as ai  # noqa: E402

SEEN, PLAN = [], []     # requests received; replies to give next: (status, body text)


def ok(text, finish="stop"):
    return 200, json.dumps({"choices": [{"message": {"content": text}, "finish_reason": finish}], "usage": {"total_tokens": 7}})


class Pretend(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        SEEN.append((self.path, self.headers["Authorization"], body))
        status, text = PLAN.pop(0) if PLAN else ok("OK")
        self.send_response(status)
        self.end_headers()
        self.wfile.write(text.encode())

    def log_message(self, *a):
        pass


FAILS = []
COUNT = [0]


def check(name, good):
    COUNT[0] += 1
    print(("ok    " if good else "FAIL  ") + name)
    if not good:
        FAILS.append(name)


def raises(kind, fn):
    try:
        fn()
    except kind as e:
        return str(e) or True
    except Exception as e:
        print("      got", type(e).__name__, e)
    return False


def main():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Pretend)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    with tempfile.TemporaryDirectory() as tmp:
        for name in ai.DEFAULTS:
            os.environ.pop(name, None)
        env = os.path.join(tmp, ".env")
        os.environ["AI_ENV_FILE"] = env
        os.environ["AI_DB"] = os.path.join(tmp, "ai.sqlite")
        check("no key: status not ready", not ai.status()["ready"])
        check("no key: AIOff", raises(ai.AIOff, lambda: ai.ask("x")))
        check("no key: nothing counted or sent", ai.used_today() == 0 and not SEEN)
        with open(env, "w") as f:
            f.write(f'OMNIROUTE_API_KEY="secret-123"\nAI_BASE_URL=http://127.0.0.1:{server.server_port}/v1\n'
                    "AI_MIN_INTERVAL=0\nAI_DAILY_LIMIT=40\n")
        check("key read from .env", ai.status()["ready"])
        check("reply returned", ai.ask("hello", system="be brief", feature="t") == "OK")
        path, auth, body = SEEN[-1]
        check("request address and key", path == "/v1/chat/completions" and auth == "Bearer secret-123")
        check("request body", body["model"] == "agy/gemini-3.5-flash-lite" and body["stream"] is False
              and [m["role"] for m in body["messages"]] == ["system", "user"])
        n = len(SEEN)
        check("same question answered from the saved copy", ai.ask("hello", system="be brief") == "OK" and len(SEEN) == n)
        ai.ask("hello", system="be brief", cache=False)
        check("cache=False sends again", len(SEEN) == n + 1)
        PLAN.append((200, 'data: {"choices":[{"delta":{"content":"Hel"}}]}\n\ndata: {"choices":[{"delta":{"content":"lo"},'
                          '"finish_reason":"stop"}]}\n\ndata: [DONE]\n'))
        check("streamed reply joined", ai.ask("s") == "Hello")
        for code, kind in ((401, ai.AIOff), (403, ai.AIOff), (404, ai.AIOff), (429, ai.AILimit), (400, ai.AIError)):
            PLAN.append((code, "bad secret-123"))
            message = raises(kind, lambda: ai.ask(f"code {code}"))
            check(f"HTTP {code} gives {kind.__name__}, key hidden", message and "secret-123" not in str(message))
        PLAN.extend([(500, "x"), ok("recovered")])
        check("one retry after a server error", ai.ask("flaky") == "recovered")
        PLAN.append(ok("half", "length"))
        check("cut-off reply rejected", raises(ai.AIBadReply, lambda: ai.ask("long")))
        PLAN.append(ok("   "))
        check("empty reply rejected", raises(ai.AIBadReply, lambda: ai.ask("blank")))
        PLAN.append((200, "<html>"))
        check("unreadable reply rejected", raises(ai.AIBadReply, lambda: ai.ask("html")))
        PLAN.append(ok('Sure:\n```json\n{"level": "graduate"}\n```'))
        check("JSON found inside chatter", ai.ask_json("j1") == {"level": "graduate"})
        PLAN.extend([ok('{"wrong": 1}'), ok('{"level": "mid"}')])
        n = len(SEEN)
        check("bad JSON asked once more", ai.ask_json("j2", check=lambda d: "level" in d) == {"level": "mid"} and len(SEEN) == n + 2)
        PLAN.extend([ok("nope"), ok("still no")])
        check("twice bad gives AIBadReply", raises(ai.AIBadReply, lambda: ai.ask_json("j3")))
        os.environ["AI_DAILY_LIMIT"] = str(ai.used_today())
        n = len(SEEN)
        check("daily limit stops sending", raises(ai.AILimit, lambda: ai.ask("over")) and len(SEEN) == n)
        check("saved answers still work at the limit", ai.ask("hello", system="be brief") == "OK")
        del os.environ["AI_DAILY_LIMIT"]
        os.environ["AI_BASE_URL"] = "http://127.0.0.1:9/v1"
        check("service not running gives AIOff", raises(ai.AIOff, lambda: ai.ask("down")))
        ai.set_fake(lambda prompt, system: "pretend " + prompt)
        n, used = len(SEEN), ai.used_today()
        check("fake mode sends and counts nothing", ai.ask("f") == "pretend f" and len(SEEN) == n and ai.used_today() == used)
        ai.set_fake(None)
        # AI_LOG: off by default; on writes every request and reply to one file per run
        os.environ["AI_BASE_URL"] = f"http://127.0.0.1:{server.server_port}/v1"
        os.environ["AI_DAILY_LIMIT"] = "1000"
        logs = os.path.join(tmp, "job-history")
        ai.LOG_DIR, ai._log_file = logs, None
        PLAN.append(ok("not logged"))
        ai.ask("log-off question")
        check("AI_LOG off (default): no log folder made", not os.path.exists(logs))
        os.environ["AI_LOG"] = "on"
        PLAN.append(ok("logged reply"))
        ai.ask("log-on question", system="log-on system")
        PLAN.append(ok("bad reply"))
        check("rejected reply logged and raised", raises(ai.AIBadReply, lambda: ai.ask("log-check question", check=lambda t: False)))
        PLAN.append((400, "bad request"))
        check("error logged and raised", raises(ai.AIError, lambda: ai.ask("log-error question")))
        ai.ask("log-on question", system="log-on system")          # saved copy: nothing new to log
        files = os.listdir(logs)
        check("one file for the run, named dd-mm-yyyy - HH_MM_SS", len(files) == 1
              and re.fullmatch(r"\d{2}-\d{2}-\d{4} - \d{2}_\d{2}_\d{2}\.txt", files[0]) is not None)
        with open(os.path.join(logs, files[0]), encoding="utf-8") as f:
            log = f.read()
        check("prompt, system text and reply logged", "log-on question" in log and "log-on system" in log and "logged reply" in log)
        check("outcomes logged", "rejected by check" in log and "error: AI request failed (HTTP 400)" in log)
        check("saved copy logged too, marked as no request sent", log.count("log-on question") == 2
              and "from saved copy (no request sent)" in log)
        check("key not logged", "secret-123" not in log)
        del os.environ["AI_LOG"], os.environ["AI_DAILY_LIMIT"]
        ai.LOG_DIR, ai._log_file = os.path.join(ai.HERE, "job-history"), None
        with open(os.environ["AI_DB"], "rb") as f:
            check("key and prompts are not saved", b"secret-123" not in f.read())
    server.shutdown()
    print(f"{COUNT[0] - len(FAILS)} of {COUNT[0]} checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
