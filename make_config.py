#!/usr/bin/env python3
"""Write a Side Quests config file with fresh random keys and ntfy topics.

  python3 make_config.py --names Alex Sam --base-url https://quests.example.com

Default sign-in is "link": it prints one invite link per player. For
Cloudflare Access instead, add:

  --access-team myteam --access-aud <AUD tag> --emails alex@example.com sam@example.com

The file is created with mode 0600 and is never overwritten.
"""
import argparse
import json
import os
import re
import secrets
import sys
from pathlib import Path


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--names", nargs=2, required=True, metavar=("ONE", "TWO"), help="the two players' display names")
    ap.add_argument("--base-url", required=True, help="where the phones reach the app, e.g. https://quests.example.com")
    ap.add_argument("--out", default=os.environ.get("SIDEQUESTS_CONF", Path(__file__).resolve().parent / "config.json"))
    ap.add_argument("--home", nargs=2, type=float, metavar=("LAT", "LNG"), help="where the map starts (optional)")
    ap.add_argument("--units", choices=["mi", "km"], default="mi")
    ap.add_argument("--theme", choices=["default", "miami"], default="default", help="miami = neon sunset colours")
    ap.add_argument("--ntfy-server", default="https://ntfy.sh")
    ap.add_argument("--no-push", action="store_true", help="leave the ntfy topics empty (no notifications)")
    ap.add_argument("--access-team", help="Cloudflare Zero Trust team name (the part before .cloudflareaccess.com)")
    ap.add_argument("--access-aud", help="the Access application's AUD tag (64 hex characters)")
    ap.add_argument("--emails", nargs=2, metavar=("ONE", "TWO"), help="sign-in emails, same order as --names")
    a = ap.parse_args()

    out = Path(a.out)
    if out.exists():
        sys.exit(f"{out} already exists; not overwriting it. Move it away first, or pass --out.")
    base = a.base_url.rstrip("/")
    if not re.match(r"^https?://[^/\s]+$", base):
        sys.exit("--base-url must look like https://quests.example.com (no path)")
    if a.names[0].strip().lower() == a.names[1].strip().lower():
        sys.exit("the two names must differ")
    if a.home and not (abs(a.home[0]) <= 90 and abs(a.home[1]) <= 180):
        sys.exit("--home must be LAT (-90..90) then LNG (-180..180)")
    access = bool(a.access_team or a.access_aud or a.emails)
    if access:
        if not (a.access_team and a.access_aud and a.emails):
            sys.exit("Cloudflare Access needs all three: --access-team, --access-aud, --emails")
        if not re.fullmatch(r"[0-9a-f]{64}", a.access_aud):
            sys.exit("--access-aud must be the 64-character lower-case hex AUD tag")
        if not re.fullmatch(r"[A-Za-z0-9-]+", a.access_team):
            sys.exit("--access-team is only the team name, not a URL")
        if any("@" not in e for e in a.emails) or a.emails[0].lower() == a.emails[1].lower():
            sys.exit("--emails must be two different email addresses")

    players = []
    for i, name in enumerate(a.names):
        p = {"id": f"p{i + 1}", "name": name.strip(),
             "ntfy": "" if a.no_push else "sq-" + secrets.token_urlsafe(18)}
        if access:
            p["email"] = a.emails[i].strip().lower()
        else:
            p["key"] = secrets.token_urlsafe(32)
        players.append(p)
    conf = {"base_url": base, "auth": "access" if access else "link", "public": True,
            "units": a.units, "ntfy_server": a.ntfy_server.rstrip("/"), "players": players}
    if access:
        conf["access_team"], conf["access_aud"] = a.access_team.lower(), a.access_aud
    if a.theme != "default":
        conf["theme"] = a.theme
    if a.home:
        conf["home"] = {"lat": a.home[0], "lng": a.home[1]}

    out.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(out, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        json.dump(conf, f, indent=2, ensure_ascii=False)
        f.write("\n")
    print(f"Wrote {out} (readable by you only). Keep it out of git and out of screenshots.\n")
    for p in players:
        print(p["name"])
        if not access:
            print(f"  invite link (open once on their phone): {base}/join/{p['key']}")
        if p["ntfy"]:
            print(f"  ntfy topic to subscribe to in the ntfy app: {p['ntfy']}")
    if not access and not base.startswith("https://"):
        print("\nNote: the base URL is not https. Phone location and Add to Home Screen need https.")


if __name__ == "__main__":
    main()
