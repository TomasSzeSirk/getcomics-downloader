# GetComics Downloader
Search and download comics from [getcomics.org](https://getcomics.org), through a small web UI (Docker) or a terminal CLI. Downloads are organized for [Kavita](https://www.kavitareader.com/).

## Features
- **Web UI** (`web.py`): search, paginate, select several results and queue them. Built with plain `http.server` + [htmx](https://htmx.org) (vendored, no CDN): results load in place with a "Searching…" indicator, the download list refreshes itself every 3 s. Works without JavaScript too.
- **Search cache**: each (query, page) is cached in memory, so going back and forth between pages is instant. Cleared on restart.
- **Mirror fallback**: each result keeps all its mirrors and tries them in order: **Main Server → MediaFire → Pixeldrain**. Posts that only offer Pixeldrain are listed too.
- **Rate-limit handling**: getcomics (Cloudflare) answers `429` to bursts; requests are retried with backoff (1, 2, 4, 8 s) instead of dropping results.
- **No silent failures**: an HTTP error page is never saved as a comic; the job shows `error: …` instead.
- **Kavita-friendly output**:
  - One folder per series, e.g. `John Constantine, Hellblazer Vol. 14 – Good Intentions (2016)` → `John Constantine - Hellblazer/`.
  - Zips with broken Unix permissions are rewritten so Kavita can read the pages.
  - `ComicInfo.xml` `<Volume>` holding the series start year (ComicVine style, e.g. `2024`) is removed, so Kavita doesn't file issues under "Volume 2024".
- **CLI** (`main.py`): interactive TUI menu or one-shot search, optional `aria2c` downloads.

- **English / Español**: the web UI follows the browser language; the toggle at the top overrides it and is remembered in a cookie (survives image updates).

Not supported: MEGA links. Some file servers show a Cloudflare challenge; in that case the next mirror is used.

## Planned Features
- **Enhanced Search Filters**: Implement more advanced filtering options beyond just date and issue number (e.g., publisher, series status).
- **Download Manager**: A dedicated section to view, pause, resume, or cancel active downloads.
- **Other Sources**: Extend website options to search and download from other comic/manga websites.
- **Random Comic Recommendation**: Introduce a feature to recommend random comics for discovery.

# Docker (recommended)
An image is published to GHCR on every push to `main`:

```yaml
# docker-compose.yml
services:
  comics:
    image: ghcr.io/tomasszesirk/comics-downloader:latest
    ports:
      - "5001:5001"
    volumes:
      - ./comics:/app/Downloads/Comics   # point this at your Kavita library
    restart: unless-stopped
```

```bash
docker compose up -d                              # open http://localhost:5001
docker compose pull && docker compose up -d       # update
```

| Env var        | Default            | Description                                   |
| -------------- | ------------------ | --------------------------------------------- |
| `DOWNLOAD_DIR` | `Downloads/Comics` | Download root (relative to `/app`). One subfolder per series. |
| `PORT`         | `5001`             | Web UI port.                                  |

Notes:
- GHCR packages are private by default: make the package public or `docker login ghcr.io` with a token that has `read:packages`.
- The container runs as root, so files are owned by root. Add `user: "1000:1000"` (and create the host folder first) if needed.
- Images are also tagged `sha-<commit>` to pin a version.

# CLI
```bash
git clone https://github.com/TomasSzeSirk/getcomics-downloader.git
cd getcomics-downloader
pip install requests beautifulsoup4 rich git+https://github.com/Juvenal-Yescas/mediafire-dl

python main.py                 # interactive menu
python main.py "batman"        # one-shot search
python web.py                  # web UI without Docker
```

| Option     | Alias  | Description                                         |
| ---------- | ------ | --------------------------------------------------- |
| `query`    |        | Search term.                                        |
| `-output`  | `--o`  | Download directory (default: `Downloads/Comics`).   |
| `-min`     |        | Issue number, appended to the search query.         |
| `-verbose` | `--v`  | Detailed log output.                                |
| `-aria2c`  | `--a`  | Download with `aria2c` (falls back to `requests`).  |
| `-date`, `-max`, `-results` | `--d`, `--r` | Accepted but not applied yet. |

The interactive menu saves its options to `.config.json`.

# Development
Tests use only `unittest` with mocked network, and run inside the app image:

```bash
docker build -t comics-downloader .
docker run --rm -v "$PWD/tests:/app/tests:ro" comics-downloader python -m unittest discover -s tests -v
```

CI (`.github/workflows/image.yml`) on every push to `main`: build → tests → smoke test (`GET /` on the running container) → push to GHCR. Nothing is published if a step fails.

---
Fork of [UlucKaymak/getcomics-downloader](https://github.com/UlucKaymak/getcomics-downloader). Original made with 🎲 by [UlucKaymak](https://uluckaymak.com).
