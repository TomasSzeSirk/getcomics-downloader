import tempfile
import unittest
import zipfile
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
    <a href="https://getcomics.org/dls/px1" title="PIXELDRAIN">PIXELDRAIN</a>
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

    def test_mirrors_grouped_in_fallback_order_with_titles(self):
        self.assertEqual(self.links(resp(POST_HTML)), {
            # main -> mediafire -> pixeldrain, size stripped from title
            "https://getcomics.org/dlds/b1 _MEDIAFIRE_https://www.mediafire.com/file/b1 https://getcomics.org/dls/px1":
                "Batman Vol 1",
            "_MEDIAFIRE_https://www.mediafire.com/file/b2": "Batman Vol 2",   # only mediafire
            "https://getcomics.org/dlds/sin-li": "Batman Collection",         # no <li> -> page title
        })

    def test_rate_limit_is_retried(self):
        # regression: 429 from getcomics silently dropped results
        self.assertIn("Batman Vol 1", self.links(resp(status=429), resp(POST_HTML)).values())


class Download(unittest.TestCase):
    def test_direct_url_uses_url_filename(self):
        # regression: UnboundLocalError on file_name for non-MediaFire links
        with tempfile.TemporaryDirectory() as d, mock.patch.object(download, "download_file") as df:
            download.download_comics({"https://ex.com/f/Batman%20001.cbz": "Batman"}, Path(d), prompt=False)
            self.assertEqual(df.call_args.kwargs["filename"], Path(d, "Batman 001.cbz"))

    def test_falls_back_main_then_mediafire_then_pixeldrain(self):
        info = mock.Mock(status_code=200, **{"json.return_value": {"name": "Saga 001.cbz"}})
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(download, "fetch", side_effect=[resp(url="https://cdn.ex/Saga.cbz"),      # main head
                                                              resp(url="https://www.mediafire.com/f/k/s.cbz/file"),  # mediafire resolve
                                                              resp(url="https://www.mediafire.com/f/k/s.cbz/file"),  # second head (no dot in last segment)
                                                              resp(url="https://pixeldrain.com/u/AbC1"),  # dls -> pixeldrain
                                                              info]), \
             mock.patch.object(download, "download_file", side_effect=[Exception("403"), Exception("mf down"), None]) as df:
            download.download_comics({"https://getcomics.org/dls/m _MEDIAFIRE_https://www.mediafire.com/f/k https://getcomics.org/dls/p": "Saga"},
                                     Path(d), prompt=False)
            self.assertEqual([c.args[0] for c in df.call_args_list],
                             ["https://cdn.ex/Saga.cbz", "https://www.mediafire.com/f/k/s.cbz/file",
                              "https://pixeldrain.com/api/file/AbC1?download"])
            self.assertEqual(df.call_args.kwargs["filename"], Path(d, "Saga 001.cbz"))

    def test_all_mirrors_failing_raises(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(download, "download_file", side_effect=Exception("403")):
            with self.assertRaises(Exception):
                download.download_comics({"https://ex.com/a.cbz https://ex.com/b.cbz": "Saga"}, Path(d), prompt=False)

    def test_year_volume_removed_from_comicinfo(self):
        # regression: <Volume>2024</Volume> (series start year) made Kavita file issues under "Volume 2024"
        with tempfile.TemporaryDirectory() as d:
            # (volume, year, kept): start year removed; real volume, pre-1930 or after <Year> kept
            for volume, year, kept in (("2024", "2026", False), ("3", "2026", True),
                                       ("1850", "2026", True), ("2024", "2020", True)):
                p = Path(d, f"{volume}-{year}.cbz")
                with zipfile.ZipFile(p, "w") as z:
                    z.writestr("ComicInfo.xml", f"<ComicInfo><Series>Absolute Batman</Series><Volume>{volume}</Volume>"
                                                f"<Number>17</Number><Year>{year}</Year></ComicInfo>")
                    z.writestr("p1.jpg", b"img")
                download.fix_zip_for_kavita(p)
                with zipfile.ZipFile(p) as z:
                    xml = z.read("ComicInfo.xml").decode()
                    self.assertEqual("<Volume>" in xml, kept, (volume, year))
                    self.assertIn("<Number>17</Number>", xml)
                    self.assertEqual(z.read("p1.jpg"), b"img")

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
        # regression: TPBs with subtitle and "," vs "–" spellings split one series into many folders
        for title in ("John Constantine, Hellblazer Vol. 14 – Good Intentions (2016)",
                      "John Constantine – Hellblazer Vol. 15 – Highwater (2017)"):
            self.assertEqual(web.series_name(title), "John Constantine - Hellblazer")
        self.assertEqual(web.series_name("Absolute Batman Vol. 3 – Devil’s Workshop (TPB) (2026)"), "Absolute Batman")

    def test_results_escape_html(self):
        self.assertNotIn("<script>", self.render("<script>x</script>"))

    def test_language_toggle_wins_over_browser_language(self):
        self.assertEqual(web.pick_lang("a=1; lang=en", "es-AR,es"), "en")
        self.assertEqual(web.pick_lang("lang=es", "en-US"), "es")
        self.assertEqual(web.pick_lang(None, "en-US,en"), "en")
        self.assertEqual(web.pick_lang("", ""), "es")
        with mock.patch.object(web, "cache", {}), mock.patch.object(web, "GetComics") as GC:
            GC.return_value.comic_links = {"https://ex.com/a.cbz": "Saga #1"}
            GC.return_value.page_links = {}
            html = web.render_results({"q": "saga", "page": "2"}, "en")
        self.assertIn("Next page", html)
        self.assertNotIn("Página", html)

    def test_pagination_is_outside_download_form(self):
        # regression: inside the form, htmx links inherit hx-target="#jobs" and page 2 never shows
        html = self.render()
        self.assertGreater(html.index("Página siguiente"), html.index("</form>"))


if __name__ == "__main__":
    unittest.main()
