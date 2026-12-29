import tempfile
import unittest
from pathlib import Path
from unittest import mock

import download
import getinfo
import web


def resp(text="", status=200, url=""):
    r = mock.Mock(status_code=status, text=text, url=url)
    r.raise_for_status = mock.Mock(side_effect=None if status == 200 else Exception(f"HTTP {status}"))
    return r


POST_HTML = """
<ul>
  <li>Batman Vol 1 (120 MB) :
    <a href="https://getcomics.org/dlds/b1" title="DOWNLOAD NOW">Main Server</a>
    <a href="https://www.mediafire.com/file/b1">Mediafire</a>
  </li>
  <li>Batman Vol 2 :
    <a href="https://www.mediafire.com/file/b2">Mediafire</a>
  </li>
</ul>
<p><a href="https://getcomics.org/dlds/sin-li" title="DOWNLOAD NOW">Download</a></p>
"""


class Scraper(unittest.TestCase):
    def links(self, *responses):
        gc = getinfo.GetComics("batman", 15, False)
        gc.page_links = {"https://getcomics.org/batman": "Batman Collection"}
        with mock.patch.object(getinfo.requests, "get", side_effect=responses), \
             mock.patch.object(getinfo.time, "sleep"):
            gc.get_download_links()
        return gc.comic_links

    def test_main_preferred_mediafire_fallback_and_titles(self):
        self.assertEqual(self.links(resp(POST_HTML)), {
            "https://getcomics.org/dlds/b1": "Batman Vol 1",                  # main, size stripped
            "_MEDIAFIRE_https://www.mediafire.com/file/b2": "Batman Vol 2",   # only mediafire in row
            "https://getcomics.org/dlds/sin-li": "Batman Collection",         # no <li> -> page title
        })

    def test_rate_limit_is_retried(self):
        # regression: 429 from getcomics silently dropped results
        self.assertIn("https://getcomics.org/dlds/b1", self.links(resp(status=429), resp(POST_HTML)))


class Download(unittest.TestCase):
    def test_direct_url_uses_url_filename(self):
        # regression: UnboundLocalError on file_name for non-MediaFire links
        with tempfile.TemporaryDirectory() as d, mock.patch.object(download, "download_file") as df:
            download.download_comics({"https://ex.com/f/Batman%20001.cbz": "Batman"}, Path(d), prompt=False)
            self.assertEqual(df.call_args.kwargs["filename"], Path(d, "Batman 001.cbz"))

    def test_http_error_raises_and_saves_nothing(self):
        # regression: an error page was saved as the comic and reported "listo"
        error = resp(status=404)
        error.configure_mock(history=[], headers={}, **{"iter_content.return_value": [b"<html>404</html>"]})
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(download.requests, "get", return_value=error):
            dest = Path(d, "a.cbz")
            with self.assertRaises(Exception):
                download.download_file("https://ex.com/a.cbz", filename=dest)
            self.assertFalse(dest.exists())


class Web(unittest.TestCase):
    def render(self, title="Saga #1"):
        with mock.patch.object(web, "cache", {}), mock.patch.object(web, "GetComics") as GC:
            GC.return_value.comic_links = {"https://ex.com/a.cbz": title}
            GC.return_value.page_links = {}
            return web.render_results({"q": "saga", "page": "2"})

    def test_series_name(self):
        # regression: ranges like " - Vol 58" kept part of the volume in the folder name
        self.assertEqual(web.series_name("Exciting Comics Vol 52 - Vol 58 (1946)"), "Exciting Comics")
        self.assertEqual(web.series_name("The Amazing Spider-Man #1 (1963)"), "The Amazing Spider-Man")

    def test_results_escape_html(self):
        self.assertNotIn("<script>", self.render("<script>x</script>"))

    def test_pagination_is_outside_download_form(self):
        # regression: inside the form, htmx links inherit hx-target="#jobs" and page 2 never shows
        html = self.render()
        self.assertGreater(html.index("Página siguiente"), html.index("</form>"))


if __name__ == "__main__":
    unittest.main()
