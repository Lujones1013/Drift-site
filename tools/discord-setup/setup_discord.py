#!/usr/bin/env python3
"""Build the community Discord: roles, private channels, starter posts.

    python3 setup_discord.py --dry-run          show the plan, change nothing
    python3 setup_discord.py SERVER_ID          build it

Only adds things. Roles and channels that already exist by name are left alone.
Token: DISCORD_BOT_TOKEN, or a placeholder when a proxy adds the real one.
"""
import json
import os
import sys
import time
import urllib.error
import urllib.request

API = os.environ.get("DISCORD_API", "https://discord.com/api/v10")
TOKEN = os.environ.get("DISCORD_BOT_TOKEN", "placeholder")

VIEW, SEND = 1 << 10, 1 << 11
THREADS = (1 << 35) | (1 << 36) | (1 << 38)  # public, private, send in threads
MANAGE = (1 << 4) | (1 << 28)  # manage channels, manage roles
INVITE_PERMISSIONS = VIEW | SEND | THREADS | MANAGE

ROLES = [("Pro", 0xE67E22), ("Member", 0x3498DB), ("Founding Member", 0xF1C40F)]

ALL, MEMBERS, PRO = None, ("Member", "Pro"), ("Pro",)

# category, who can see it, [(channel, read-only?, topic, starter post)]
LAYOUT = [
    ("START HERE", ALL, [
        ("welcome", True, "What this place is", "Welcome! This is a community for car scans, 3D printed parts and builds. Chat and raw scans are free. Paid members also get cleaned-up scans every month, printing tips and money off STL kits."),
        ("rules", True, "Read before posting", "1. Be decent to each other.\n2. Don't share or resell member files.\n3. No spam or self-promo without asking.\n4. Only post scans and files you have the right to share."),
        ("announcements", True, "New scans and news", None),
    ]),
    ("COMMUNITY", ALL, [
        ("general", False, "Talk about anything", None),
        ("show-your-build", False, "Post your car and your prints", None),
        ("free-raw-scans", True, "Links to the free raw scans", None),
        ("scan-previews", True, "Previews of new cleaned-up scans", None),
    ]),
    ("CUSTOM PARTS", ALL, [
        ("how-to-order", True, "How custom parts work", "Post in #part-requests with your car (make, model, year), what you need, photos and measurements. Each job is quoted separately and needs a deposit before work starts."),
        ("part-requests", False, "Ask for a custom part", None),
    ]),
    ("MEMBERS", MEMBERS, [
        ("member-chat", False, "Members only", None),
        ("member-scans", True, "This month's cleaned-up scans", None),
        ("kit-discounts", True, "Member codes for STL kits", None),
        ("printing-tips", False, "Settings, materials, tricks", None),
        ("scan-votes", False, "Suggest and vote on the next scan", None),
    ]),
    ("PRO", PRO, [
        ("pro-scans", True, "Extra cleaned-up scans each month", None),
        ("priority-requests", False, "Requests from Pro members go first", None),
    ]),
]


def call(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    for _ in range(6):
        req = urllib.request.Request(API + path, data, method=method, headers={
            "Authorization": "Bot " + TOKEN,
            "Content-Type": "application/json",
            "User-Agent": "DiscordBot (https://example.com, 1.0)",
        })
        try:
            with urllib.request.urlopen(req, timeout=30) as r:
                raw = r.read()
                return json.loads(raw) if raw else None
        except urllib.error.HTTPError as e:
            text = e.read().decode(errors="replace")
            if e.code == 429:
                time.sleep(float(e.headers.get("Retry-After") or 2))
                continue
            sys.exit(f"{method} {path} failed: {e.code} {text[:300]}")
    sys.exit(f"{method} {path}: still rate limited, run it again later")


def overwrites(audience, read_only, guild, bot, roles):
    lock = SEND | THREADS if read_only else 0
    rules = [{"id": bot, "type": 1, "allow": str(VIEW | SEND), "deny": "0"}]
    if audience is None:
        if lock:
            rules.append({"id": guild, "type": 0, "allow": "0", "deny": str(lock)})
    else:
        rules.append({"id": guild, "type": 0, "allow": "0", "deny": str(VIEW | lock)})
        rules += [{"id": roles[r], "type": 0, "allow": str(VIEW), "deny": "0"} for r in audience]
    return rules


def show_plan():
    print("Roles:", ", ".join(name for name, _ in ROLES))
    for category, audience, channels in LAYOUT:
        print(f"\n{category}  ({'everyone' if audience is None else ' + '.join(audience)})")
        for name, read_only, topic, _ in channels:
            print(f"  #{name}{' [read-only]' if read_only else ''} - {topic}")
    print("\nBot invite permissions number:", INVITE_PERMISSIONS)


def build(guild):
    bot = call("GET", "/users/@me")["id"]
    print("Server:", call("GET", f"/guilds/{guild}")["name"])

    roles = {r["name"]: r["id"] for r in call("GET", f"/guilds/{guild}/roles")}
    for name, color in ROLES:
        if name not in roles:
            roles[name] = call("POST", f"/guilds/{guild}/roles", {
                "name": name, "color": color, "hoist": True, "permissions": "0"})["id"]
            print("+ role", name)

    existing = call("GET", f"/guilds/{guild}/channels")
    categories = {c["name"].upper(): c["id"] for c in existing if c["type"] == 4}
    channels_now = {c["name"] for c in existing if c["type"] != 4}
    for category, audience, channels in LAYOUT:
        if category not in categories:
            categories[category] = call("POST", f"/guilds/{guild}/channels", {
                "name": category, "type": 4,
                "permission_overwrites": overwrites(audience, False, guild, bot, roles)})["id"]
            print("+ category", category)
        for name, read_only, topic, post in channels:
            if name in channels_now:
                print(f"  #{name} already exists, left alone (check who can see it)")
                continue
            channel = call("POST", f"/guilds/{guild}/channels", {
                "name": name, "type": 0, "topic": topic, "parent_id": categories[category],
                "permission_overwrites": overwrites(audience, read_only, guild, bot, roles)})
            print(f"  + #{name}")
            if post:
                call("POST", f"/channels/{channel['id']}/messages", {"content": post})
    print("Done.")


if __name__ == "__main__":
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    show_plan() if sys.argv[1] == "--dry-run" else build(sys.argv[1])
