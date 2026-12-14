# Notices to Mariners Viewer

Fetches U.S. Coast Guard Local Notices to Mariners (LNM) and Broadcast Notices to Mariners (BNM) and puts them on a web map you can pan and zoom. Each notice's full text is shown in a popup on its geometry.

![Map of Local Notices to Mariners in New York Harbor: notice markers, construction routes and safety zones over OpenStreetMap with OpenSeaMap seamarks, with category, district and date filters in the side panel](docs/screenshot.png)

> **Disclaimer:** This utility is provided as is, with no warranty of any kind and no guarantee that it is complete, current or free of errors. Notices may be missing, delayed or misplaced. Using it for navigation is entirely at your own risk. Always check the official Coast Guard Notices to Mariners.

## How it works

```
cron (every 2 h) → bnm-fetch → <web dir>/index.html, app.js
                                <web dir>/data/notices.geojson, notices.kml, manifest.json
```

- **LNM:** `bnm-fetch` downloads the NAVCEN MSI GeoJSON files (`https://navcen.uscg.gov/sites/default/files/msi/*.geojson`). About 40 files cover every district and LNM category.
- **BNM:** `bnm-fetch` discovers all USCG District and Sector Broadcast Notice to Mariners GovDelivery RSS feeds (`https://public.govdelivery.com/topics/USDHSCG_<id>/feed.rss`) from NAVCEN's RSS subscription page (`https://navcen.uscg.gov/subscribe-email-rss-feeds`), falling back to a built-in catalog of all 43 official BNM feeds if the index page is unreachable. No mailbox or manual subscriptions are required (an optional IMAP/Maildir fallback is still supported). Positions are parsed from the text: a single position becomes a point, "within N yards" / "N-yard radius" becomes a circle, "area bounded by" or spelled-out lat/lon bounds (e.g. Right Whale Slow Zones) becomes a polygon, and a route becomes a line. `CANCEL AT//DDHHMMZ MON YY` sets the end time, and `CANCELLATION/...` / `CANCEL BNM nnnn-yy` / `SUMMARY` cancel blocks remove cancelled BNMs. BNMs with no parseable position are listed in the map's side panel.
- It normalizes everything into one schema and drops expired notices. It writes GeoJSON and KML, then copies in the static map page.
- Downloads use conditional GET and are cached in `~/.cache/bnm`. If NAVCEN is down or returns bad data, the last good copy is used and the problem is reported in `manifest.json`. The map shows a warning banner when that happens.
- Notice data is never committed to git. GitHub holds only the code.

The map is Leaflet, with OpenStreetMap plus the OpenSeaMap seamark layer (buoys, lights, beacons) as the background, and an optional NOAA ENC chart overlay. You can filter by category, district, source and the date a notice is active, and search the text. The ruler button measures true bearing (degrees) and distance (nautical miles and km) between two clicked points. The current view is kept in the URL (`#zoom/lat/lon`), so you can share a link to a specific area. `notices.kml` opens in Google Earth or OpenCPN.

## Server Installation

```bash
# Create the install and log directories, owned by the account that will run the fetcher
sudo mkdir -p /opt/bnm /var/log/bnm && sudo chown $USER /opt/bnm /var/log/bnm

# Get the code
git clone https://github.com/valschmidt/bnm.git /opt/bnm/src

# Create a private Python environment (Python 3.10 or newer) and install bnm-fetch into it
python3 -m venv /opt/bnm/venv
/opt/bnm/venv/bin/pip install /opt/bnm/src

# Copy the example config, then edit it: set `out` to the web directory the map is served from
cp /opt/bnm/src/bnm.toml.example /opt/bnm/bnm.toml

# Run once by hand to check everything works (takes about 30 s)
/opt/bnm/venv/bin/bnm-fetch -c /opt/bnm/bnm.toml -v

# Schedule it: paste in the line from deploy/crontab.example (runs every 2 hours)
crontab -e
```

There are also systemd units in `deploy/` (`bnm-fetch.service` and `bnm-fetch.timer`) if you prefer them to cron. If the web server is a different machine, set `rsync = "user@host:/path/"` in `bnm.toml`.

To update the code:

```bash
# Pull the latest code and reinstall it into the environment
git -C /opt/bnm/src pull && /opt/bnm/venv/bin/pip install /opt/bnm/src
```

### BNM feeds (RSS default, optional mailbox)

By default (`bnm_source = "rss"`), `bnm-fetch` pulls Broadcast Notices to Mariners directly from NAVCEN's official GovDelivery RSS feeds for all configured districts — no email account or manual subscriptions are needed. Verify with:

```bash
bnm-fetch --only bnm --districts 1 --dry-run -v
```

If you prefer to ingest BNMs from a subscribed mailbox instead, set `bnm_source = "email"` along with `imap_host`/`imap_user` (and `imap_password_file` or `BNM_IMAP_PASSWORD`) or `mail_path` in `bnm.toml`. The tool only reads the mailbox; messages are never deleted or marked as read.

### Web server

The web server should compress `.geojson` and `.kml` files. The GeoJSON is about 5.5 MB and gzips to about 0.8 MB. For Apache:

```
AddOutputFilterByType DEFLATE application/geo+json application/json application/vnd.google-earth.kml+xml
AddType application/geo+json .geojson
```

## Usage

```
bnm-fetch [-c CONFIG] [--out DIR] [--only lnm] [--districts 1,5] [--rsync DEST]
          [--archive FILE.sqlite] [--dry-run] [-v]
```

Exit codes:
- 0: success
- 1: a source failed; the previous data was kept
- 3: another run was still in progress

`--archive` keeps a SQLite history of every notice seen, with first-seen and last-seen times.

## Develop

```bash
pip install -e '.[dev]'
pytest
bnm-fetch --out site -v && python -m http.server -d site 8000   # then open http://localhost:8000
```

Layout:
- `bnm/sources/` holds the fetchers: `navcen_lnm.py`, `rss_bnm.py`, and `email_bnm.py`.
- `bnm/normalize.py` maps them to the common schema.
- `bnm/parse.py` extracts lat/lon from free text. It's used for BNMs and handles `DD-MM.mmmN`, `DD-MM-SS.sssN`, `DD° MM.m' N`, spelled-out lat/lon bounds, and radius phrases.
- `bnm/build.py` writes the output.
- `bnm/web/` is the map page.

## Status

- **LNM: done.** All districts and categories from NAVCEN's MSI GeoJSON.
- **BNM: done via GovDelivery RSS.** Automatically discovers all 43 USCG District and Sector BNM RSS feeds from NAVCEN's RSS page (with a built-in fallback catalog). Optional IMAP/Maildir ingestion remains available in `email_bnm.py`.

Data source: U.S. Coast Guard Navigation Center, https://www.navcen.uscg.gov/msi

## License

Copyright (c) 2026, Val Schmidt, University of New Hampshire. Released under the BSD 3-Clause License; see [LICENSE](LICENSE).
