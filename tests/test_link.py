"""Offline tests for "link" sign-in (invite link + cookie), the config knobs
and make_config.py. Same rules as test_app.py: temp files only, push() replaced.
"""
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import test_app as R

K1 = "k1" + "a" * 40
K2 = "k2" + "b" * 40


def link_conf(**extra):
    p = Path(os.environ["SIDEQUESTS_CONF"])
    c = {"base_url": "https://quests.example.test", "auth": "link", "public": True,
         "players": [{"id": "p1", "name": "One", "key": K1, "ntfy": "sq-test-1"},
                     {"id": "p2", "name": "Two", "key": K2, "ntfy": "sq-test-2"}]}
    c.update(extra)
    p.write_text(json.dumps(c))


class Link(R.Base):
    def setUp(self):
        super().setUp()
        link_conf()

    def test_no_cookie_gets_the_paste_page_and_no_data(self):
        r = self.c.get("/")
        self.assertEqual(r.status_code, 403)
        self.assertIn(b"invite link", r.data)
        self.assertNotIn(b"One", r.data)
        self.assertEqual(self.c.get("/api/state").status_code, 403)
        self.assertEqual(self.c.post("/api/quests", json={"title": "x"}, headers=R.HDR).status_code, 403)

    def test_join_sets_a_locked_down_cookie_and_signs_in(self):
        r = self.c.get(f"/join/{K1}")
        self.assertEqual(r.status_code, 302)
        cookie = r.headers["Set-Cookie"]
        for flag in ("HttpOnly", "Secure", "SameSite=Lax"):
            self.assertIn(flag, cookie)
        self.assertEqual(r.headers["Referrer-Policy"], "no-referrer")
        self.assertEqual(self.c.get("/api/state").get_json()["me"]["id"], "p1")
        self.assertEqual(self.c.get("/").status_code, 200)

    def test_each_key_is_its_own_player_and_quests_flow(self):
        two = self.m.app.test_client()
        self.c.get(f"/join/{K1}")
        two.get(f"/join/{K2}")
        qid = self.c.post("/api/quests", json={"title": "tea"}, headers=R.HDR).get_json()["id"]
        self.assertEqual(self.c.post(f"/api/quests/{qid}/done", json={}, headers=R.HDR).status_code, 409)
        self.assertEqual(two.post(f"/api/quests/{qid}/done", json={}, headers=R.HDR).status_code, 200)
        self.assertEqual(two.get("/api/state").get_json()["score"]["p2"], 1)

    def test_wrong_short_and_empty_keys_are_refused(self):
        self.m.time.sleep = lambda s: None
        for bad in ("x" * 42, K1[:-1], K1 + "x", "a"):
            self.assertEqual(self.c.get(f"/join/{bad}").status_code, 403, bad)
            self.c.set_cookie("sq_key", bad)
            self.assertEqual(self.c.get("/api/state").status_code, 403, bad)

    def test_a_short_key_in_the_config_never_matches(self):
        self.m.time.sleep = lambda s: None
        link_conf(players=[{"id": "p1", "name": "One", "key": "short"}, {"id": "p2", "name": "Two", "key": ""}])
        for k in ("short", ""):
            self.c.set_cookie("sq_key", k)
            self.assertEqual(self.c.get("/api/state").status_code, 403)
        self.assertEqual(self.c.get("/join/short").status_code, 403)

    def test_access_token_is_ignored_in_link_mode(self):
        self.assertEqual(self.c.get("/api/state", headers=self.auth()).status_code, 403)

    def test_link_cookie_is_ignored_in_access_mode(self):
        self.m.time.sleep = lambda s: None
        link_conf(auth="access", access_team=R.TEAM, access_aud=R.AUD)
        self.c.set_cookie("sq_key", K1)
        self.assertEqual(self.c.get("/api/state").status_code, 403)
        self.assertEqual(self.c.get(f"/join/{K1}").status_code, 403)

    def test_unknown_auth_value_fails_closed(self):
        self.c.set_cookie("sq_key", K1)
        link_conf(auth="Link ", public=False)
        self.assertEqual(self.c.get("/api/state").status_code, 403)
        link_conf(auth="Link ")   # public: treated as Access with no AUD, so the whole app is down
        self.assertEqual(self.c.get("/api/state").status_code, 503)

    def test_writes_still_need_the_cross_site_marker(self):
        self.c.get(f"/join/{K1}")
        self.assertEqual(self.c.post("/api/quests", json={"title": "x"}).status_code, 403)

    def test_units_and_home_reach_the_page(self):
        link_conf(units="km", home={"lat": 48.0, "lng": 11.0})
        self.c.get(f"/join/{K1}")
        page = self.c.get("/").get_data(as_text=True)
        self.assertIn("KM=true", page)
        self.assertIn('HOME={"lat": 48.0, "lng": 11.0}', page)
        link_conf()
        page = self.c.get("/").get_data(as_text=True)
        self.assertIn("KM=false", page)
        self.assertIn("HOME=null", page)


class Theme(R.Base):
    def test_theme_is_opt_in_and_only_known_names_reach_the_page(self):
        link_conf()
        self.assertNotIn(b"<html lang=\"en\" data-theme", self.c.get("/").data)
        self.c.get(f"/join/{K1}")
        self.assertNotIn('<html lang="en" data-theme', self.c.get("/").get_data(as_text=True))
        link_conf(theme="miami")
        self.assertIn('<html lang="en" data-theme="miami">', self.c.get("/").get_data(as_text=True))
        self.c.delete_cookie("sq_key")
        self.assertIn(b'data-theme="miami"', self.c.get("/").data)   # the paste page too
        self.c.get(f"/join/{K1}")
        for bad in ('"><script>', "MIAMI", 7, ["miami"]):
            link_conf(theme=bad)
            self.assertNotIn('<html lang="en" data-theme', self.c.get("/").get_data(as_text=True))


class AccessTeam(R.Base):
    def test_missing_team_signs_nobody_in(self):
        p = Path(os.environ["SIDEQUESTS_CONF"])
        c = json.loads(p.read_text())
        for team in ("", "bad team", "evil.example/x"):
            c["access_team"] = team
            p.write_text(json.dumps(c))
            self.assertEqual(self.c.get("/api/state", headers=self.auth()).status_code, 403, team)

    def test_token_from_another_team_is_refused(self):
        other = "https://otherteam.cloudflareaccess.com"
        self.assertEqual(self.c.get("/api/state", headers=self.auth(iss=other)).status_code, 403)


class PushTarget(R.Base):
    def test_push_goes_to_the_configured_server_and_topic(self):
        link_conf(ntfy_server="https://ntfy.example.test/")
        seen = []

        class Resp:
            def read(self):
                return b""

        def fake_urlopen(req, timeout=None):
            seen.append((req.full_url, dict(req.header_items())))
            return Resp()

        real = R.sys.modules[self.m.__name__]
        orig = real.urllib.request.urlopen
        real.urllib.request.urlopen = fake_urlopen
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("sq_push_probe", R.APP_DIR / "app.py")
            mod = importlib.util.module_from_spec(spec)
            sys.modules["sq_push_probe"] = mod
            spec.loader.exec_module(mod)
            with mod.app.test_request_context("/"):
                mod.push("p2", "New quest: tea", "body", "sparkles", 7)
                mod.push("nobody", "x", "y", "z")
        finally:
            real.urllib.request.urlopen = orig
        self.assertEqual(len(seen), 1)
        url, headers = seen[0]
        self.assertEqual(url, "https://ntfy.example.test/sq-test-2")
        self.assertEqual(headers["Click"], "https://quests.example.test/#q7")


class MakeConfig(unittest.TestCase):
    def run_it(self, *args):
        return subprocess.run([sys.executable, str(R.APP_DIR / "make_config.py"), *args],
                              capture_output=True, text=True)

    def test_link_config_is_private_complete_and_never_overwritten(self):
        out = Path(tempfile.mkdtemp(prefix="sq-mk-")) / "c.json"
        args = ("--names", "Alex", "Sam", "--base-url", "https://q.example.test/", "--out", str(out))
        r = self.run_it(*args)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(out.stat().st_mode & 0o777, 0o600)
        c = json.loads(out.read_text())
        self.assertEqual((c["auth"], c["base_url"], c["public"]), ("link", "https://q.example.test", True))
        keys = [p["key"] for p in c["players"]]
        self.assertTrue(all(len(k) >= 40 for k in keys) and keys[0] != keys[1])
        self.assertTrue(all(p["ntfy"].startswith("sq-") for p in c["players"]))
        self.assertIn(f"https://q.example.test/join/{keys[0]}", r.stdout)
        before = out.read_text()
        self.assertNotEqual(self.run_it(*args).returncode, 0)
        self.assertEqual(out.read_text(), before)

    def test_access_config_and_bad_input(self):
        out = Path(tempfile.mkdtemp(prefix="sq-mk-")) / "c.json"
        base = ("--names", "Alex", "Sam", "--base-url", "https://q.example.test", "--out", str(out))
        self.assertNotEqual(self.run_it(*base, "--access-team", "t").returncode, 0)
        self.assertNotEqual(self.run_it(*base, "--access-team", "t", "--access-aud", "zz",
                                        "--emails", "a@example.test", "b@example.test").returncode, 0)
        self.assertFalse(out.exists())
        r = self.run_it(*base, "--access-team", "T", "--access-aud", "a" * 64,
                        "--emails", "A@example.test", "b@example.test")
        self.assertEqual(r.returncode, 0, r.stderr)
        c = json.loads(out.read_text())
        self.assertEqual((c["auth"], c["access_team"]), ("access", "t"))
        self.assertEqual(c["players"][0]["email"], "a@example.test")
        self.assertNotIn("key", c["players"][0])


if __name__ == "__main__":
    unittest.main()
