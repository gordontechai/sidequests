# Side Quests

A tiny two-player quest board for phones. One of you posts a real-life errand as a
"quest" (title, details, icon, 1 to 5 hearts, optional map pin). The other gets a
push notification, sees it on a map, taps **On it!**, then **Done ✓**, and collects
the hearts.

<img src="docs/screenshot.png" width="300" alt="A new quest arriving on the second player's phone">
<img src="docs/screenshot-miami.png" width="300" alt="The optional Miami neon-sunset theme">

Left: the default look. Right: the optional `"theme": "miami"`.

- One Python file (Flask), one HTML page, one SQLite file. No build step, no accounts database.
- Push notifications through [ntfy](https://ntfy.sh) (free, no account needed).
- Map and place search from OpenStreetMap; directions open in Google Maps.
- Works as a home-screen web app ("Add to Home Screen").
- Exactly two players. That is the whole idea.

## What you need

- A computer that stays on (a Raspberry Pi, a NAS, a small VPS) with Python 3.10+ or Docker.
- A way for both phones to reach it over **HTTPS**. Phone location and Add to Home Screen
  need HTTPS. Any of these work: Tailscale Serve, a Cloudflare Tunnel, or a reverse proxy
  (Caddy, nginx) with a certificate.

## Quick start

```bash
git clone https://github.com/gordontechai/sidequests.git
cd sidequests
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

# writes config.json with fresh random keys, prints one invite link per player
.venv/bin/python make_config.py --names Alex Sam --base-url https://quests.example.com

.venv/bin/gunicorn -w 1 --threads 4 -b 127.0.0.1:8230 app:app
```

Then point your HTTPS front end at `127.0.0.1:8230`, and on each phone:

1. Open that player's **invite link** once. It signs the phone in for a year.
2. Share → **Add to Home Screen**. If the home-screen app asks you to sign in, paste the
   same invite link into it once.
3. Install the ntfy app and subscribe to that player's **ntfy topic** (printed by
   `make_config.py`) to get the pushes.

`make_config.py --help` lists the options: `--units km`, `--theme miami`, `--home LAT LNG` (where the map
starts), `--ntfy-server` (your own ntfy), `--no-push`.

To keep it running, there is an example systemd unit in [`deploy/sidequests.service`](deploy/sidequests.service).

### Docker

```bash
docker build -t sidequests .
docker run --rm -v sidequests-data:/data sidequests \
  python make_config.py --names Alex Sam --base-url https://quests.example.com
docker run -d --name sidequests --restart unless-stopped \
  -p 127.0.0.1:8230:8230 -v sidequests-data:/data sidequests
```

The config and the database live in the `sidequests-data` volume.

## Signing in

Two modes, set by `"auth"` in the config.

**`"link"` (default).** Each player has a long random key. Opening `/join/<key>` sets a
sign-in cookie. Treat an invite link like a password: anyone who has it is that player.
To replace one, change that player's `key` in `config.json` (at least 24 characters;
`python3 -c "import secrets; print(secrets.token_urlsafe(32))"`) and send the new link.

**`"access"` (Cloudflare Access).** If the app sits behind a Cloudflare Tunnel, put a
Cloudflare Access application in front of the hostname and let it do the sign-in (a
one-time code by email). The app checks Cloudflare's signed token on every request and
picks the player by email:

```bash
python make_config.py --names Alex Sam --base-url https://quests.example.com \
  --access-team myteam --access-aud <the application's AUD tag> \
  --emails alex@example.com sam@example.com
```

In this mode never expose the port any other way: the app trusts Access for who is who.

## The config file

`config.json` next to `app.py`, or wherever `SIDEQUESTS_CONF` points. It is read on every
request, so edits need no restart. See [`config.example.json`](config.example.json).

| Key | Meaning |
|---|---|
| `base_url` | Where the phones reach the app. Used for the link a push opens. |
| `auth` | `"link"` or `"access"`. Anything else is treated as `"access"`. |
| `public` | `true` once the app is reachable from outside. Then a broken sign-in setup takes the whole app down (HTTP 503) instead of leaving it half open. |
| `players` | Exactly two: `id`, `name`, `ntfy` topic (empty = no pushes), and `key` (link mode) or `email` (Access mode). |
| `access_team`, `access_aud` | Access mode only: your Zero Trust team name and the application's AUD tag. |
| `ntfy_server` | Default `https://ntfy.sh`. |
| `units` | `"mi"` or `"km"`. |
| `theme` | Leave out for the default plum and coral look, or `"miami"` for neon sunset colours (hot pink, orange, teal). |
| `home` | Optional `{"lat": …, "lng": …}`: where the map starts when there are no pins. |

Other environment variables: `SIDEQUESTS_DB` (path of the SQLite file, default `quests.db`
next to `app.py`) and `SIDEQUESTS_DEV=1` (local testing only: `?as=p1` picks a player with
no sign-in; with `"public": true` the app refuses to run in this mode).

## Good to know

- **ntfy topics are passwords too.** On the public ntfy.sh server anyone who knows a topic
  name can read its messages, and quest titles and notes are in them. `make_config.py`
  generates long random topics; keep them private, or run your own ntfy server.
- **Outside services the phones talk to:** OpenStreetMap tiles, Photon and Nominatim for
  place search, unpkg.com for the Leaflet map library, and Google Maps when you tap
  Directions. These are free public services with fair-use limits; this app is meant for
  two people, not a crowd.
- **Back up** `config.json` and `quests.db`. That is all the state there is.
- `GET /healthz` answers `ok` for monitoring.

## Tests

```bash
pip install -r requirements-dev.txt
python -m pytest tests/ -q
ruff check app.py make_config.py tests/
```

The tests run offline: temp database, temp config, fake signing keys, no pushes sent.

## License

MIT. See [LICENSE](LICENSE).
