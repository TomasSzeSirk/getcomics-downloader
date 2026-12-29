import requests
from urllib.parse import quote
from bs4 import BeautifulSoup
from rich.console import Console
import re
import time

BASE_URL = "https://getcomics.org"
MAIN_PATTERNS = ("getcomics.org/download", "getcomics.org/dlds/", "getcomics.org/dls/")
SIZE_RE = re.compile(r"\s*\(\s*[\d.,]+\s*(?:KB|MB|GB)\s*\)", re.IGNORECASE)

HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
}
#TODO: add filters for min/max issue numbers, and date filter for older weekly packs
console = Console()


def fetch(url, method="get", **kwargs):
    # getcomics (Cloudflare) answers 429 to bursts; back off and retry instead of dropping results
    for wait in (1, 2, 4, 8):
        response = getattr(requests, method)(url, headers=HEADERS, timeout=15, **kwargs)
        if response.status_code != 429:
            return response
        time.sleep(wait)
    return response

class GetComics:
    def __init__(self, query: str, results: str, verbose: bool):
        self.query = query
        self.num_results_desired = results
        self.verbose = verbose
        self.page = 1
        self.page_links = {}
        self.comic_links = {}

    def find_pages(self, date=None):
        url = f"{BASE_URL}/page/{self.page}?s={quote(self.query)}" #TODO: scrap weekly packs for last comics + date filter for older weekly packs and min/max year filter

        try:
            if self.verbose:
                console.print(f"Opening page {url}")
            response = fetch(url)
        except Exception as e:
            console.print(f"Error contacting URL: {url}")
            console.print(e)
            return

        if response.status_code != 200:
            if self.verbose:
                console.print(f"[bold red]Request failed with status {response.status_code} for {url}[/bold red]")
            return

        soup = BeautifulSoup(response.text, "html.parser")
        articles = soup.find_all("article")
        if len(articles) == 0:
            if self.verbose:
                console.print(f"[bold red]No <article> elements found on {url} (page layout may have changed or request was blocked).[/bold red]")
            return

        for article in articles:
            title_tag = article.find("h1", {"class": "post-title"})
            if not title_tag:
                title_tag = article.find("h1")
            if not title_tag:
                continue
            link_tag = title_tag.find("a")
            if not link_tag or not link_tag.get("href"):
                continue
            title = title_tag.text.strip()
            link = link_tag["href"]
            self.page_links[link] = title

        self.page += 1

    def link_kind(self, tag):
        href_l = tag["href"].lower()
        link_text = tag.get_text().upper()
        label = f"{link_text} {tag.get('title', '').upper()}"
        if (("DOWNLOAD NOW" in label or "MAIN SERVER" in link_text)
                and any(p in href_l for p in MAIN_PATTERNS)):
            return "main"
        if "MEDIAFIRE" in label or "mediafire.com" in href_l:
            return "mediafire"
        if "PIXELDRAIN" in label or "pixeldrain.com" in href_l:
            return "pixeldrain"


    def item_title(self, tag):
        """Título del volumen: primer texto directo del <li> que contiene el link."""
        li = tag.find_parent("li")
        if li is None:
            return None
        texto = li.find(string=True, recursive=False)
        if not texto:
            return None
        texto = SIZE_RE.sub("", texto.replace("\xa0", " "))
        return texto.strip().rstrip(":").strip() or None

    def get_download_links(self):
        for url, title in self.page_links.items():
            try:
                if self.verbose:
                    console.print(f"Opening page {url}")
                response = fetch(url)
                response.raise_for_status()
            except Exception as e:
                console.print(f"Error contacting URL: {url}\n{e}")
                continue

            soup = BeautifulSoup(response.text, "html.parser")
            before = len(self.comic_links)

            # ponytail: links with the same item title are mirrors of one item; first link of each kind wins
            items = {}
            for tag in soup.find_all("a", href=True):
                if kind := self.link_kind(tag):
                    name = self.item_title(tag) or title          # sin <li>, usa el título de la página
                    items.setdefault(name, {}).setdefault(kind, tag["href"])
            for name, urls in items.items():
                # key = mirrors separated by spaces, tried in this order by download_comics
                key = " ".join(("_MEDIAFIRE_" if kind == "mediafire" else "") + urls[kind]
                               for kind in ("main", "mediafire", "pixeldrain") if kind in urls)
                self.comic_links.setdefault(key, name)

            if self.verbose and len(self.comic_links) == before:
                console.print(f"No link found: {url}")