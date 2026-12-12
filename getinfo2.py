import re

import requests
from urllib.parse import quote
from rich.console import Console

BASE_URL = "https://archive.org"

HEADERS = {
    'User-Agent': 'comics-downloader/1.0 (public domain search)'
}

# Public domain filters. Internet Archive licenses are set by whoever uploads,
# so we also cap the year (US works before 1964 needed renewal; most comics
# were never renewed) and drop publishers/characters known to have renewed.
# ponytail: heuristic blocklist, extend when a renewed title slips through.
MAX_YEAR = 1963
EXCLUDED_PUBLISHERS = 'DC OR National OR Marvel OR Timely OR Atlas OR Disney OR Dell OR Archie OR Harvey'
EXCLUDED_TITLES = ('Superman OR Batman OR "Wonder Woman" OR "Captain America" OR "Sub-Mariner" '
                   'OR "Human Torch" OR Archie OR "Donald Duck" OR Mickey OR Casper')

FORMATS = (".cbz", ".cbr", ".cb7", ".pdf")  # order = preference

console = Console()


def issue_number(title: str):
    # Last number in the title that is not a year, e.g. "Exciting Comics 58 (1947)" -> 58
    numbers = [int(n) for n in re.findall(r"\d+", title) if not (len(n) == 4 and 1800 <= int(n) <= 2100)]
    return numbers[-1] if numbers else None


class GetComics:
    def __init__(self, query: str, results: str, verbose: bool, min_issue=None, max_issue=None):
        self.query = query or ""
        self.num_results_desired = int(results)
        self.verbose = verbose
        self.min_issue = min_issue
        self.max_issue = max_issue
        self.page = 1
        self.page_links = {}
        self.comic_links = {}

    def search_query(self, date=None):
        terms = [t.lower() for t in re.sub(r"[^\w\s]", " ", self.query).split()]
        parts = [
            "collection:comics",
            "licenseurl:*publicdomain*",
            f"year:[{date or 1800} TO {MAX_YEAR}]",
            f"NOT publisher:({EXCLUDED_PUBLISHERS})",
            f"NOT title:({EXCLUDED_TITLES})",
        ]
        if terms:
            parts.append("title:(" + " AND ".join(terms) + ")")
        return " AND ".join(parts)

    def find_pages(self, date=None):
        url = f"{BASE_URL}/advancedsearch.php"
        filtering = self.min_issue is not None or self.max_issue is not None
        params = {
            "q": self.search_query(date),
            "fl[]": ["identifier", "title", "year"],
            # Issue numbers live in free-text titles, so fetch wider and filter here.
            "rows": 100 if filtering else self.num_results_desired,
            "page": self.page,
            "output": "json",
        }
        if not self.query:
            params["sort[]"] = "addeddate desc"

        try:
            if self.verbose:
                console.print(f"Searching {url} q={params['q']} page={self.page}")
            response = requests.get(url, params=params, headers=HEADERS, timeout=15)
        except Exception as e:
            console.print(f"Error contacting URL: {url}")
            console.print(e)
            return

        if response.status_code != 200:
            if self.verbose:
                console.print(f"[bold red]Request failed with status {response.status_code} for {url}[/bold red]")
            return

        docs = response.json().get("response", {}).get("docs", [])
        if not docs and self.verbose:
            console.print(f"[bold red]No results on page {self.page}.[/bold red]")

        for doc in docs:
            # Internet Archive fields can be a string or a list of strings
            title, year = (v[0] if isinstance(v, list) else v for v in (doc.get("title", doc["identifier"]), doc.get("year")))
            title = str(title).strip()
            if year and str(year) not in title:
                title = f"{title} ({year})"
            issue = issue_number(title)
            if self.min_issue is not None and (issue is None or issue < self.min_issue):
                continue
            if self.max_issue is not None and (issue is None or issue > self.max_issue):
                continue
            self.page_links[doc["identifier"]] = title
            if len(self.page_links) >= self.num_results_desired:
                break

        self.page += 1

    def get_download_links(self):
        for identifier, title in self.page_links.items():
            url = f"{BASE_URL}/metadata/{identifier}/files"
            try:
                if self.verbose:
                    console.print(f"Opening {url}")
                files = requests.get(url, headers=HEADERS, timeout=15).json().get("result", [])
            except Exception as e:
                console.print(f"Error contacting URL: {url}")
                console.print(e)
                continue

            # Prefer files the uploader provided over ones Internet Archive derived.
            files.sort(key=lambda f: f.get("source") != "original")
            best = None
            for ext in FORMATS:
                best = next((f for f in files if f["name"].lower().endswith(ext)), None)
                if best:
                    break

            if best:
                self.comic_links[f"{BASE_URL}/download/{identifier}/{quote(best['name'])}"] = title
            elif any(f.get("format") == "JPEG" for f in files):
                # Image-only item: ask Internet Archive to zip the pages, a .cbz is just that.
                name = quote(re.sub(r'[\\/:*?"<>|]', "", title) + ".cbz")
                self.comic_links[f"{BASE_URL}/compress/{identifier}/formats=JPEG&file=/{name}"] = title
            elif self.verbose:
                console.print(f"No link found: {identifier}")
