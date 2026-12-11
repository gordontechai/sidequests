"""More offline tests: public mode with a blank AUD, the browser cross-site
marker, a 400-digit coordinate, and a full dev-mode round trip. Same rules as
test_app.py: temp DB, temp config, fake keys, push() replaced.
"""
import json
import os
import unittest
from pathlib import Path

import test_app as R


def set_conf(**changes):
    p = Path(os.environ["SIDEQUESTS_CONF"])
    c = json.loads(p.read_text())
    c.update(changes)
    p.write_text(json.dumps(c))


class LocalOnlyBlankAud(R.Base):
    """No "public" flag, blank AUD, no dev mode."""
    aud = ""

    def test_service_is_up_but_nobody_can_sign_in(self):
        self.assertEqual(self.c.get("/healthz").status_code, 200)
        self.assertEqual(self.c.get("/static/manifest.json").status_code, 200)
        for aud in (R.AUD, R.OTHER_AUD, ""):
            self.assertEqual(self.c.get("/api/state", headers=self.auth(aud=aud)).status_code, 403)
            self.assertEqual(self.c.get("/", headers=self.auth(aud=aud)).status_code, 403)
        self.assertEqual(self.mk().status_code, 403)


class PublicBlankAud(R.Base):
    """Public mode with no AUD: every request is refused, health included."""
    aud = ""

    def setUp(self):
        super().setUp()
        set_conf(public=True)

    def test_everything_is_503(self):
        for u in ("/", "/healthz", "/api/state", "/static/manifest.json", "/nope"):
            self.assertEqual(self.c.get(u, headers=self.auth(aud=R.OTHER_AUD)).status_code, 503, u)
            self.assertEqual(self.c.get(u).status_code, 503, u)
        self.assertEqual(self.mk().status_code, 503)
        self.assertEqual(self.c.post("/api/quests/1/done", headers=self.auth()).status_code, 503)
        self.assertEqual(self.m.pushes, [])

    def test_whitespace_and_null_aud_count_as_blank(self):
        for v in ("   ", None, 0):
            set_conf(access_aud=v)
            self.assertEqual(self.c.get("/healthz").status_code, 503, repr(v))

    def test_setting_the_aud_brings_it_back(self):
        set_conf(access_aud=R.AUD)
        self.assertEqual(self.c.get("/healthz").status_code, 200)
        self.assertEqual(self.c.get("/api/state", headers=self.auth()).status_code, 200)
        self.assertEqual(self.c.get("/api/state", headers=self.auth(aud=R.OTHER_AUD)).status_code, 403)


class PublicWithDevSwitch(R.Base):
    """The ?as= dev switch must never work once the app is marked public."""
    dev = True

    def test_dev_mode_in_public_is_refused(self):
        self.assertEqual(self.c.get("/api/state?as=p1").status_code, 200)
        set_conf(public=True)
        self.assertEqual(self.c.get("/api/state?as=p1").status_code, 503)
        self.assertEqual(self.c.get("/healthz").status_code, 503)


class CsrfMore(R.Base):
    def test_header_alone_is_not_enough_when_browser_says_cross_site(self):
        for site in ("cross-site", "same-site"):
            h = {**self.auth(), "Sec-Fetch-Site": site, "Origin": "https://evil.example"}
            self.assertEqual(self.c.post("/api/quests", json={"title": "x"}, headers=h).status_code, 403, site)
        self.assertEqual(self.m.pushes, [])

    def test_signed_in_json_post_without_the_header_is_refused(self):
        h = {"Cf-Access-Jwt-Assertion": R.token()}
        self.assertEqual(self.c.post("/api/quests", json={"title": "x"}, headers=h).status_code, 403)
        h = {**self.auth(), "Sec-Fetch-Site": "same-origin"}
        self.assertEqual(self.c.post("/api/quests", json={"title": "x"}, headers=h).status_code, 200)


class InputMore(R.Base):
    def test_huge_integer_coordinate_is_400_not_500(self):
        body = '{"title":"x","lat":1%s,"lng":5}' % ("0" * 400)
        r = self.c.post("/api/quests", data=body, content_type="application/json", headers=self.auth())
        self.assertEqual(r.status_code, 400)

    def test_string_infinity_and_nan_are_400(self):
        for v in ("inf", "-Infinity", "nan", "1e999"):
            self.assertEqual(self.mk(lat=v, lng=1).status_code, 400, v)


class DevRoundTrip(R.Base):
    dev = True
    H = {"X-Requested-With": "sidequests"}

    def test_create_accept_done(self):
        body = {"title": "tea", "hearts": 2, "lat": 48.5, "lng": 11.6}
        r = self.c.post("/api/quests?as=p1", json=body, headers=self.H)
        self.assertEqual(r.status_code, 200)
        qid = r.get_json()["id"]
        self.assertEqual(self.c.post(f"/api/quests/{qid}/accept?as=p2", headers=self.H).status_code, 200)
        self.assertEqual(self.c.post(f"/api/quests/{qid}/done?as=p2", headers=self.H).status_code, 200)
        self.assertEqual(self.c.post(f"/api/quests/{qid}/done?as=p2", headers=self.H).status_code, 409)
        s = self.c.get("/api/state?as=p1").get_json()
        self.assertEqual(s["score"], {"p1": 0, "p2": 2})
        self.assertEqual([t[1].split(":")[0] for t in self.m.pushes], ["New quest", "On it", "Quest complete"])


if __name__ == "__main__":
    unittest.main()
