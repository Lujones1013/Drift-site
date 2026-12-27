"""Runs setup_discord.py twice against a fake Discord API."""
import json, os, subprocess, sys, threading
from http.server import BaseHTTPRequestHandler, HTTPServer

roles = [{"id": "1", "name": "@everyone"}]
channels = [{"id": "50", "name": "general", "type": 0}]
posts, n, limited = [], [100], [False]


class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass

    def out(self, obj, code=200):
        self.send_response(code)
        if code == 429: self.send_header("Retry-After", "0.1")
        self.end_headers(); self.wfile.write(json.dumps(obj).encode())

    def do_GET(self):
        p = self.path
        self.out({"id": "9"} if p == "/users/@me" else roles if p.endswith("/roles")
                 else channels if p.endswith("/channels") else {"name": "Test"})

    def do_POST(self):
        b = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if not limited[0]:
            limited[0] = True
            return self.out({}, 429)
        n[0] += 1; b["id"] = str(n[0])
        (posts if "messages" in self.path else roles if self.path.endswith("roles") else channels).append(b)
        self.out(b)


s = HTTPServer(("127.0.0.1", 0), H)
threading.Thread(target=s.serve_forever, daemon=True).start()
env = {**os.environ, "DISCORD_API": f"http://127.0.0.1:{s.server_port}", "NO_PROXY": "127.0.0.1", "no_proxy": "127.0.0.1"}
script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "setup_discord.py")
run = lambda: subprocess.run([sys.executable, script, "1"], env=env, check=True, capture_output=True, text=True).stdout
run(); first = (len(roles), len(channels), len(posts)); run()
assert first == (len(roles), len(channels), len(posts)), "second run added things"
rid = {r["name"]: r["id"] for r in roles}


def can(channel, role, bit):
    c = next(c for c in channels if c["name"] == channel)
    o = {x["id"]: x for x in c["permission_overwrites"]}
    ok = not int(o.get("1", {"deny": 0})["deny"]) & bit
    if role and rid[role] in o: ok = ok or bool(int(o[rid[role]]["allow"]) & bit)
    return ok


V, S = 1 << 10, 1 << 11
for ch, role, bit, want in [
    ("welcome", None, V, True), ("welcome", None, S, False), ("part-requests", None, S, True),
    ("member-scans", None, V, False), ("member-scans", "Member", V, True), ("member-scans", "Member", S, False),
    ("member-chat", "Member", S, True), ("member-chat", "Pro", V, True),
    ("free-raw-scans", None, V, True), ("kit-discounts", None, V, False), ("kit-discounts", "Member", V, True),
    ("pro-scans", "Member", V, False), ("pro-scans", "Pro", V, True), ("pro-scans", None, V, False),
]:
    assert can(ch, role, bit) == want, (ch, role, bit)
print("ok", first)
