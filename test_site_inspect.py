"""Tests against a local HTTP server: python -m unittest -v"""

import contextlib
import gzip
import io
import json
import ssl
import sys
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import site_inspect as si

PAGE = """<!doctype html><html><head>
<base href="/assets/">
<script src="app.js" defer></script>
<script type="module" src="https://cdn.example.net/lib.mjs" async
        integrity="sha384-x" crossorigin="anonymous"></script>
<script>
  window.dataLayer = [];
</script>
<script type="application/ld+json">{"@context": "https://schema.org"}</script>
<script type="text/plain" data-consent="analytics" src="https://tracker.example.org/t.js"></script>
<!-- <script src="commented-out.js"></script> -->
<link rel="modulepreload" href="/chunk.mjs">
<link rel="preload" as="style" href="site.css">
</head><body><script></script></body></html>"""


BROWSER_PAGE = """<!doctype html><html><head>
<script src="/b/static.js"></script>
<script>
  document.cookie = "js_set=1; path=/; max-age=600";
  var s = document.createElement("script"); s.src = "/b/injected.js"; document.head.appendChild(s);
</script>
<script type="text/plain" data-consent="analytics" src="https://tracker.example.org/t.js"></script>
</head><body><iframe src="/b/frame"></iframe></body></html>"""

JS = "application/javascript"
BROWSER_ROUTES = {  # path -> (content type, extra headers, body)
    "/b/page": ("text/html", [], BROWSER_PAGE),
    "/b/static.js": (JS, [("Set-Cookie", "from_script=1; Path=/")], "window.s = 1;"),
    "/b/injected.js": (JS, [], "window.i = 1;"),
    "/b/frame": ("text/html", [], '<script src="/b/frame.js"></script>'),
    "/b/frame.js": (JS, [], "window.f = 1;"),
}


class Handler(BaseHTTPRequestHandler):
    cookie_seen_on_page = None

    def log_message(self, *args):
        pass

    def _send(self, status, headers, body=b""):
        self.send_response(status)
        for key, value in headers:
            self.send_header(key, value)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/start":
            self._send(302, [("Location", "/site/page"),
                             ("Set-Cookie", "hop=1; Path=/; HttpOnly")])
        elif self.path == "/site/page":
            Handler.cookie_seen_on_page = self.headers.get("Cookie")
            self._send(200, [
                ("Content-Type", "text/html; charset=utf-8"),
                ("Content-Encoding", "gzip"),
                ("Set-Cookie", "sid=abc; Max-Age=3600; Secure; SameSite=Lax"),
                ("Set-Cookie", "pref=dark"),
                ("Set-Cookie", "old=; Expires=Thu, 01 Jan 1970 00:00:00 GMT"),
            ], gzip.compress(PAGE.encode()))
        elif self.path == "/b/start":
            self._send(302, [("Location", "/b/page"), ("Set-Cookie", "hop=1; Path=/")])
        elif self.path in BROWSER_ROUTES:
            content_type, headers, body = BROWSER_ROUTES[self.path]
            self._send(200, [("Content-Type", content_type), *headers], body.encode())
        elif self.path == "/blocked":
            self._send(403, [("Content-Type", "text/html"), ("Set-Cookie", "cf=1; Path=/")],
                       b"<script src='/challenge.js'></script>")
        else:
            self._send(404, [])


class ServerMixin:
    @classmethod
    def start_server(cls):
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()


class LocalServerTest(ServerMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.start_server()
        cls.report = si.inspect_page(cls.base + "/start")

    def test_follows_redirect_and_carries_its_cookie(self):
        self.assertEqual([h.status for h in self.report.hops], [302, 200])
        self.assertEqual(self.report.final_url, self.base + "/site/page")
        self.assertIn("hop=1", Handler.cookie_seen_on_page)

    def test_scripts(self):
        got = [(s.kind, s.url, s.executes, s.third_party, s.flags) for s in self.report.scripts]
        self.assertEqual(got, [
            ("external", self.base + "/assets/app.js", True, False, ["defer"]),
            ("external", "https://cdn.example.net/lib.mjs", True, True,
             ["async", "module", "integrity", "crossorigin"]),
            ("inline", None, True, None, []),
            ("inline", None, False, None, ["inert: type=application/ld+json"]),
            ("external", "https://tracker.example.org/t.js", False, True,
             ["inert: type=text/plain"]),
            ("preload", self.base + "/chunk.mjs", True, False, ["modulepreload"]),
        ])
        self.assertEqual(self.report.scripts[2].preview, "window.dataLayer = [];")

    def test_cookies(self):
        hop, sid, pref, old = self.report.cookies
        self.assertEqual((hop.name, hop.status, hop.set_by), ("hop", 302, self.base + "/start"))
        self.assertTrue(hop.http_only and hop.host_only)
        self.assertEqual((hop.domain, hop.path, hop.expires), ("127.0.0.1", "/", None))

        self.assertTrue(sid.secure)
        self.assertEqual(sid.same_site, "Lax")
        self.assertIsNotNone(sid.expires)
        self.assertFalse(sid.deleted)

        self.assertEqual((pref.path, pref.expires), ("/site", None))
        self.assertTrue(old.deleted)
        self.assertFalse(any(c.third_party for c in self.report.cookies))

    def test_error_page_still_reported(self):
        report = si.inspect_page(self.base + "/blocked")
        self.assertEqual(report.status, 403)
        self.assertEqual([c.name for c in report.cookies], ["cf"])
        self.assertEqual([s.url for s in report.scripts], [self.base + "/challenge.js"])

    def test_cli_text(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(si.main([self.base + "/start"]), 0)
        text = out.getvalue()
        self.assertIn("Scripts: 6 (3 external, 2 inline, 1 preload, 2 not executed)", text)
        self.assertIn("Cookies: 4", text)
        self.assertIn("set by the 302 response from", text)

    def test_cli_json(self):
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(si.main(["--json", self.base + "/start"]), 0)
        data = json.loads(out.getvalue())
        self.assertEqual(len(data["scripts"]), 6)
        self.assertEqual([c["name"] for c in data["cookies"]], ["hop", "sid", "pref", "old"])

    def test_unreachable_host_exits_1(self):
        with contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(si.main(["--timeout", "3", "http://127.0.0.1:9/"]), 1)
        self.assertIn("could not fetch", err.getvalue())


class BrowserModeTest(ServerMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.start_server()
        try:
            cls.report = si.inspect_page_browser(cls.base + "/b/start", settle=5)
        except si.BrowserError as err:
            cls.server.shutdown()
            cls.server.server_close()
            raise unittest.SkipTest(f"browser mode unavailable: {err}")

    def test_hops(self):
        self.assertEqual([(h.status, h.url) for h in self.report.hops],
                         [(302, self.base + "/b/start"), (200, self.base + "/b/page")])

    def test_scripts(self):
        external = {s.url: s for s in self.report.scripts if s.kind == "external" and s.executes}
        self.assertEqual(set(external), {self.base + p for p in
                                         ("/b/static.js", "/b/injected.js", "/b/frame.js")})
        self.assertEqual(external[self.base + "/b/static.js"].flags, [])
        self.assertEqual(external[self.base + "/b/static.js"].status, 200)
        self.assertEqual(external[self.base + "/b/injected.js"].flags, ["injected"])
        frame_js = external[self.base + "/b/frame.js"]
        self.assertEqual((frame_js.flags, frame_js.frame), (["iframe: 127.0.0.1"], self.base + "/b/frame"))

        inline = [s for s in self.report.scripts if s.kind == "inline"]
        self.assertEqual(len(inline), 1)
        self.assertEqual(inline[0].flags, [])  # in the served HTML, so not "injected"
        inert = [s for s in self.report.scripts if not s.executes]
        self.assertEqual([(s.url, s.flags) for s in inert],
                         [("https://tracker.example.org/t.js", ["inert: type=text/plain"])])

    def test_cookies(self):
        got = {c.name: (c.source, c.set_by, c.status) for c in self.report.cookies}
        self.assertEqual(got, {
            "from_script": ("http", self.base + "/b/static.js", 200),
            "hop": ("http", self.base + "/b/start", 302),
            "js_set": ("javascript", None, None),
        })

    def test_cli_text(self):
        with mock.patch.object(si, "inspect_page_browser", return_value=self.report), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(si.main(["--browser", self.base + "/b/start"]), 0)
        text = out.getvalue()
        self.assertIn("(browser mode)", text)
        self.assertIn("1 injected at runtime, 1 in iframes", text)
        self.assertIn("Cookies: 3 (1 set by JavaScript)", text)
        self.assertIn("set by JavaScript", text)
        self.assertIn("Nothing was clicked", text)


class MergeScriptsTest(unittest.TestCase):
    def test_script_in_blank_iframe_is_not_called_injected(self):
        scripts = si.merge_scripts([], [], [("https://ads.net/a.js", "about:blank")],
                                   {}, set(), "www.example.com")
        self.assertEqual(scripts[0].flags, ["iframe: about:blank"])


class JarCookiesTest(unittest.TestCase):
    def test_matches_set_cookie_headers_and_marks_the_rest_javascript(self):
        jar = [
            {"name": "sid", "value": "x", "domain": "www.example.com", "path": "/",
             "expires": -1, "httpOnly": True, "secure": True, "sameSite": "Lax"},
            {"name": "_ga", "value": "GA1", "domain": ".example.com", "path": "/",
             "expires": 2000000000, "httpOnly": False, "secure": False, "sameSite": "Lax"},
            {"name": "uid", "value": "9", "domain": ".adnet.io", "path": "/",
             "expires": 2000000000, "httpOnly": False, "secure": True, "sameSite": "None"},
        ]
        headers = [("sid=x; Path=/; HttpOnly; Secure", "https://www.example.com/", 200),
                   ("uid=9; Domain=adnet.io; Path=/; Secure; SameSite=None",
                    "https://px.adnet.io/p.gif", 200)]
        ga, sid, uid = si.jar_cookies(jar, headers, "www.example.com")
        self.assertEqual((ga.name, ga.source, ga.domain, ga.host_only), ("_ga", "javascript", "example.com", False))
        self.assertEqual(ga.expires, "2033-05-18T03:33:20+00:00")
        self.assertEqual((sid.source, sid.set_by, sid.host_only, sid.expires),
                         ("http", "https://www.example.com/", True, None))
        self.assertEqual((uid.source, uid.third_party, uid.set_by),
                         ("http", True, "https://px.adnet.io/p.gif"))


class CertErrorTest(unittest.TestCase):
    @unittest.skipUnless(sys.platform == "win32", "hint is Windows-only")
    def test_cert_failure_prints_windows_hint(self):
        def fail(url, timeout):
            raise urllib.error.URLError(ssl.SSLCertVerificationError("certificate verify failed"))
        with mock.patch.object(si, "inspect_page", fail), \
                contextlib.redirect_stderr(io.StringIO()) as err:
            self.assertEqual(si.main(["https://example.com"]), 1)
        self.assertIn("hint: Python only trusts root certificates", err.getvalue())


class ParseTest(unittest.TestCase):
    def test_domain_attribute_and_netscape_date(self):
        c = si.parse_set_cookie(
            "id=1; Domain=.Example.com; Expires=Wed, 21-Oct-2037 07:28:00 GMT; SameSite=none",
            "https://www.example.com/a/b", 200, "www.example.com")
        self.assertEqual((c.domain, c.host_only, c.same_site), ("example.com", False, "None"))
        self.assertEqual(c.expires, "2037-10-21T07:28:00+00:00")
        self.assertFalse(c.third_party)

    def test_third_party_cookie(self):
        c = si.parse_set_cookie("_ga=GA1.1; Domain=tracker.net", "https://t.tracker.net/",
                                200, "www.example.com")
        self.assertTrue(c.third_party)

    def test_max_age_beats_expires(self):
        c = si.parse_set_cookie("x=1; Max-Age=0; Expires=Wed, 21 Oct 2037 07:28:00 GMT",
                                "https://a.com/", 200, "a.com")
        self.assertTrue(c.deleted)

    def test_nameless_cookie(self):
        c = si.parse_set_cookie("justvalue", "https://a.com/", 200, "a.com")
        self.assertEqual((c.name, c.value), ("", "justvalue"))

    def test_site_of(self):
        self.assertEqual(si.site_of("www.bbc.co.uk"), "bbc.co.uk")
        self.assertEqual(si.site_of("a.b.example.com"), "example.com")
        self.assertEqual(si.site_of("127.0.0.1"), "127.0.0.1")
        self.assertEqual(si.site_of("localhost"), "localhost")


if __name__ == "__main__":
    unittest.main()
