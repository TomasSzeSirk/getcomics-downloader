import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import download
import getinfo
import web


def resp(text="", status=200, url=""):
    r = mock.Mock(status_code=status, text=text, url=url)
    r.raise_for_status = mock.Mock(side_effect=None if status == 200 else Exception(f"HTTP {status}"))
    return r


SEARCH_HTML = """
<article><h1 class="post-title"><a href="https://getcomics.org/batman-1">Batman #1 (2024)</a></h1></article>
<article><h1><a href="https://getcomics.org/saga-2">Saga #2</a></h1></article>
<article><h1>Sin link</h1></article>
"""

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
<p><a href="https://example.com/otra">Otra cosa</a></p>
"""


class FindPages(unittest.TestCase):
    def test_parses_articles_and_advances_page(self):
        gc = getinfo.GetComics("batman", 15, False)
        with mock.patch.object(getinfo.requests, "get", return_value=resp(SEARCH_HTML)) as get:
            gc.find_pages()
        self.assertIn("/page/1?s=batman", get.call_args[0][0])
        self.assertEqual(gc.page_links, {
            "https://getcomics.org/batman-1": "Batman #1 (2024)",
            "https://getcomics.org/saga-2": "Saga #2",
        })
        self.assertEqual(gc.page, 2)

    def test_http_error_leaves_state(self):
        gc = getinfo.GetComics("x", 15, False)
        with mock.patch.object(getinfo.requests, "get", return_value=resp(status=403)):
            gc.find_pages()
        self.assertEqual((gc.page_links, gc.page), ({}, 1))

    def test_network_error_does_not_raise(self):
        gc = getinfo.GetComics("x", 15, False)
        with mock.patch.object(getinfo.requests, "get", side_effect=ConnectionError("down")):
            gc.find_pages()
        self.assertEqual(gc.page_links, {})


class DownloadLinks(unittest.TestCase):
    def links(self, html, status=200):
        gc = getinfo.GetComics("batman", 15, False)
        gc.page_links = {"https://getcomics.org/batman": "Batman Collection"}
        with mock.patch.object(getinfo.requests, "get", return_value=resp(html, status)):
            gc.get_download_links()
        return gc.comic_links

    def test_main_preferred_mediafire_fallback_and_titles(self):
        self.assertEqual(self.links(POST_HTML), {
            "https://getcomics.org/dlds/b1": "Batman Vol 1",                  # main, size stripped
            "_MEDIAFIRE_https://www.mediafire.com/file/b2": "Batman Vol 2",   # only mediafire in row
            "https://getcomics.org/dlds/sin-li": "Batman Collection",         # no <li> -> page title
        })

    def test_rate_limit_is_retried(self):
        gc = getinfo.GetComics("batman", 15, False)
        gc.page_links = {"https://getcomics.org/batman": "Batman Collection"}
        with mock.patch.object(getinfo.requests, "get", side_effect=[resp(status=429), resp(POST_HTML)]), \
             mock.patch.object(getinfo.time, "sleep") as sleep:
            gc.get_download_links()
        sleep.assert_called_once_with(1)
        self.assertIn("https://getcomics.org/dlds/b1", gc.comic_links)

    def test_page_error_is_skipped(self):
        self.assertEqual(self.links("", status=500), {})


class Filenames(unittest.TestCase):
    def test_safe_filename_strips_forbidden_chars(self):
        self.assertEqual(download.safe_filename('a/b\\c:d*e?f"g<h>i|j.cbz'), "abcdefghij.cbz")

    def test_create_file_name_avoids_overwrite(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "x.cbz")
            self.assertEqual(download.create_file_name(str(p)), str(p))
            p.touch()
            self.assertEqual(download.create_file_name(str(p)), f"{d}/x (0).cbz")
            Path(d, "x (0).cbz").touch()
            self.assertEqual(download.create_file_name(str(p)), f"{d}/x (1).cbz")


class DownloadComics(unittest.TestCase):
    def run_dc(self, url, title, head_url=None):
        d = tempfile.TemporaryDirectory()
        self.addCleanup(d.cleanup)
        with mock.patch.object(download.requests, "head", return_value=resp(url=head_url)), \
             mock.patch.object(download, "download_file") as df:
            download.download_comics({url: title}, Path(d.name), prompt=False)
        return df.call_args, Path(d.name)

    def test_direct_url_uses_url_filename(self):
        # regression: UnboundLocalError on file_name for non-MediaFire links
        call, d = self.run_dc("https://ex.com/files/Batman%20001.cbz", "Batman")
        self.assertEqual(call.args[0], "https://ex.com/files/Batman%20001.cbz")
        self.assertEqual(call.kwargs["filename"], d / "Batman 001.cbz")

    def test_url_without_extension_follows_redirect(self):
        call, d = self.run_dc("https://getcomics.org/dlds/abc", "Batman", head_url="https://cdn.ex/Batman.cbr")
        self.assertEqual(call.args[0], "https://cdn.ex/Batman.cbr")
        self.assertEqual(call.kwargs["filename"], d / "Batman.cbr")

    def test_mediafire_uses_title_and_extension(self):
        call, d = self.run_dc("_MEDIAFIRE_https://www.mediafire.com/file/k", "Saga: #1",
                              head_url="https://www.mediafire.com/file/k/saga.cbz/file")
        self.assertEqual(call.kwargs["filename"], d / "Saga #1.cbz")

    def test_mediafire_without_extension_defaults_zip(self):
        call, d = self.run_dc("_MEDIAFIRE_https://www.mediafire.com/file/k", "Saga",
                              head_url="https://www.mediafire.com/file/k/file")
        self.assertEqual(call.kwargs["filename"], d / "Saga.zip")


class DownloadFile(unittest.TestCase):
    def test_streams_to_destination(self):
        r = mock.Mock(history=[], url="https://ex.com/a.cbz", headers={"content-length": "6"})
        r.iter_content.return_value = [b"abc", b"def"]
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(download.requests, "get", return_value=r):
            dest = Path(d, "a.cbz")
            download.download_file("https://ex.com/a.cbz", filename=dest)
            self.assertEqual(dest.read_bytes(), b"abcdef")


class ZipPermissions(unittest.TestCase):
    def make_zip(self, path, mode):
        with zipfile.ZipFile(path, "w") as z:
            info = zipfile.ZipInfo("p1.jpg")
            info.external_attr = mode << 16
            z.writestr(info, b"img")

    def test_fixes_unreadable_modes(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d, "c.cbz")
            self.make_zip(p, 0o200)  # write-only: unreadable
            download.fix_zip_permissions(p)
            with zipfile.ZipFile(p) as z:
                self.assertEqual(z.infolist()[0].external_attr >> 16, 0o644)
                self.assertEqual(z.read("p1.jpg"), b"img")

    def test_leaves_good_zip_and_non_zip_untouched(self):
        with tempfile.TemporaryDirectory() as d:
            good, txt = Path(d, "g.cbz"), Path(d, "t.txt")
            self.make_zip(good, 0o644)
            txt.write_bytes(b"hola")
            before = good.read_bytes()
            download.fix_zip_permissions(good)
            download.fix_zip_permissions(txt)
            self.assertEqual(good.read_bytes(), before)
            self.assertEqual(txt.read_bytes(), b"hola")


class WebHelpers(unittest.TestCase):
    def test_series_name(self):
        cases = {
            "Exciting Comics Vol 52 - Vol 58 (1946)": "Exciting Comics",  # per web.py comment,
            "The Amazing Spider-Man #1 (1963)": "The Amazing Spider-Man",
            "Saga Volume 3": "Saga",
            "Batman 2024": "Batman",
            "Batman No. 12 [scan]": "Batman",
            "X-Men: Red": "X-Men Red",
            "(1999)": "Otros",
        }
        for title, expected in cases.items():
            with self.subTest(title):
                self.assertEqual(web.series_name(title), expected)

    def test_num(self):
        self.assertEqual([web.num(v) for v in ("12", " 3 ", "", None, "abc", "-1")],
                         [12, 3, None, None, None, None])

    def test_render_results_escapes_html(self):
        with mock.patch.object(web, "cache", {}), mock.patch.object(web, "GetComics") as GC:
            gc = GC.return_value
            gc.comic_links = {"https://ex.com/a.cbz": "<script>x</script>"}
            gc.page_links = {"https://getcomics.org/p": "<script>x</script>"}
            html = web.render_results({"q": "<b>", "search": "1"})
        self.assertNotIn("<script>", html)
        self.assertNotIn("<b>", html)
        self.assertIn("&lt;script&gt;", html)

    def test_render_results_empty(self):
        with mock.patch.object(web, "cache", {}), mock.patch.object(web, "GetComics") as GC:
            GC.return_value.comic_links = {}
            self.assertIn("No hay resultados", web.render_results({"q": "zzz"}))

    def test_results_are_cached_per_query_and_page(self):
        with mock.patch.object(web, "cache", {}), mock.patch.object(web, "GetComics") as GC:
            GC.return_value.comic_links = {"https://ex.com/a.cbz": "Saga #1"}
            GC.return_value.page_links = {}
            first = web.render_results({"q": "saga", "page": "2"})
            self.assertEqual(web.render_results({"q": "saga", "page": "2"}), first)
            self.assertEqual(GC.call_count, 1)
            web.render_results({"q": "saga", "page": "3"})
            self.assertEqual(GC.call_count, 2)

    def test_empty_page_links_back_and_is_not_cached(self):
        with mock.patch.object(web, "cache", {}) as cache, mock.patch.object(web, "GetComics") as GC:
            GC.return_value.comic_links = {}
            html = web.render_results({"q": "saga", "page": "4", "search": "1"})
            self.assertIn('href="/?q=saga&amp;page=3&amp;search=1"', html)
            self.assertIn("Página anterior", html)
            self.assertEqual(cache, {})
            self.assertNotIn("Página anterior", web.render_results({"q": "saga"}))


class Worker(unittest.TestCase):
    def test_worker_downloads_into_series_folder_and_reports_errors(self):
        with tempfile.TemporaryDirectory() as d, \
             mock.patch.object(web, "DOWNLOAD_DIR", Path(d)), \
             mock.patch.object(web, "download_comics", side_effect=[None, RuntimeError("boom")]) as dc:
            threading.Thread(target=web.worker, daemon=True).start()
            ok, bad = {"title": "Saga #1", "status": "en cola"}, {"title": "X", "status": "en cola"}
            web.work.put((ok, "https://ex.com/1"))
            web.work.put((bad, "https://ex.com/2"))
            deadline = time.time() + 5
            while bad["status"] in ("en cola", "descargando") and time.time() < deadline:
                time.sleep(0.01)
            self.assertEqual(ok["status"], "listo → Saga/")
            self.assertEqual(bad["status"], "error: boom")
            self.assertEqual(dc.call_args_list[0].args[:2], ({"https://ex.com/1": "Saga #1"}, Path(d, "Saga")))


class HttpServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), web.Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_port}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()

    def test_home(self):
        with urllib.request.urlopen(self.base + "/") as r:
            self.assertEqual(r.status, 200)
            self.assertIn("GetComics.org Scrapper", r.read().decode())

    def test_unknown_path_404(self):
        with self.assertRaises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(self.base + "/nada")
        self.assertEqual(e.exception.code, 404)
        e.exception.close()

    def test_post_download_enqueues_and_redirects(self):
        class NoRedirect(urllib.request.HTTPRedirectHandler):
            def redirect_request(self, *a, **k):
                return None
        body = "item=" + urllib.request.quote("https://ex.com/a.cbz\tSaga #1")
        with mock.patch.object(web, "work") as work, mock.patch.object(web, "jobs", []) as jobs:
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.build_opener(NoRedirect).open(self.base + "/download", body.encode())
            self.assertEqual((e.exception.code, e.exception.headers["Location"]), (303, "/"))
            e.exception.close()
            self.assertEqual(jobs, [{"title": "Saga #1", "status": "en cola"}])
            work.put.assert_called_once_with((jobs[0], "https://ex.com/a.cbz"))

    def get(self, path, headers=None, data=None):
        req = urllib.request.Request(self.base + path, data=data, headers=headers or {})
        with urllib.request.urlopen(req) as r:
            return r.status, r.headers, r.read().decode()

    def test_home_loads_vendored_htmx(self):
        _, _, html = self.get("/")
        self.assertIn('<script src="/htmx.min.js">', html)
        status, headers, js = self.get("/htmx.min.js")
        self.assertEqual((status, headers["Content-Type"]), (200, "text/javascript"))
        self.assertIn("htmx", js[:100])

    def test_htmx_search_returns_only_results_fragment(self):
        with mock.patch.object(web, "render_results", return_value="<table>R</table>") as rr:
            _, _, body = self.get("/?q=saga&search=1", {"HX-Request": "true", "HX-Target": "results"})
        self.assertEqual(body, "<table>R</table>")
        rr.assert_called_once_with({"q": "saga", "search": "1"})

    def test_jobs_fragment(self):
        with mock.patch.object(web, "jobs", [{"title": "Saga <1>", "status": "en cola"}]):
            _, _, body = self.get("/jobs")
        self.assertNotIn("<html", body)
        self.assertIn("Saga &lt;1&gt; — en cola", body)

    def test_htmx_post_download_returns_jobs_fragment(self):
        body = ("item=" + urllib.request.quote("https://ex.com/a.cbz\tSaga #1")).encode()
        with mock.patch.object(web, "work") as work, mock.patch.object(web, "jobs", []):
            status, _, html = self.get("/download", {"HX-Request": "true"}, body)
        self.assertEqual(status, 200)
        self.assertIn("Saga #1 — en cola", html)
        work.put.assert_called_once()


if __name__ == "__main__":
    unittest.main()
