"""Side Quests: a two-player errand/quest board for phones.

One person posts a quest (title, note, optional map pin, heart reward); the
other gets an ntfy push, sees it on a map, taps "On it", then "Done".
Hearts earned are the score.

Everything personal (names, sign-in keys or emails, ntfy topics) lives in a
config file OUTSIDE the code: config.json next to this file, or the path in
SIDEQUESTS_CONF. Create it with make_config.py.

Sign-in, set by "auth" in the config:
  "link"    each player has a long random key; opening /join/<key> once on a
            phone sets a cookie. Needs nothing but HTTPS in front.
  "access"  Cloudflare Access (one-time email code) sits in front of the
            hostname; the signed Cf-Access-Jwt-Assertion is verified here and
            the email picks the player.

Dev mode (SIDEQUESTS_DEV=1, never in a real deployment): ?as=<player id>
picks a player with no sign-in, for local testing only.
"""
import base64
import hmac
import json
import math
import os
import sqlite3
import sys
import time
import urllib.request
from pathlib import Path

import jwt
from flask import Flask, abort, g, jsonify, redirect, render_template, request

ROOT = Path(__file__).resolve().parent
CONF = Path(os.environ.get("SIDEQUESTS_CONF", ROOT / "config.json"))
DB = Path(os.environ.get("SIDEQUESTS_DB", ROOT / "quests.db"))
DEV = os.environ.get("SIDEQUESTS_DEV") == "1"
THEMES = ("miami",)   # optional looks; anything else = the default plum and coral
MIN_KEY = 24   # shortest sign-in key accepted in "link" mode
ICONS = ["☕", "🛒", "👕", "🍔", "💊", "📦", "🧹", "🐶", "🌹", "⛽", "🎁", "⭐", "🧺", "🍕", "🔧", "💌"]

app = Flask(__name__)
_jwks = None   # PyJWKClient for the Access team, made on first use


def conf():
    # Read on every request (it is tiny) so an edit needs no restart.
    if "conf" not in g:
        g.conf = json.loads(CONF.read_text())
    return g.conf


def theme():
    t = conf().get("theme")
    return t if t in THEMES else ""


def auth_mode():
    # Anything that is not exactly "link" is treated as Cloudflare Access, which
    # signs nobody in until access_team and access_aud are set: a typo fails closed.
    return "link" if conf().get("auth") == "link" else "access"


def players():
    return {p["id"]: p for p in conf()["players"]}


# ── identity ────────────────────────────────────────────────────────────────
def _email_from_access():
    token = request.headers.get("Cf-Access-Jwt-Assertion") or request.cookies.get("CF_Authorization")
    if not token:
        return None
    try:
        aud = str(conf().get("access_aud") or "").strip()
        if not aud:   # fail CLOSED: without an AUD any other Access app's token would pass
            raise ValueError("access_aud not configured")
        team = str(conf().get("access_team") or "").strip().lower()
        if not team or not team.replace("-", "").isalnum():
            raise ValueError("access_team not configured")
        issuer = f"https://{team}.cloudflareaccess.com"
        global _jwks
        if _jwks is None or getattr(_jwks, "team", team) != team:
            _jwks = jwt.PyJWKClient(f"{issuer}/cdn-cgi/access/certs", cache_keys=True, lifespan=3600)
            _jwks.team = team
        key = _jwks.get_signing_key_from_jwt(token).key
        claims = jwt.decode(token, key, algorithms=["RS256"], issuer=issuer, audience=aud,
                            options={"require": ["exp", "aud", "iss"]})
    except Exception as e:
        print(f"[sidequests] jwt reject: {e}", file=sys.stderr)
        return None
    return (claims.get("email") or "").lower() or None


def _player_for_key(key):
    """Link mode: the player whose key this is. Every key is compared, in constant time."""
    found = None
    if isinstance(key, str) and len(key) >= MIN_KEY:
        for p in players().values():
            k = p.get("key")
            if isinstance(k, str) and len(k) >= MIN_KEY and hmac.compare_digest(k.encode(), key.encode()):
                found = p["id"]
    return found


def me():
    if "me" in g:
        return g.me
    ps = players()
    pid = None
    if DEV:
        pid = request.args.get("as") or request.cookies.get("sq_as")
    elif auth_mode() == "link":
        pid = _player_for_key(request.cookies.get("sq_key"))
    else:
        email = _email_from_access()
        pid = next((p["id"] for p in ps.values() if (p.get("email") or "").lower() == email), None) if email else None
    g.me = ps.get(pid)
    return g.me


def need_me():
    p = me()
    if not p:
        abort(403)
    return p


def other_of(pid):
    return next(p for p in players().values() if p["id"] != pid)


# ── db ──────────────────────────────────────────────────────────────────────
SCHEMA = """
CREATE TABLE IF NOT EXISTS quests(
  id INTEGER PRIMARY KEY, from_p TEXT NOT NULL, to_p TEXT NOT NULL,
  title TEXT NOT NULL, note TEXT DEFAULT '', icon TEXT DEFAULT '⭐', hearts INTEGER DEFAULT 1,
  lat REAL, lng REAL, place TEXT DEFAULT '',
  status TEXT NOT NULL DEFAULT 'open',          -- open | accepted | done | cancelled
  seen INTEGER DEFAULT 0, created REAL NOT NULL, accepted_at REAL, done_at REAL);
"""


def db():
    if "db" not in g:
        g.db = sqlite3.connect(DB)
        g.db.row_factory = sqlite3.Row
        g.db.executescript(SCHEMA)
    return g.db


@app.teardown_appcontext
def _close(_):
    d = g.pop("db", None)
    if d:
        d.close()


# ── push ────────────────────────────────────────────────────────────────────
def push(to_pid, title, message, tag, qid=None):
    p = players().get(to_pid)
    topic = p and p.get("ntfy")
    if not topic:
        return
    base = conf().get("base_url", "").rstrip("/")
    title = " ".join(title.split())   # no CR/LF/tab in a header value, whatever is in the DB
    # ntfy reads headers as latin-1; non-ASCII titles go as RFC 2047
    enc_title = title if title.isascii() else "=?UTF-8?B?" + base64.b64encode(title.encode()).decode() + "?="
    headers = {"Title": enc_title, "Tags": tag, "Priority": "4"}
    if base:
        headers["Click"] = f"{base}/#q{qid}" if qid else base
    try:
        server = (conf().get("ntfy_server") or "https://ntfy.sh").rstrip("/")
        req = urllib.request.Request(f"{server}/{topic}", data=message.encode(), headers=headers)
        urllib.request.urlopen(req, timeout=10).read()
    except Exception as e:
        print(f"[sidequests] push fail: {e}", file=sys.stderr)


# ── request guards ──────────────────────────────────────────────────────────
@app.before_request
def _public_guard():
    # Set "public": true in the config once the app is reachable from the internet.
    # From then on dev mode, or Access mode with no AUD, means EVERY request is
    # refused, /healthz and /static included, so a half-configured public app is
    # loudly down. Without the flag a blank AUD still signs nobody in:
    # _email_from_access() rejects every token.
    c = conf()
    no_aud = auth_mode() == "access" and not str(c.get("access_aud") or "").strip()
    if c.get("public") and (DEV or no_aud):
        print("[sidequests] REFUSING: public mode with no access_aud (or dev mode on)", file=sys.stderr)
        abort(503)


@app.before_request
def _csrf():
    # Every write must carry a header a cross-site <form> cannot set (and a
    # cross-site fetch cannot set without a CORS preflight, which we never answer).
    if request.method not in ("GET", "HEAD", "OPTIONS"):
        if request.headers.get("X-Requested-With") != "sidequests" or \
                request.headers.get("Sec-Fetch-Site", "same-origin") not in ("same-origin", "none"):
            abort(403)


@app.after_request
def _headers(resp):
    resp.headers.setdefault("X-Content-Type-Options", "nosniff")
    resp.headers.setdefault("X-Frame-Options", "DENY")
    resp.headers.setdefault("Referrer-Policy", "no-referrer")   # a /join/<key> URL never leaves in a Referer
    if not request.path.startswith("/static/"):
        resp.headers["Cache-Control"] = "no-store"
    return resp


# ── pages ───────────────────────────────────────────────────────────────────
@app.get("/")
def index():
    p = me()
    if not p:
        if not DEV and auth_mode() == "link":   # a page to paste the invite link into
            return render_template("join.html", theme=theme()), 403
        abort(403)
    c = conf()
    home = c.get("home") if isinstance(c.get("home"), dict) else None
    resp = app.make_response(render_template("index.html", icons=ICONS, me=p, dev=DEV, home=home,
                                             km=c.get("units") == "km", theme=theme()))
    if DEV and request.args.get("as"):
        resp.set_cookie("sq_as", request.args["as"], samesite="Lax")
    return resp


@app.get("/join/<key>")
def join(key):
    """Link mode sign-in: the invite link sets a one-year cookie, then goes to the app."""
    if DEV or auth_mode() != "link" or not _player_for_key(key):
        time.sleep(0.5)   # slows guessing a little; the real protection is the key length
        abort(403)
    resp = redirect("/")
    secure = conf().get("base_url", "").lower().startswith("https://") or request.is_secure
    resp.set_cookie("sq_key", key, max_age=365 * 86400, httponly=True, samesite="Lax", secure=secure)
    return resp


@app.get("/healthz")
def healthz():
    db().execute("SELECT 1")
    return "ok"


# ── api ─────────────────────────────────────────────────────────────────────
def row(r):
    d = {k: r[k] for k in r.keys()}
    for k in ("lat", "lng"):   # never emit Infinity/NaN: the browser's JSON.parse rejects the whole state
        if isinstance(d[k], float) and not math.isfinite(d[k]):
            d["lat"] = d["lng"] = None
    return d


def _text(d, key, limit, one_line=False):
    v = d.get(key)
    if v is None:
        return ""
    if not isinstance(v, str):
        abort(400, f"{key} must be text")
    v = "".join(ch if ch >= " " or (ch == "\n" and not one_line) else " " for ch in v)
    if one_line:
        v = " ".join(v.split())
    return v.strip()[:limit]


def _coord(v, limit):
    if v in (None, ""):
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float, str)):
        abort(400, "bad coordinate")
    try:
        f = float(v)
    except (ValueError, OverflowError):   # OverflowError: a 400-digit JSON integer
        abort(400, "bad coordinate")
    if not math.isfinite(f) or abs(f) > limit:
        abort(400, "bad coordinate")
    return f


@app.get("/api/state")
def state():
    p = need_me()
    o = other_of(p["id"])
    rows = [row(r) for r in db().execute(
        "SELECT * FROM quests WHERE (from_p=? OR to_p=?) AND (status IN ('open','accepted') "
        "OR (status='done' AND done_at > ?)) ORDER BY created DESC", (p["id"], p["id"], time.time() - 30 * 86400))]
    score = {pid: db().execute("SELECT COALESCE(SUM(hearts),0) FROM quests WHERE to_p=? AND status='done'",
                               (pid,)).fetchone()[0] for pid in (p["id"], o["id"])}
    return jsonify(me={"id": p["id"], "name": p["name"]}, other={"id": o["id"], "name": o["name"]},
                   quests=rows, score=score, home=conf().get("home"))


@app.post("/api/quests")
def create():
    p = need_me()
    o = other_of(p["id"])
    d = request.get_json(silent=True)
    if not isinstance(d, dict):
        abort(400, "json object required")
    title = _text(d, "title", 80, one_line=True)   # one line: it becomes the ntfy Title header
    if not title:
        abort(400, "title required")
    icon = d.get("icon") if isinstance(d.get("icon"), str) and d.get("icon") in ICONS else "⭐"
    try:
        hearts = max(1, min(5, int(d.get("hearts") or 1)))
    except (TypeError, ValueError, OverflowError):
        abort(400, "hearts must be 1-5")
    lat, lng = _coord(d.get("lat"), 90), _coord(d.get("lng"), 180)
    if (lat is None) != (lng is None):
        abort(400, "pin needs both lat and lng")
    note = _text(d, "note", 280)
    place = _text(d, "place", 80, one_line=True)
    cur = db().execute(
        "INSERT INTO quests(from_p,to_p,title,note,icon,hearts,lat,lng,place,created) VALUES(?,?,?,?,?,?,?,?,?,?)",
        (p["id"], o["id"], title, note, icon, hearts, lat, lng, place, time.time()))
    db().commit()
    body = " · ".join(x for x in (note, place, "+" + "❤" * hearts) if x)
    push(o["id"], f"New quest: {title}", f"{icon} {body}\nfrom {p['name']}", "sparkles", cur.lastrowid)
    return jsonify(id=cur.lastrowid)


def _quest(qid):
    r = db().execute("SELECT * FROM quests WHERE id=?", (qid,)).fetchone()
    if not r:
        abort(404)
    return r


@app.post("/api/quests/<int:qid>/<action>")
def act(qid, action):
    p = need_me()
    q = _quest(qid)
    now = time.time()
    note = None   # (to, title, message, tag): sent AFTER commit so a slow ntfy never holds the write lock
    # The status test is repeated inside each UPDATE so a double tap / two phones
    # racing cannot both win (rowcount 0 -> 409, one push only).
    if action == "seen" and q["to_p"] == p["id"]:
        cur = db().execute("UPDATE quests SET seen=1 WHERE id=? AND to_p=?", (qid, p["id"]))
    elif action == "accept" and q["to_p"] == p["id"]:
        cur = db().execute("UPDATE quests SET status='accepted', seen=1, accepted_at=? "
                           "WHERE id=? AND to_p=? AND status='open'", (now, qid, p["id"]))
        note = (q["from_p"], f"On it: {q['title']}", f"{q['icon']} {p['name']} accepted your quest", "runner")
    elif action == "done" and q["to_p"] == p["id"]:
        cur = db().execute("UPDATE quests SET status='done', seen=1, done_at=? "
                           "WHERE id=? AND to_p=? AND status IN ('open','accepted')", (now, qid, p["id"]))
        note = (q["from_p"], f"Quest complete: {q['title']}",
                f"{q['icon']} {p['name']} finished it · +{'❤' * q['hearts']}", "tada")
    elif action == "cancel" and q["from_p"] == p["id"]:
        cur = db().execute("UPDATE quests SET status='cancelled' "
                           "WHERE id=? AND from_p=? AND status IN ('open','accepted')", (qid, p["id"]))
    else:
        abort(409)
    changed = cur.rowcount
    db().commit()
    if not changed:
        abort(409)
    if note:
        push(note[0], note[1], note[2], note[3], qid)
    return jsonify(ok=True)


if __name__ == "__main__":
    app.run("127.0.0.1", int(os.environ.get("PORT", 8230)), debug=DEV)
