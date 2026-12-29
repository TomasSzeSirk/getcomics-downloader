#!/usr/bin/env python3
"""Web front-end for getinfo2 (public domain comics on Internet Archive).

Same flow as main.py: search -> numbered results -> pick -> download.
"""
import os
import queue
import re
import threading
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlencode, urlparse

from download import download_comics, safe_filename
from getinfo import GetComics

DOWNLOAD_DIR = Path(os.environ.get("DOWNLOAD_DIR", "Downloads/Comics"))
PORT = int(os.environ.get("PORT", "5001"))
HTMX = Path(__file__).with_name("htmx.min.js")  # vendored htmx 2.0.4, no CDN needed

jobs = []  # [{"title": str, "status": TEXT key, "detail": str}], newest last
work = queue.Queue()
# ponytail: (query, page) -> (page_links, comic_links), unbounded and never expires; add LRU/TTL if memory or stale results matter
cache = {}


TEXT = {
    "es": {"back": "← Volver", "title": "Título", "year": "Desde año", "results": "Resultados", "search": "Buscar",
           "searching": "Buscando…", "dest": "Destino", "series": "Serie", "none": "No hay resultados para '{q}' (página {page}).",
           "prev": "← Página anterior", "next": "Página siguiente →", "results_for": "Resultados para: {q} (página {page})",
           "recent": "recientes", "view": "ver en GetComics.org", "download": "Descargar selección", "downloads": "Descargas",
           "search_error": "Error buscando: {e}", "not_found": "No encontrado", "other_lang": "English",
           "queued": "en cola", "downloading": "descargando", "done": "listo → {detail}/", "error": "error: {detail}"},
    "en": {"back": "← Back", "title": "Title", "year": "From year", "results": "Results", "search": "Search",
           "searching": "Searching…", "dest": "Destination", "series": "Series", "none": "No results for '{q}' (page {page}).",
           "prev": "← Previous page", "next": "Next page →", "results_for": "Results for: {q} (page {page})",
           "recent": "recent", "view": "view on GetComics.org", "download": "Download selected", "downloads": "Downloads",
           "search_error": "Search error: {e}", "not_found": "Not found", "other_lang": "Español",
           "queued": "queued", "downloading": "downloading", "done": "done → {detail}/", "error": "error: {detail}"},
}


def pick_lang(cookie: str, accept_language: str) -> str:
    # explicit choice (toggle cookie) wins; it lives in the browser, so it survives image updates
    if m := re.search(r"(?:^|;\s*)lang=(es|en)\b", cookie or ""):
        return m[1]
    return "en" if (accept_language or "").lower().startswith("en") else "es"


def series_name(title: str) -> str:
    # Kavita ignores files in the library root: one folder per series.
    # "Exciting Comics Vol 52 - Vol 58 (1946)" -> "Exciting Comics"
    # "The Amazing Spider-Man #1 (1963)" -> "The Amazing Spider-Man"
    # "John Constantine, Hellblazer Vol. 14 – Good Intentions (2016)" -> "John Constantine - Hellblazer"
    name = re.sub(r"\(.*?\)|\[.*?\]", "", title)       # drop (1946), [scan info]
    name = re.split(r"\s(?:Vol\.?|Volume)\s*\d", name, flags=re.I)[0]  # drop "Vol. 14 – subtitle" and ranges
    name = re.sub(r"\s+[–—-]\s+|\s*,\s+", " - ", name.strip())  # "A, B" / "A – B" -> "A - B": one folder per series
    name = re.sub(r"\s(18|19|20)\d\d\s*$", "", name.strip())  # drop bare trailing year
    name = re.sub(r"\s*-\s*(#|No\.?)?\s*\d+\s*$", "", name.strip(), flags=re.I)  # drop range end " - #5"
    name = re.sub(r"\s*(#|No\.?|v)?\s*\d+\s*$", "", name.strip(), flags=re.I)  # drop trailing issue
    name = safe_filename(name).strip(" .-_")
    return name or "Otros"


def worker():
    # ponytail: one download at a time, in-memory history (lost on restart)
    while True:
        job, url = work.get()
        job["status"] = "downloading"
        try:
            folder = DOWNLOAD_DIR / series_name(job["title"])
            folder.mkdir(parents=True, exist_ok=True)
            download_comics({url: job["title"]}, folder, prompt=False)
            job["status"], job["detail"] = "done", folder.name
        except Exception as e:
            job["status"], job["detail"] = "error", str(e)


def num(value):
    return int(value) if value and value.strip().isdigit() else None


PAGE = """<!doctype html><html lang="{lang}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>GetComics.org Scrapper</title>
<style>
body{{font-family:system-ui,sans-serif;max-width:760px;margin:auto;padding:12px;background:#111;color:#eee}}
input,button{{font-size:16px;padding:8px;margin:2px 0;background:#222;color:#eee;border:1px solid #444;border-radius:6px}}
input[type=text]{{width:100%;box-sizing:border-box}} .row{{display:flex;gap:6px}} .row input{{width:100%}}
table{{width:100%;border-collapse:collapse}} td{{padding:8px 4px;border-bottom:1px solid #333}}
a{{color:#9cf}} button{{background:#5a3;border:0;cursor:pointer}} .dim{{color:#888;font-size:14px}}
.htmx-request#results{{opacity:.5}}
</style><script src="/htmx.min.js"></script></head><body>
<button type="button" onclick="history.back()">{t[back]}</button> <a class="dim" href="/lang/{other}">{t[other_lang]}</a>
<h2>GetComics.org Scrapper</h2>
<form method="get" action="/" hx-get="/" hx-target="#results" hx-push-url="true" hx-indicator="#spin">
<input type="text" name="q" placeholder="{t[title]}" value="{q}">
<div class="row">
<input name="date" inputmode="numeric" placeholder="{t[year]}" value="{date}">
<input name="results" inputmode="numeric" placeholder="{t[results]}" value="{results}">
</div>
<input type="hidden" name="search" value="1">
<button>{t[search]}</button> <span id="spin" class="htmx-indicator dim">{t[searching]}</span>
</form>
<div id="results" hx-boost="true" hx-target="#results" hx-indicator="#spin">{body}</div>
<div id="jobs" hx-get="/jobs" hx-trigger="every 3s">{jobs}</div>
<p>{t[dest]}: {dest}/&lt;{t[series]}&gt;/</p>
</body></html>"""


def render_results(params, lang="es"):
    t = TEXT[lang]
    q = params.get("q", "")
    page = num(params.get("page")) or 1
    prev_url = "/?" + urlencode({**params, "page": page - 1})
    prev_link = f'<a href="{escape(prev_url)}">{t["prev"]}</a> ' if page > 1 else ""

    if (q, page) not in cache:
        comics = GetComics(q, num(params.get("results")) or 15, False)
        comics.page = page
        comics.find_pages(date=num(params.get("date")))
        comics.get_download_links()
        if not comics.comic_links:
            return f"<p>{t['none'].format(q=escape(q), page=page)}</p>{prev_link}"
        cache[(q, page)] = (comics.page_links, comics.comic_links)
    page_links, comic_links = cache[(q, page)]

    # comic_links is keyed by download URL; page_links maps identifier -> title
    ids = {title: ident for ident, title in page_links.items()}
    rows = []
    for i, (url, title) in enumerate(comic_links.items(), 1):
        item = f"{ids.get(title, '')}"
        rows.append(f'<tr><td><input type="checkbox" name="item" value="{escape(url)}\t{escape(title)}"></td>'
                    f'<td>{i}</td><td>{escape(title)}<br><a class="dim" href="{escape(item)}" target="_blank">{t["view"]}</a></td>')
    next_url = "/?" + urlencode({**params, "page": page + 1})
    return (f'<h3>{t["results_for"].format(q=escape(q) or t["recent"], page=page)}</h3>'
            f'<form method="post" action="/download" hx-post="/download" hx-target="#jobs" hx-on::after-request="this.reset()"><table>{"".join(rows)}</table>'
            f'<button>{t["download"]}</button></form>'
            # pagination outside the form: inside it, htmx would inherit the form's hx-target="#jobs"
            f'<p>{prev_link}<a href="{escape(next_url)}">{t["next"]}</a></p>')


def render_jobs(lang="es"):
    if not jobs:
        return ""
    t = TEXT[lang]
    items = "".join(f"<li>{escape(j['title'])} — {escape(t[j['status']].format(detail=j.get('detail', '')))}</li>"
                    for j in reversed(jobs[-20:]))
    return f'<h3>{t["downloads"]}</h3><ul>{items}</ul>'


class Handler(BaseHTTPRequestHandler):
    def send_html(self, html, status=200):
        data = html.encode()
        self.send_response(status)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def lang(self):
        return pick_lang(self.headers.get("Cookie"), self.headers.get("Accept-Language"))

    def do_GET(self):
        url = urlparse(self.path)
        lang = self.lang()
        if url.path in ("/lang/es", "/lang/en"):
            back = urlparse(self.headers.get("Referer", "/"))  # path+query only: no open redirect
            self.send_response(303)
            self.send_header("Set-Cookie", f"lang={url.path[-2:]}; Path=/; Max-Age=315360000; SameSite=Lax")
            self.send_header("Location", (back.path or "/") + (f"?{back.query}" if back.query else ""))
            return self.end_headers()
        if url.path == "/jobs":
            return self.send_html(render_jobs(lang))
        if url.path == "/htmx.min.js":
            data = HTMX.read_bytes()
            self.send_response(200)
            self.send_header("Content-Type", "text/javascript")
            self.send_header("Cache-Control", "max-age=86400")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            return self.wfile.write(data)
        if url.path != "/":
            return self.send_html(TEXT[lang]["not_found"], 404)
        params = {k: v[0] for k, v in parse_qs(url.query).items()}
        try:
            body = render_results(params, lang) if "search" in params else ""
        except Exception as e:
            body = f"<p>{TEXT[lang]['search_error'].format(e=escape(str(e)))}</p>"
        if self.headers.get("HX-Target") == "results":  # htmx search/pagination: only the results fragment
            return self.send_html(body)
        self.send_html(PAGE.format(
            lang=lang, t=TEXT[lang], other="en" if lang == "es" else "es",
            q=escape(params.get("q", "")), date=escape(params.get("date", "")),
            results=escape(params.get("results", "")), body=body, jobs=render_jobs(lang),
            dest=escape(str(DOWNLOAD_DIR))))

    def do_POST(self):
        if self.path != "/download":
            return self.send_html(TEXT[self.lang()]["not_found"], 404)
        length = int(self.headers.get("Content-Length", 0))
        form = parse_qs(self.rfile.read(length).decode())
        for value in form.get("item", []):
            url, _, title = value.partition("\t")
            job = {"title": title or url, "status": "queued"}
            jobs.append(job)
            work.put((job, url))
        if self.headers.get("HX-Request"):
            return self.send_html(render_jobs(self.lang()))
        self.send_response(303)
        self.send_header("Location", "/")
        self.end_headers()


if __name__ == "__main__":
    DOWNLOAD_DIR.mkdir(parents=True, exist_ok=True)
    threading.Thread(target=worker, daemon=True).start()
    print(f"Listening on :{PORT}, downloading to {DOWNLOAD_DIR}")
    ThreadingHTTPServer(("0.0.0.0", PORT), Handler).serve_forever()
