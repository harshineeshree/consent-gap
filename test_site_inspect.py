"""Tests against a local HTTP server: python -m unittest -v"""

import contextlib
import gzip
import io
import json
import os
import ssl
import sys
import tempfile
import threading
import unittest
import urllib.error
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import consent
import dpdp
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


BANNER = """<div id="cookie-bar" style="position:fixed;bottom:0;left:0;right:0;padding:12px;background:#eee">
  <p>We use cookies and similar technologies to personalise ads and measure traffic.</p>
  <button>Accept all</button> <button>Reject all</button> <a href="#prefs">Manage preferences</a>
</div>"""

CONSENT_ROUTES = {
    "/c/banner": f"""<!doctype html><html><body><main><h1>News</h1><p>Article text.</p></main>{BANNER}
<script>
  document.cookie = "_ga=GA1.1.123.456; path=/; max-age=63072000";
  document.cookie = "_gid=GA1.1.789; path=/; max-age=86400";
  document.cookie = "OptanonConsent=isGpcEnabled=0; path=/; max-age=600";
  document.cookie = "prefs=compact; path=/";
</script></body></html>""",
    "/c/hidden": f"<!doctype html><html><body><div style='display:none'>{BANNER}</div></body></html>",
    "/c/footer": """<!doctype html><html><body><p>Article.</p><footer>
<p>Read about how we use cookies on this site and in our apps.</p>
<a href="/cookies">Cookie policy</a> <a href="/prefs">Manage cookies</a></footer></body></html>""",
    "/c/iframe": """<!doctype html><html><body><p>Article.</p>
<iframe src="/c/frame-banner" style="position:fixed;bottom:0;left:0;width:100%;height:150px;border:0">
</iframe></body></html>""",
    "/c/frame-banner": """<!doctype html><html><body>
<p>This site uses cookies to show you relevant ads.</p>
<button>I agree</button> <button>Settings</button></body></html>""",
    "/c/shadow": """<!doctype html><html><body><p>Article.</p><div id="host"></div><script>
const root = document.getElementById('host').attachShadow({mode: 'open'});
root.innerHTML = '<div style="position:fixed;top:0;left:0;right:0;background:#fff">' +
  '<p>We value your privacy. We use cookies to analyse our traffic.</p>' +
  '<button>Accept</button><button>Decline</button></div>';
</script></body></html>""",
    "/c/known": """<!doctype html><html><body><p>Article.</p>
<div id="CybotCookiebotDialog" style="position:fixed;bottom:0;left:0;right:0;height:80px;background:#fff">
<span>Diese Webseite verwendet Cookies</span></div></body></html>""",
    "/c/tcf": """<!doctype html><html><body><p>Article.</p>
<div id="onetrust-consent-sdk"><div id="onetrust-banner-sdk" style="display:none">
<p>We use cookies.</p><button>Accept</button></div></div>
<script>window.__tcfapi = (cmd, version, cb) =>
  cb({gdprApplies: false, eventStatus: 'tcloaded', cmpId: 28}, true);</script></body></html>""",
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
        elif self.path in CONSENT_ROUTES:
            self._send(200, [("Content-Type", "text/html; charset=utf-8")],
                       CONSENT_ROUTES[self.path].encode())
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
        self.assertIn("Banner: not checked; that needs --browser", text)
        self.assertIn("Tracking cookies set without consent: 0 of 4", text)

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


class ConsentScanTest(ServerMixin, unittest.TestCase):
    """Runs the banner check in a real Chromium against local pages."""

    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import Error, sync_playwright
        except ImportError:
            raise unittest.SkipTest("Playwright is not installed")
        cls.error = Error
        cls.start_server()
        cls.pw = sync_playwright().start()
        try:
            cls.browser = cls.pw.chromium.launch()
        except Error as err:
            cls.pw.stop()
            super().tearDownClass()
            raise unittest.SkipTest(f"Chromium unavailable: {err.message.splitlines()[0]}")

    @classmethod
    def tearDownClass(cls):
        cls.browser.close()
        cls.pw.stop()
        super().tearDownClass()

    def scan(self, path):
        page = self.browser.new_page()
        try:
            page.goto(self.base + path, wait_until="load")
            results, tcf = consent.scan_page(page, self.error)
            return consent.summarize(results, tcf, [f.url for f in page.frames])
        finally:
            page.close()

    def test_fixed_banner(self):
        check = self.scan("/c/banner")
        self.assertTrue(check.banner)
        self.assertEqual((check.frame, check.element, check.overlay), (None, "div#cookie-bar", True))
        self.assertEqual((check.accept, check.reject, check.settings),
                         (["Accept all"], ["Reject all"], ["Manage preferences"]))
        self.assertTrue(check.text.startswith("We use cookies"))

    def test_hidden_banner_is_not_shown(self):
        self.assertFalse(self.scan("/c/hidden").banner)

    def test_footer_cookie_links_are_not_a_banner(self):
        self.assertFalse(self.scan("/c/footer").banner)

    def test_banner_in_iframe(self):
        check = self.scan("/c/iframe")
        self.assertTrue(check.banner)
        self.assertEqual((check.frame, check.element), (self.base + "/c/frame-banner", "body"))
        self.assertEqual((check.accept, check.reject, check.settings), (["I agree"], [], ["Settings"]))

    def test_banner_in_shadow_root(self):
        check = self.scan("/c/shadow")
        self.assertTrue(check.banner)
        self.assertEqual((check.accept, check.reject), (["Accept"], ["Decline"]))

    def test_known_consent_manager_markup(self):
        check = self.scan("/c/known")
        self.assertTrue(check.banner)
        self.assertEqual((check.cmp, check.element, check.accept),
                         ("Cookiebot", "div#CybotCookiebotDialog", []))

    def test_tcf_state_and_hidden_consent_manager(self):
        check = self.scan("/c/tcf")
        self.assertFalse(check.banner)
        self.assertEqual(check.cmp, "OneTrust")
        self.assertEqual(check.tcf, {"responded": True, "gdprApplies": False,
                                     "eventStatus": "tcloaded", "cmpId": 28})


class ConsentEndToEndTest(ServerMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.start_server()
        try:
            cls.report = si.inspect_page_browser(cls.base + "/c/banner", settle=5)
        except si.BrowserError as err:
            super().tearDownClass()
            raise unittest.SkipTest(f"browser mode unavailable: {err}")

    def test_tracking_cookies_flagged(self):
        cookies = {c.name: c for c in self.report.cookies}
        ga = cookies["_ga"]
        self.assertEqual((ga.category, ga.vendor, ga.tracking_without_consent),
                         ("analytics", "Google Analytics", True))
        self.assertTrue(cookies["_gid"].tracking_without_consent)
        optanon = cookies["OptanonConsent"]
        self.assertEqual((optanon.category, optanon.tracking), ("functional", False))
        self.assertIsNone(cookies["prefs"].category)
        self.assertTrue(self.report.consent.banner)
        self.assertEqual(self.report.consent.tracking_without_consent, 2)

    def test_cli_text(self):
        with mock.patch.object(si, "inspect_page_browser", return_value=self.report), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(si.main(["--browser", self.base + "/c/banner"]), 0)
        text = out.getvalue()
        self.assertIn("Cookies: 4 (4 set by JavaScript, 2 tracking)", text)
        self.assertIn("[TRACKING: analytics (Google Analytics), set without consent]", text)
        self.assertIn("[functional (OneTrust)]", text)
        self.assertIn("Banner: shown, in the page itself as an overlay", text)
        self.assertIn('buttons: accept "Accept all"; reject "Reject all"; settings "Manage preferences"', text)
        self.assertIn("Tracking cookies set without consent: 2 of 4", text)
        self.assertIn("Not classified: 1 (0 third-party)", text)

    def test_cli_json(self):
        with mock.patch.object(si, "inspect_page_browser", return_value=self.report), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            si.main(["--browser", "--json", self.base + "/c/banner"])
        data = json.loads(out.getvalue())
        self.assertTrue(data["consent"]["banner"])
        self.assertEqual(data["consent"]["tracking_without_consent"], 2)
        self.assertEqual(sorted(c["name"] for c in data["cookies"] if c["tracking_without_consent"]),
                         ["_ga", "_gid"])

    def test_dpdp_report_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.md")
            with mock.patch.object(si, "inspect_page_browser", return_value=self.report) as browser, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(si.main(["--dpdp", path, self.base + "/c/banner"]), 0)
            browser.assert_called_once()  # --dpdp turns on browser mode by itself
            with open(path, encoding="utf-8") as f:
                text = f.read()
        self.assertIn("1 failed, 2 passed, 5 to check by hand", out.getvalue())
        self.assertIn("# DPDP consent report: 127.0.0.1", text)
        self.assertIn("| 1 | No tracking before consent | s.4(1), s.6(1) | **FAIL** |", text)
        self.assertIn("| 2 | Notice shown before tracking starts | s.5(1), Rule 3 | **PASS** |", text)
        self.assertIn("| 3 | Visitors can refuse as easily as accept | s.6(1), s.6(4) | **PASS** |", text)
        self.assertIn("A consent banner does appear, but the tracking has already started by then.", text)
        self.assertIn("₹50 crore", text)

    def test_dpdp_and_json_cannot_combine(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            si.main(["--dpdp", "-", "--json", self.base + "/c/banner"])


def make_cookie(name, domain="www.example.com", third_party=False):
    return si._classified(si.Cookie(
        name=name, value="1", domain=domain, host_only=True, path="/", expires=None,
        deleted=False, secure=False, http_only=False, same_site=None, partitioned=False,
        third_party=third_party, set_by=None, status=None, source="javascript"))


def make_report(cookies, check=None, mode="browser"):
    return si.Report("https://example.com", "https://www.example.com/", 200, "text/html", False,
                     [si.Hop("https://www.example.com/", 200, [])], [], cookies, mode, check)


def banner(accept=(), reject=(), text="We use cookies to measure traffic and show ads."):
    return consent.ConsentCheck(True, None, None, "div#cookies", text, list(accept), list(reject),
                                ["Settings"], True, None)


class DpdpTest(unittest.TestCase):
    def results(self, report):
        return [f.result for f in dpdp.check(report)]

    def markdown(self, report):
        from datetime import datetime, timezone
        return dpdp.render(report, dpdp.check(report), datetime(2026, 12, 19, tzinfo=timezone.utc))

    def test_tracking_with_no_banner_because_gdpr_does_not_apply(self):
        check = consent.ConsentCheck(False, "Sourcepoint", None, None, None,
                                     tcf={"responded": True, "gdprApplies": False,
                                          "eventStatus": "tcloaded", "cmpId": 6})
        report = make_report([make_cookie("_ga"), make_cookie("IDE", "doubleclick.net", True),
                              make_cookie("uuid2", "adnxs.com", True), make_cookie("prefs")], check)
        self.assertEqual(self.results(report), [dpdp.FAIL] * 3 + [dpdp.MANUAL] * 5)
        text = self.markdown(report)
        self.assertIn("www.example.com starts tracking visitors before asking for their consent", text)
        self.assertIn("3 tracking cookies from 3 companies (Google Analytics, "
                      "DoubleClick/Google Marketing and Xandr) without", text)
        self.assertIn("- 2 belong to third parties; 3 were set by scripts on the page.", text)
        self.assertIn("decided that GDPR does not apply to this visitor", text)
        self.assertIn("- Configure the consent tool to ask visitors in India too", text)
        self.assertIn("**Automated checks: 3 failed, 0 passed. 5 need a person to check.**", text)
        self.assertIn("## Appendix A: tracking cookies set before consent", text)
        self.assertIn("| `IDE` |", text)
        self.assertIn("## Appendix B: cookies not in the cookie lists", text)

    def test_banner_without_reject(self):
        report = make_report([make_cookie("prefs")], banner(accept=["Consent and continue"]))
        self.assertEqual(self.results(report)[:3], [dpdp.PASS, dpdp.PASS, dpdp.FAIL])
        self.assertIn('www.example.com set no known tracking cookies on first load and shows a consent '
                      'banner, but the banner offers "Consent and continue" with no way to refuse',
                      self.markdown(report))

    def test_everything_automated_passes(self):
        report = make_report([make_cookie("OptanonConsent")], banner(["Accept"], ["Reject all"]))
        self.assertEqual(self.results(report)[:3], [dpdp.PASS] * 3)
        self.assertIn("It passed every automated check.", self.markdown(report))

    def test_unidentified_third_party_cookies_need_a_person(self):
        report = make_report([make_cookie("zz", "unknown-ads.example", True)],
                             consent.ConsentCheck(False, None, None, None, None))
        self.assertEqual(self.results(report)[:3], [dpdp.MANUAL] * 3)

    def test_no_banner_and_no_tracking(self):
        report = make_report([make_cookie("prefs")], consent.ConsentCheck(False, None, None, None, None))
        self.assertEqual(self.results(report)[:3], [dpdp.PASS, dpdp.PASS, dpdp.NOT_APPLICABLE])

    def test_static_scan_cannot_judge_the_banner(self):
        report = make_report([make_cookie("_ga")], None, mode="static")
        self.assertEqual(self.results(report)[:3], [dpdp.FAIL, dpdp.MANUAL, dpdp.MANUAL])

    def test_page_text_is_escaped(self):
        report = make_report([make_cookie("a|b")],
                             banner(["Accept"], ["Reject"], text="<script>x()</script> | *cookies*"))
        text = self.markdown(report)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;x()&lt;/script&gt; \\| \\*cookies\\*", text)
        self.assertIn("| `a\\|b` |", text)


class ClassifyTest(unittest.TestCase):
    def test_known_names(self):
        self.assertEqual(consent.classify_cookie("_ga", "example.com"), ("analytics", "Google Analytics"))
        self.assertEqual(consent.classify_cookie("_ga_ABC123", "example.com")[0], "analytics")
        self.assertEqual(consent.classify_cookie("IDE", "doubleclick.net")[0], "marketing")
        self.assertEqual(consent.classify_cookie("OptanonConsent", "example.com"), ("functional", "OneTrust"))

    def test_generic_names_count_only_on_the_vendors_domain(self):
        self.assertEqual(consent.classify_cookie("fr", "example.fr"), (None, None))
        self.assertEqual(consent.classify_cookie("fr", "facebook.com")[0], "marketing")
        self.assertEqual(consent.classify_cookie("uid", "example.com"), (None, None))

    def test_distinctive_name_counts_on_any_domain(self):
        self.assertEqual(consent.classify_cookie("_fbp", "example.com"), ("marketing", "Facebook"))

    def test_tracker_domain_fallback(self):
        self.assertEqual(consent.classify_cookie("zzq", "ib.adnxs.com"), ("marketing", "Xandr"))

    def test_additions_override_the_database(self):
        self.assertEqual(consent.classify_cookie("_hjSessionUser_123", "example.com"), ("analytics", "Hotjar"))
        self.assertEqual(consent.classify_cookie("cto_bundle", "example.com"), ("marketing", "Criteo"))

    def test_short_prefixes_are_ignored(self):
        self.assertEqual(consent.classify_cookie("_session", "example.com"), (None, None))
        self.assertEqual(consent.classify_cookie("captcha_ok", "example.com"), (None, None))

    def test_deleting_a_tracking_cookie_is_not_flagged(self):
        c = si.parse_set_cookie("_ga=; Max-Age=0; Path=/", "https://example.com/", 200, "example.com")
        self.assertTrue(c.tracking)
        self.assertFalse(c.tracking_without_consent)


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
