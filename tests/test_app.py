"""Offline tests for Side Quests: sign-in, input checks, races, pushes.

Each test asserts the SAFE behaviour. Nothing here touches a real DB, a real
config, ntfy or Cloudflare: temp DB + temp config, push() is replaced, the
JWKS client is a fake that returns a key generated in this process.

  python -m pytest tests/ -q
"""
import importlib.util
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

APP_DIR = Path(os.environ.get("SQ_APP_DIR", Path(__file__).resolve().parent.parent))
AUD = "a" * 64
OTHER_AUD = "b" * 64
TEAM = "testteam"
ISS = f"https://{TEAM}.cloudflareaccess.com"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)
PUB = KEY.public_key()
EVIL = rsa.generate_private_key(public_exponent=65537, key_size=2048)
HDR = {"X-Requested-With": "sidequests"}      # what the page sends on every write


class FakeJWKS:
    class _K:
        key = PUB

    def get_signing_key_from_jwt(self, token):
        return self._K()


def token(email="one@example.com", aud=AUD, iss=ISS, exp=None, key=KEY, alg="RS256"):
    claims = {"email": email, "aud": [aud], "iss": iss, "iat": int(time.time()),
              "exp": int(time.time()) + 600 if exp is None else exp}
    return jwt.encode(claims, key, algorithm=alg)


def load_app(tmp, aud=AUD, dev=False):
    conf = Path(tmp) / "config.json"
    conf.write_text(json.dumps({
        "base_url": "https://quests.example.test", "auth": "access", "access_team": TEAM, "access_aud": aud,
        "home": {"lat": 48.0, "lng": 11.0},
        "players": [{"id": "p1", "name": "One", "email": "one@example.com", "ntfy": "sq-test-1"},
                    {"id": "p2", "name": "Two", "email": "two@example.com", "ntfy": "sq-test-2"}]}))
    os.environ["SIDEQUESTS_CONF"] = str(conf)
    os.environ["SIDEQUESTS_DB"] = str(Path(tmp) / "quests.db")
    if dev:
        os.environ["SIDEQUESTS_DEV"] = "1"
    else:
        os.environ.pop("SIDEQUESTS_DEV", None)
    name = f"sq_app_{time.time_ns()}"
    spec = importlib.util.spec_from_file_location(name, APP_DIR / "app.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules[name] = mod          # so Flask can find templates/ next to app.py
    spec.loader.exec_module(mod)
    mod._jwks = FakeJWKS()
    mod.pushes = []
    mod.push = lambda *a, **k: mod.pushes.append(a)
    return mod


class Base(unittest.TestCase):
    aud = AUD
    dev = False

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="sq-test-")
        self.m = load_app(self.tmp, self.aud, self.dev)
        self.c = self.m.app.test_client()

    def auth(self, email="one@example.com", **kw):
        return {"Cf-Access-Jwt-Assertion": token(email, **kw), **HDR}

    def mk(self, email="one@example.com", **body):
        body.setdefault("title", "coffee")
        return self.c.post("/api/quests", json=body, headers=self.auth(email))


class Auth(Base):
    def test_no_token_403(self):
        for u in ("/", "/api/state"):
            self.assertEqual(self.c.get(u).status_code, 403)
        self.assertEqual(self.c.post("/api/quests", json={"title": "x"}, headers=HDR).status_code, 403)

    def test_dev_param_ignored_outside_dev(self):
        self.assertEqual(self.c.get("/api/state?as=p1").status_code, 403)
        self.c.set_cookie("sq_as", "p1")
        self.assertEqual(self.c.get("/api/state").status_code, 403)

    def test_valid_token_ok(self):
        r = self.c.get("/api/state", headers=self.auth())
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.get_json()["me"]["id"], "p1")

    def test_cookie_token_ok(self):
        self.c.set_cookie("CF_Authorization", token())
        self.assertEqual(self.c.get("/api/state").status_code, 200)

    def test_wrong_aud_403(self):
        self.assertEqual(self.c.get("/api/state", headers=self.auth(aud=OTHER_AUD)).status_code, 403)

    def test_wrong_issuer_403(self):
        evil = self.auth(iss="https://evil.cloudflareaccess.com")
        self.assertEqual(self.c.get("/api/state", headers=evil).status_code, 403)

    def test_expired_403(self):
        self.assertEqual(self.c.get("/api/state", headers=self.auth(exp=int(time.time()) - 60)).status_code, 403)

    def test_forged_signature_403(self):
        self.assertEqual(self.c.get("/api/state", headers=self.auth(key=EVIL)).status_code, 403)

    def test_alg_none_and_hs256_403(self):
        claims = {"email": "one@example.com", "aud": [AUD], "iss": ISS, "exp": int(time.time()) + 600}
        none_tok = jwt.encode(claims, None, algorithm="none")
        self.assertEqual(self.c.get("/api/state", headers={"Cf-Access-Jwt-Assertion": none_tok}).status_code, 403)
        pem = PUB.public_bytes(serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo)
        import base64
        import hashlib
        import hmac
        def b64(b):
            return base64.urlsafe_b64encode(b).rstrip(b"=")

        head = b64(json.dumps({"alg": "HS256", "typ": "JWT"}).encode())
        body = b64(json.dumps(claims).encode())
        sig = b64(hmac.new(pem, head + b"." + body, hashlib.sha256).digest())
        hs = (head + b"." + body + b"." + sig).decode()
        self.assertEqual(self.c.get("/api/state", headers={"Cf-Access-Jwt-Assertion": hs}).status_code, 403)

    def test_unknown_email_403(self):
        self.assertEqual(self.c.get("/api/state", headers=self.auth("stranger@example.com")).status_code, 403)

    def test_no_exp_claim_403(self):
        t = jwt.encode({"email": "one@example.com", "aud": [AUD], "iss": ISS}, KEY, algorithm="RS256")
        self.assertEqual(self.c.get("/api/state", headers={"Cf-Access-Jwt-Assertion": t}).status_code, 403)


class AudUnset(Base):
    """The config has access_aud == ""."""
    aud = ""

    def test_token_for_another_access_app_is_rejected(self):
        # A JWT minted for ANY other Access app of the same team (portal, admin...)
        # must not sign a player in here.
        r = self.c.get("/api/state", headers=self.auth(aud=OTHER_AUD))
        self.assertEqual(r.status_code, 403, "AUD not configured -> audience check silently skipped")


class Authz(Base):
    def test_only_recipient_accepts_and_finishes(self):
        qid = self.mk().get_json()["id"]
        for a in ("accept", "done", "seen"):
            self.assertEqual(self.c.post(f"/api/quests/{qid}/{a}", headers=self.auth()).status_code, 409)
        two = self.auth("two@example.com")
        self.assertEqual(self.c.post(f"/api/quests/{qid}/cancel", headers=two).status_code, 409)
        self.assertEqual(self.c.post(f"/api/quests/{qid}/accept", headers=two).status_code, 200)
        self.assertEqual(self.c.post(f"/api/quests/{qid}/done", headers=self.auth("two@example.com")).status_code, 200)
        s = self.c.get("/api/state", headers=self.auth()).get_json()
        self.assertEqual(s["score"], {"p1": 0, "p2": 1})

    def test_unknown_action_and_missing_quest(self):
        qid = self.mk().get_json()["id"]
        self.assertEqual(self.c.post(f"/api/quests/{qid}/delete", headers=self.auth()).status_code, 409)
        self.assertEqual(self.c.post("/api/quests/999/done", headers=self.auth()).status_code, 404)

    def test_hearts_clamped(self):
        qid = self.mk(hearts=9999).get_json()["id"]
        s = self.c.get("/api/state", headers=self.auth()).get_json()
        self.assertEqual([q["hearts"] for q in s["quests"] if q["id"] == qid], [5])


class Input(Base):
    def state_text(self):
        return self.c.get("/api/state", headers=self.auth()).get_data(as_text=True)

    def strict(self, text):
        def bad(x):
            raise ValueError(f"non-standard JSON constant {x}")
        return json.loads(text, parse_constant=bad)

    def test_infinite_coordinate_cannot_brick_state(self):
        # 1e999 parses to float('inf'); if stored, /api/state emits `Infinity`,
        # which JSON.parse in the browser rejects -> both phones stop loading.
        r = self.c.post("/api/quests", data='{"title":"x","lat":1e999,"lng":1e999}',
                        content_type="application/json", headers=self.auth())
        self.assertEqual(r.status_code, 400)
        self.strict(self.state_text())

    def test_state_is_strict_json_even_if_create_was_accepted(self):
        self.c.post("/api/quests", data='{"title":"x","lat":1e999,"lng":-1e999}',
                    content_type="application/json", headers=self.auth())
        self.strict(self.state_text())

    def test_out_of_range_coordinate_400(self):
        self.assertEqual(self.mk(lat=999, lng=5).status_code, 400)
        self.assertEqual(self.mk(lat=48.5, lng=-193.6).status_code, 400)

    def test_half_a_pin_400(self):
        self.assertEqual(self.mk(lat=48.5).status_code, 400)

    def test_bad_types_are_400_not_500(self):
        for body in ({"title": "x", "hearts": "lots"}, {"title": "x", "lat": [1], "lng": 2},
                     {"title": 5}, {"title": "x", "note": {"a": 1}}, ["title"], "str", None):
            r = self.c.post("/api/quests", json=body, headers=self.auth())
            self.assertEqual(r.status_code, 400, f"body {body!r} -> {r.status_code}")

    def test_title_control_chars_never_reach_push_header(self):
        self.mk(title="milk\r\nX-Evil: 1\tplease")
        title = self.m.pushes[-1][1]
        self.assertFalse(any(ord(ch) < 32 for ch in title), repr(title))

    def test_valid_pin_roundtrip(self):
        qid = self.mk(lat=48.14, lng=11.58, place="Shop", note="n").get_json()["id"]
        q = [q for q in json.loads(self.state_text())["quests"] if q["id"] == qid][0]
        self.assertEqual((q["lat"], q["lng"], q["place"]), (48.14, 11.58, "Shop"))


class Csrf(Base):
    """A page on any other site can make the signed-in phone send these."""

    def test_cross_site_form_post_cannot_create(self):
        self.c.set_cookie("CF_Authorization", token())
        r = self.c.post("/api/quests", data='{"title":"pwned","a":"=x"}', content_type="text/plain",
                        headers={"Origin": "https://evil.example"})
        self.assertIn(r.status_code, (400, 403, 415))
        self.assertEqual(self.m.pushes, [])

    def test_cross_site_post_cannot_finish_a_quest(self):
        qid = self.mk().get_json()["id"]
        self.c.set_cookie("CF_Authorization", token("two@example.com"))
        r = self.c.post(f"/api/quests/{qid}/done", headers={"Origin": "https://evil.example"})
        self.assertIn(r.status_code, (400, 403, 415))


class Concurrency(Base):
    def test_slow_push_does_not_hold_the_write_lock(self):
        # act() pushes BEFORE commit: a slow ntfy.sh keeps the sqlite write lock
        # and the other player's request dies with "database is locked".
        qid = self.mk().get_json()["id"]
        gate = threading.Event()

        def slow_push(*a, **k):
            gate.set()
            time.sleep(7)
        out = {}

        def finisher():
            self.m.push = slow_push
            out["done"] = self.m.app.test_client().post(
                f"/api/quests/{qid}/done", headers=self.auth("two@example.com")).status_code
        t = threading.Thread(target=finisher)
        t.start()
        self.assertTrue(gate.wait(5))
        import sqlite3
        d = sqlite3.connect(os.environ["SIDEQUESTS_DB"], timeout=5)   # same 5 s default the app uses
        try:
            d.execute("INSERT INTO quests(from_p,to_p,title,created) VALUES('p1','p2','second',1)")
            d.commit()
            locked = False
        except sqlite3.OperationalError as e:
            locked = "locked" in str(e)
        finally:
            d.close()
        t.join()
        self.assertEqual(out["done"], 200)
        self.assertFalse(locked, "write lock was held for the whole ntfy call")

    def test_double_tap_done_pushes_once(self):
        qid = self.mk().get_json()["id"]
        self.m.pushes.clear()
        barrier = threading.Barrier(2, timeout=5)
        real = self.m._quest

        def racing(q):
            r = real(q)
            try:
                barrier.wait()
            except threading.BrokenBarrierError:
                pass
            return r
        self.m._quest = racing
        codes = []

        def tap():
            codes.append(self.m.app.test_client().post(
                f"/api/quests/{qid}/done", headers=self.auth("two@example.com")).status_code)
        ts = [threading.Thread(target=tap) for _ in range(2)]
        [t.start() for t in ts]
        [t.join() for t in ts]
        self.assertEqual(sorted(codes), [200, 409])
        self.assertEqual(len(self.m.pushes), 1, "poster got two 'Quest complete' pushes")


class Headers(Base):
    def test_api_not_cacheable_and_not_frameable(self):
        r = self.c.get("/api/state", headers=self.auth())
        self.assertIn("no-store", r.headers.get("Cache-Control", ""))
        r = self.c.get("/", headers=self.auth())
        self.assertEqual(r.headers.get("X-Frame-Options"), "DENY")
        self.assertEqual(r.headers.get("X-Content-Type-Options"), "nosniff")

    def test_page_pins_third_party_script(self):
        html = self.c.get("/", headers=self.auth()).get_data(as_text=True)
        self.assertIn('integrity="sha256-20nQCchB9co0qIjJZRGuk2/Z9VM+kNiyxNV1lvTlZBo="', html)


if __name__ == "__main__":
    print(f"app under test: {APP_DIR}", file=sys.stderr)
    unittest.main()
