"""Tests against a local HTTP server: python -m unittest -v"""

import asyncio
import contextlib
import functools
import gzip
import io
import json
import os
import re
import ssl
import sys
import tempfile
import threading
import unittest
import urllib.error
from html.parser import HTMLParser
from http.server import BaseHTTPRequestHandler, SimpleHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

import consent
import demo_web
import dpdp
import html_report
import policy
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


FILLER = ("<p>" + "Our shop sells books, music and films to readers across the country, with "
          "delivery in two days and returns accepted for thirty days after purchase. " * 4 + "</p>")
HOME_BANNER = """<div id="cookie-bar" style="position:fixed;bottom:0;left:0;right:0;background:#eee">
  <p>We use cookies to measure traffic.</p>
  <button>Accept</button> <button>Reject</button> <button>Manage cookies</button></div>"""

POLICY_ROUTES = {  # path -> (extra headers, body)
    # A home page whose privacy link leads to a short summary page, then to the full policy.
    "/p/home": ([], f"""<!doctype html><html><body><main><h1>Shop</h1>{FILLER}</main>{HOME_BANNER}
<footer><a href="/p/finance/loans/privacy-policy">Shop Finance Privacy Policy</a>
<a href="/p/privacy">Privacy Policy</a> <a href="/p/privacy-settings">Privacy settings</a>
<a href="#" onclick="return false">Cookie settings</a></footer></body></html>"""),
    "/p/privacy": ([], """<!doctype html><html lang="en"><body><h1>Privacy at Shop</h1>
<p>We care about your privacy.</p><a href="/p/full">Read our full privacy policy</a></body></html>"""),
    "/p/full": ([("Set-Cookie", "policy_seen=1; Path=/")], f"""<!doctype html><html lang="en">
<head><link rel="alternate" hreflang="hi" href="/p/full-hi"></head><body><h1>Privacy Policy</h1>
<p>We collect your name, email address and device identifiers when you use the site.</p>
<p>We use your personal data for the purposes of running your account and, with your consent,
measuring traffic.</p>
<details><summary>Your choices</summary><p>You can withdraw your consent at any time from the
Cookie settings link at the bottom of every page.</p></details>
<p>If you have a grievance, contact our Grievance Officer at grievance@shop.example.</p>
<p>If we do not resolve it, you may complain to the Data Protection Board of India.</p>
<p>We do not knowingly process data of children under 18 without verifiable consent of a parent
or guardian.</p>{FILLER}</body></html>"""),
    "/p/finance/loans/privacy-policy": ([], "<html lang='en'><body>Finance policy</body></html>"),
    # A GDPR-style policy behind a banner with no reject button and no settings link.
    "/p/gdpr-home": ([], f"""<!doctype html><html><body><main>{FILLER}</main>
<div style="position:fixed;bottom:0;left:0;right:0;background:#eee"><p>We use cookies to
personalise content and measure our traffic.</p><button>Accept and continue</button></div>
<footer><a href="/p/gdpr">Privacy notice</a></footer></body></html>"""),
    "/p/gdpr": ([], f"""<!doctype html><html lang="en-GB"><body><h1>Privacy notice</h1>
<p>We collect information about you when you register, and use it for the purposes below.</p>
<p>You have the right to lodge a complaint with the Information Commissioner's Office or the
European Data Protection Board.</p><p>You can opt out of marketing emails at any time.</p>
<p>Questions? Email <a href="mailto:privacy@shop.example">privacy@shop.example</a>.</p>
<p>Our services are not intended for children under 13.</p>{FILLER}</body></html>"""),
    "/p/bot-home": ([], f"""<!doctype html><html><head><link rel="privacy-policy" href="/p/bot">
</head><body>{FILLER}</body></html>"""),
    "/p/bot": ([], "<html><body>Please complete the CAPTCHA to continue.</body></html>"),
    "/p/de-home": ([], f"""<!doctype html><html><body>{FILLER}
<footer><a href="/p/de">Datenschutz</a> <a href="#">Datenschutz-Einstellungen</a></footer></body></html>"""),
    "/p/de": ([], "<!doctype html><html lang='de'><body><h1>Datenschutzerkl\u00e4rung</h1><p>"
                  + "Wir verarbeiten Ihre personenbezogenen Daten nur mit Ihrer Einwilligung. " * 30
                  + "</p></body></html>"),
    "/p/empty-home": ([], "<!doctype html><html><body><div id='app'></div></body></html>"),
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
        elif self.path in POLICY_ROUTES:
            headers, body = POLICY_ROUTES[self.path]
            self._send(200, [("Content-Type", "text/html; charset=utf-8"), *headers], body.encode())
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
        self.assertEqual((ga.category, ga.tracking_without_consent), ("analytics", True))
        self.assertTrue(ga.vendor)  # the vendor names themselves are checked in ClassifyTest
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
        self.assertRegex(text, r"\[TRACKING: analytics \([^)]+\), set without consent\]")
        self.assertRegex(text, r"\[functional \([^)]+\)\]")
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
        self.assertIn("1 automated flag, 2 passed, 5 need a person to look.", out.getvalue())
        self.assertIn("# DPDP consent report for one page", text)
        self.assertNotIn("127.0.0.1", text.splitlines()[0])  # the heading talks about one page
        self.assertIn("| 1 | No tracking before consent | s.4(1), s.6(1) | **FAIL** |", text)
        self.assertIn("| 2 | Notice shown before tracking starts | s.5(1), Rule 3 | **PASS** |", text)
        self.assertIn("| 3 | Visitors can refuse as easily as accept | s.6(1), s.6(4) | **PASS** |", text)
        self.assertIn("Your consent banner does appear, but the tracking has already started by then.", text)
        self.assertIn("**Your page has 1 automated flag, and 5 checks need a person to look.** 2 checks "
                      "passed. This covers one page, scanned once.", text)
        self.assertIn("> **One page, one run.** This report covers only the page scanned, loaded once.", text)
        self.assertIn("₹50 crore", text)

    def test_html_report_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "report.html")
            with mock.patch.object(si, "inspect_page_browser", return_value=self.report) as browser, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                self.assertEqual(si.main(["--report", path, self.base + "/c/banner"]), 0)
            browser.assert_called_once()  # --report turns on browser mode by itself
            with open(path, encoding="utf-8") as f:
                page = f.read()
        self.assertEqual(out.getvalue().strip(),
                         f"HTML report written to {path}: 1 automated flag, 2 passed, 5 need a person to look.")
        self.assertTrue(page.startswith("<!doctype html>"))
        self.assertIn('>Your page has <span class="flags">1 automated flag</span></h1>', page)
        self.assertIn("5 checks need a person to look. 2 checks passed.", page)

    def test_html_and_markdown_reports_together(self):
        with tempfile.TemporaryDirectory() as tmp:
            md, page = os.path.join(tmp, "r.md"), os.path.join(tmp, "r.html")
            with mock.patch.object(si, "inspect_page_browser", return_value=self.report) as browser, \
                    contextlib.redirect_stdout(io.StringIO()) as out:
                si.main(["--report", page, "--dpdp", md, self.base + "/c/banner"])
            browser.assert_called_once()
            self.assertTrue(os.path.exists(md) and os.path.exists(page))
        self.assertIn("HTML report written to", out.getvalue())
        self.assertIn("DPDP report written to", out.getvalue())

    def test_report_and_json_cannot_combine(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            si.main(["--report", "r.html", "--json", self.base + "/c/banner"])

    def test_dpdp_and_json_cannot_combine(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            si.main(["--dpdp", "-", "--json", self.base + "/c/banner"])


class PolicyBrowserTest(ServerMixin, unittest.TestCase):
    """Finds, opens and reads privacy policies in a real Chromium."""

    @classmethod
    def setUpClass(cls):
        cls.start_server()
        try:
            cls.home = si.inspect_page_browser(cls.base + "/p/home", settle=3)
        except si.BrowserError as err:
            super().tearDownClass()
            raise unittest.SkipTest(f"browser mode unavailable: {err}")

    def scan(self, path):
        return si.inspect_page_browser(self.base + path, settle=3)

    def test_follows_summary_page_to_full_policy(self):
        p = self.home.policy
        self.assertEqual((p.found, p.read), (True, True))
        self.assertEqual(p.link_text, "Privacy Policy")  # not the finance one, not settings
        self.assertEqual((p.url, p.followed), (self.base + "/p/full", True))
        self.assertEqual(p.settings_control, "Privacy settings")  # "Manage cookies" is in the banner
        self.assertTrue(all(p.topics[k] for k in policy.NOTICE_TOPICS), p.topics)
        self.assertIn("withdraw your consent", p.topics["withdraw"])  # read from a closed <details>
        self.assertEqual((p.languages, p.child_ages, p.emails),
                         (["English", "Hindi"], [18], ["grievance@shop.example"]))

    def test_policy_cookies_are_not_counted_for_the_page(self):
        self.assertNotIn("policy_seen", [c.name for c in self.home.cookies])

    def test_complete_policy_in_the_dpdp_report(self):
        results = [f.result for f in dpdp.check(self.home)]
        self.assertEqual(results, [dpdp.PASS, dpdp.PASS, dpdp.PASS, dpdp.PASS, dpdp.PASS,
                                   dpdp.MANUAL, dpdp.PASS, dpdp.MANUAL])

    def test_gdpr_policy(self):
        report = self.scan("/p/gdpr-home")
        p = report.policy
        self.assertEqual([k for k in policy.NOTICE_TOPICS if not p.topics[k]],
                         ["withdraw", "grievance", "board"])
        self.assertEqual(p.regulators, ["the UK Information Commissioner's Office",
                                        "the European Data Protection Board"])
        self.assertEqual((p.child_ages, p.emails, p.settings_control, p.followed),
                         ([13], ["privacy@shop.example"], None, False))
        findings = dpdp.check(report)
        self.assertEqual([f.result for f in findings][3:],
                         [dpdp.FAIL, dpdp.MANUAL, dpdp.FAIL, dpdp.FAIL, dpdp.MANUAL])
        self.assertEqual(findings[3].outcome,
                         "your policy lacks: withdrawal, grievance route, Data Protection Board")
        self.assertEqual(findings[6].outcome, "your policy lacks: grievance route")
        text = dpdp.render(report, findings, si.datetime(2026, 12, 19, tzinfo=si.timezone.utc))
        self.assertIn("Your privacy policy does not say how to withdraw consent, how to raise a grievance "
                      "with you or how to complain to the Data Protection Board. Once visitors accept, "
                      "your page offers no lasting link to change that choice", text)
        self.assertIn("Your policy explains opting out, for example", text)
        self.assertIn("For complaints your policy names", text)
        self.assertIn("but not India's Data Protection Board", text)
        self.assertIn("your policy uses age 13, DPDP uses 18", text)

    def test_bot_check_is_not_read_as_a_policy(self):
        p = self.scan("/p/bot-home").policy
        self.assertEqual((p.found, p.read, p.link_url), (True, False, self.base + "/p/bot"))
        self.assertIn("bot check", p.problem)

    def test_policy_in_another_language(self):
        report = self.scan("/p/de-home")
        p = report.policy
        self.assertEqual((p.read, p.english, p.lang, p.settings_control),
                         (True, False, "de", "Datenschutz-Einstellungen"))
        self.assertEqual([f.result for f in dpdp.check(report)][3:7],
                         [dpdp.MANUAL, dpdp.FAIL, dpdp.MANUAL, dpdp.MANUAL])

    def test_empty_page(self):
        report = self.scan("/p/empty-home")
        self.assertEqual(report.page_words, 0)
        self.assertFalse(report.policy.found)
        self.assertIn("almost no content", report.policy.problem)
        self.assertEqual([f.result for f in dpdp.check(report)], [dpdp.MANUAL] * 8)
        text = dpdp.render(report, dpdp.check(report), si.datetime(2026, 12, 19, tzinfo=si.timezone.utc))
        self.assertIn("Your page showed the scanner only 0 words of text", text)
        self.assertNotIn("No automated check flagged anything", text)

    def test_cli_text_and_switch(self):
        with mock.patch.object(si, "inspect_page_browser", return_value=self.home), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            si.main(["--browser", self.base + "/p/home"])
        text = out.getvalue()
        self.assertIn(f'Policy link: "Privacy Policy" -> {self.base}/p/privacy', text)
        self.assertIn("Languages: English, Hindi", text)
        self.assertIn('Settings link outside the banner: "Privacy settings"', text)
        with mock.patch.object(si, "inspect_page_browser", return_value=self.home) as browser, \
                contextlib.redirect_stdout(io.StringIO()):
            si.main(["--browser", "--no-policy", self.base + "/p/home"])
        self.assertIs(browser.call_args.args[3], False)


class PolicyTextTest(unittest.TestCase):
    def topics(self, text):
        return policy.analyze(text)["topics"]

    def test_european_board_is_not_indias(self):
        self.assertIsNone(self.topics("You may complain to the European Data Protection Board.")["board"])
        self.assertIsNotNone(self.topics("You may complain to the Data Protection Board of India.")["board"])

    def test_grievance_needs_the_site_not_a_regulator(self):
        self.assertIsNone(self.topics("You can lodge a complaint with the ICO.")["grievance"])
        self.assertIsNone(self.topics("We use your data to handle complaints.")["grievance"])
        self.assertIsNotNone(self.topics("If you wish to raise a concern, please contact the DPO.")["grievance"])

    def test_child_ages(self):
        self.assertEqual(policy.analyze("We do not knowingly collect data from children under 13. "
                                        "Users in the EU must be 16 years old.")["child_ages"], [13])
        self.assertEqual(policy.analyze("Minors under the age of 18 need a parent's consent.")["child_ages"], [18])

    def test_languages(self):
        self.assertEqual(policy.languages("en-IN", ["hi"], ["தமிழ்", "Deutsch"]), ["English", "Hindi", "Tamil"])
        self.assertEqual(policy.languages("de", [], []), [])

    def test_english_detection(self):
        self.assertTrue(policy.is_english("", "We collect your data and use it for the purposes of the site."))
        self.assertFalse(policy.is_english("", "Wir verarbeiten Ihre Daten nur mit Ihrer Einwilligung."))
        self.assertFalse(policy.is_english("fr", "The text"))

    def test_link_choice(self):
        links = [{"href": "https://a.example/finance/loans/privacy-policy", "text": "A Finance Privacy Policy",
                  "footer": True},
                 {"href": "https://a.example/privacy-policy", "text": "Privacy Policy", "footer": True},
                 {"href": "https://a.example/choices", "text": "Your Privacy Choices", "footer": True}]
        self.assertEqual(policy.find_link(links, None, "https://a.example/")["href"],
                         "https://a.example/privacy-policy")
        self.assertEqual(policy.find_link(links, "https://a.example/legal", "https://a.example/")["href"],
                         "https://a.example/legal")
        self.assertIsNone(policy.find_link(links[2:], None, "https://a.example/"))

    def test_settings_control_outside_banner_only(self):
        self.assertIsNone(policy.find_settings_control([{"text": "Manage cookies", "inBanner": True}]))
        self.assertEqual(policy.find_settings_control([{"text": "Cookie settings", "inBanner": False}]),
                         "Cookie settings")


def make_cookie(name, domain="www.example.com", third_party=False):
    return si._classified(si.Cookie(
        name=name, value="1", domain=domain, host_only=True, path="/", expires=None,
        deleted=False, secure=False, http_only=False, same_site=None, partitioned=False,
        third_party=third_party, set_by=None, status=None, source="javascript"))


def tracker(name, vendor, category="analytics", domain="www.example.com", third_party=False):
    """A tracking cookie from a made-up vendor, so report tests name no real company."""
    cookie = make_cookie(name, domain, third_party)
    cookie.category, cookie.vendor = category, vendor
    cookie.tracking = cookie.tracking_without_consent = True
    return cookie


def gdpr_check():
    return consent.ConsentCheck(False, "Example CMP", None, None, None,
                                tcf={"responded": True, "gdprApplies": False,
                                     "eventStatus": "tcloaded", "cmpId": 6})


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
        report = make_report([tracker("_xa", "Example Analytics"),
                              tracker("xid", "Example Ads", "marketing", "ads.example", True),
                              tracker("xuid", "Example Exchange", "marketing", "exchange.example", True),
                              make_cookie("prefs")], gdpr_check())
        self.assertEqual(self.results(report), [dpdp.FAIL] * 3 + [dpdp.MANUAL] * 5)
        text = self.markdown(report)
        self.assertIn("# DPDP consent report for one page", text)
        self.assertIn("Your page starts tracking visitors before asking for their consent. As soon as "
                      "it loaded, it set 3 tracking cookies from 3 companies (Example Analytics, "
                      "Example Ads and Example Exchange) without anything being clicked.", text)
        self.assertIn("- 2 belong to third parties; 3 were set by scripts on your page.", text)
        self.assertIn("Your consent tool (Example CMP) decided that GDPR does not apply to this visitor", text)
        self.assertIn("- Set your consent tool to ask visitors in India too", text)
        self.assertIn("**Your page has 3 automated flags, and 5 checks need a person to look.** "
                      "This covers one page, scanned once.", text)
        self.assertNotIn("www.example.com starts", text)
        self.assertIn("## Appendix A: tracking cookies set before consent", text)
        self.assertIn("| `xid` |", text)
        self.assertIn("## Appendix B: cookies not in the cookie lists", text)

    def test_banner_without_reject(self):
        report = make_report([make_cookie("prefs")], banner(accept=["Consent and continue"]))
        self.assertEqual(self.results(report)[:3], [dpdp.PASS, dpdp.PASS, dpdp.FAIL])
        self.assertIn('Your page set no known tracking cookies on first load and shows a consent '
                      'banner, but the banner offers "Consent and continue" with no way to refuse',
                      self.markdown(report))

    def test_everything_automated_passes(self):
        report = make_report([make_cookie("prefs")], banner(["Accept"], ["Reject all"]))
        self.assertEqual(self.results(report)[:3], [dpdp.PASS] * 3)
        text = self.markdown(report)
        self.assertIn("No automated check flagged anything.", text)
        self.assertIn("**Your page has no automated flags, and 5 checks need a person to look.** "
                      "3 checks passed. This covers one page, scanned once.", text)

    def test_unidentified_third_party_cookies_need_a_person(self):
        report = make_report([make_cookie("zz", "unknown-ads.example", True)],
                             consent.ConsentCheck(False, None, None, None, None))
        self.assertEqual(self.results(report)[:3], [dpdp.MANUAL] * 3)

    def test_no_banner_and_no_tracking(self):
        report = make_report([make_cookie("prefs")], consent.ConsentCheck(False, None, None, None, None))
        self.assertEqual(self.results(report)[:3], [dpdp.PASS, dpdp.PASS, dpdp.NOT_APPLICABLE])

    def test_static_scan_cannot_judge_the_banner(self):
        report = make_report([tracker("_xa", "Example Analytics")], None, mode="static")
        self.assertEqual(self.results(report)[:3], [dpdp.FAIL, dpdp.MANUAL, dpdp.MANUAL])

    def test_policy_not_found_or_unreadable(self):
        report = make_report([make_cookie("prefs")], banner(["Accept"], ["Reject"]))
        report.policy = policy.PolicyCheck(False)
        findings = dpdp.check(report)
        self.assertEqual(findings[3].outcome, "no privacy policy link found on your page")
        self.assertIn("No link to a privacy policy was found on your page", self.markdown(report))
        report.policy = policy.PolicyCheck(True, "Privacy", "https://www.example.com/privacy.pdf",
                                           problem="it is a PDF, which this check does not read")
        findings = dpdp.check(report)
        self.assertEqual([f.result for f in findings][3:], [dpdp.MANUAL] * 5)
        self.assertIn("it is a PDF", findings[3].evidence[0])

    def test_policy_text_is_escaped(self):
        report = make_report([make_cookie("prefs")], banner(["Accept"], ["Reject"]))
        report.policy = policy.PolicyCheck(True, "<b>Privacy</b>", "https://www.example.com/p",
                                           url="https://www.example.com/p", read=True, words=900,
                                           english=True,
                                           topics={"data": "We collect *everything* | <img src=x>"})
        text = self.markdown(report)
        self.assertNotIn("<img", text)
        self.assertIn("We collect \\*everything\\* \\| &lt;img src=x&gt;", text)
        self.assertIn('"&lt;b&gt;Privacy&lt;/b&gt;"', text)

    def test_page_text_is_escaped(self):
        report = make_report([make_cookie("a|b")],
                             banner(["Accept"], ["Reject"], text="<script>x()</script> | *cookies*"))
        text = self.markdown(report)
        self.assertNotIn("<script>", text)
        self.assertIn("&lt;script&gt;x()&lt;/script&gt; \\| \\*cookies\\*", text)
        self.assertIn("| `a\\|b` |", text)


class TagBalance(HTMLParser):
    VOID = {"meta", "link", "br", "img", "hr", "input"}

    def __init__(self):
        super().__init__()
        self.stack, self.errors = [], []

    def handle_starttag(self, tag, attrs):
        if tag not in self.VOID:
            self.stack.append(tag)

    def handle_endtag(self, tag):
        if not self.stack or self.stack.pop() != tag:
            self.errors.append(tag)


class HtmlReportTest(unittest.TestCase):
    def page(self, report):
        return html_report.render(report, dpdp.check(report),
                                  si.datetime(2026, 12, 3, 9, 5, tzinfo=si.timezone.utc))

    def gdpr_report(self):
        return make_report([tracker("_xa", "Example Analytics"),
                            tracker("xid", "Example Ads", "marketing", "ads.example", True),
                            make_cookie("prefs")], gdpr_check())

    def test_inline_markdown(self):
        self.assertEqual(html_report.inline("**not found**, `a\\|b<c>`, \\*x\\* and &lt;b&gt; & co"),
                         "<strong>not found</strong>, <code>a|b&lt;c&gt;</code>, *x* and "
                         "&lt;b&gt; &amp; co")

    def test_failing_site(self):
        page = self.page(self.gdpr_report())
        self.assertIn('<h1 class="verdict is-fail">Your page has <span class="flags">3 automated flags</span></h1>',
                      page)
        self.assertIn('<p class="lede">5 checks need a person to look.</p>', page)
        self.assertIn("DPDP consent report for one page: <code>https://www.example.com/</code>", page)
        self.assertIn("This covers that one page, scanned once on 3 December 2026 at 09:05 UTC.", page)
        self.assertIn('<p class="scope-note"><strong>One page, one run.</strong>', page)
        self.assertNotIn("Not ready", page)
        self.assertEqual(page.count('<article class="check '), 8)
        self.assertEqual(page.count('<li class="cell is-fail">'), 3)
        self.assertIn("decided that GDPR does not apply to this visitor", page)
        self.assertIn("<li>Set your consent tool to ask visitors in India too", page)
        self.assertIn("Tracking cookies set before any choice (2)", page)
        self.assertIn("up to ₹50 crore", page)

    def test_editorial_layout(self):
        page = self.page(self.gdpr_report())
        top = page.split("<body>", 1)[1]
        order = ['<p class="paper">Consent Gap</p>', '<h1 class="verdict', 'class="scope-note"',
                 '<nav class="strip"', '<div class="body has-fixes">', 'id="summary-title"',
                 'id="fixes-title"', '<section class="context"', '<section class="checks"', "<footer>"]
        self.assertEqual([top.index(part) for part in order], sorted(top.index(part) for part in order))
        band = page.split('<section class="context"', 1)[1].split("</section>", 1)[0]
        self.assertEqual(re.findall(r"<dt>([^<]+)</dt>", band),
                         ["When this applies", "Penalties", "Not legal advice"])
        self.assertIn('<ol style="--rows: 4">', page)
        for symbol in ("✓", "✕"):
            self.assertNotIn(symbol, page)
        calm = make_report([make_cookie("prefs")], banner(["Accept"], ["Reject all"]))
        calm_page = self.page(calm)
        self.assertIn(">Your page has no automated flags</h1>", calm_page)
        self.assertNotIn('class="flags"', calm_page)
        self.assertIn('<div class="body">', calm_page)  # no fixes, so one column

    def test_verdict_when_nothing_fails(self):
        report = make_report([make_cookie("prefs")], banner(["Accept"], ["Reject all"]))
        self.assertEqual(html_report.verdict(report, dpdp.check(report)),
                         ("hand", "Your page has no automated flags",
                          "5 checks need a person to look. 3 checks passed."))

    def test_verdict_for_a_blank_page(self):
        report = make_report([], consent.ConsentCheck(False, None, None, None, None))
        report.page_words = 0
        self.assertEqual(html_report.verdict(report, dpdp.check(report))[:2],
                         ("blank", "Your page could not be checked"))

    def test_page_text_is_escaped(self):
        report = make_report([make_cookie("<img src=x onerror=alert(1)>")],
                             banner(["Accept"], ["Reject"], text="<script>alert(1)</script> & *x*"))
        report.policy = policy.PolicyCheck(True, "<b>Privacy</b>", "https://www.example.com/p",
                                           url="https://www.example.com/p?a=1&b=<2>", read=True,
                                           words=900, english=True, topics={"data": "<i>We</i> collect"})
        page = self.page(report)
        for raw in ("<script>alert", "<img", "<b>Privacy", "<i>We", "b=<2>"):
            self.assertNotIn(raw, page)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt; &amp; *x*", page)
        self.assertIn("<code>&lt;img src=x onerror=alert(1)&gt;</code>", page)

    def test_self_contained_and_well_formed(self):
        page = self.page(self.gdpr_report())
        for loads in ("<script", "<link", "<img", "src=", "@import", "url("):
            self.assertNotIn(loads, page)  # nothing fetched from the network
        balance = TagBalance()
        balance.feed(page)
        self.assertEqual((balance.errors, balance.stack), ([], []))


class NoRealNamesTest(unittest.TestCase):
    """The README and the report code never name a real company. The cookie-vendor reference
    data (data/ and consent.py's lists) and the tests that check it are the only exception."""
    NAMES = re.compile(r"\b(bbc|cnn|spiegel|le ?monde|flipkart|amazon|airtel|swiggy|zomato|ndtv|myntra|"
                       r"nykaa|makemytrip|google|facebook|microsoft|onetrust|sourcepoint|cookiebot|"
                       r"didomi|usercentrics|quantcast|trustarc|xandr|doubleclick|chartbeat|criteo|"
                       r"hotjar)\b", re.I)

    def test_docs_and_report_code(self):
        here = os.path.dirname(os.path.abspath(__file__))
        for name in ("README.md", "site_inspect.py", "dpdp.py", "html_report.py", "policy.py",
                     "demo_web.py", "demo_site/index.html", "demo_site/privacy.html", "LICENSE"):
            with open(os.path.join(here, name), encoding="utf-8") as f:
                self.assertEqual(self.NAMES.findall(f.read()), [], name)


class FormParts(HTMLParser):
    def __init__(self):
        super().__init__()
        self.buttons, self.fields, self.frames = [], [], []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "button":
            self.buttons.append((attrs.get("name"), attrs.get("value"), attrs.get("aria-pressed")))
        elif tag in ("input", "textarea", "select") or "contenteditable" in attrs:
            self.fields.append(tag)
        elif tag == "iframe":
            self.frames.append(attrs.get("src"))


def form_parts(page):
    parts = FormParts()
    parts.feed(page)
    return parts


class DemoPageTest(unittest.TestCase):
    def test_three_fixed_buttons_and_nowhere_to_type(self):
        parts = form_parts(demo_web.home_page())
        self.assertEqual(parts.fields, [])
        self.assertEqual(parts.buttons, [("site", "example", "false"), ("site", "portfolio", "false"),
                                         ("site", "sample", "false")])
        self.assertEqual(parts.frames, [])

    def test_chosen_site_loads_its_report_underneath(self):
        page = demo_web.home_page("portfolio")
        parts = form_parts(page)
        self.assertIn(("site", "portfolio", "true"), parts.buttons)
        self.assertEqual(parts.frames, ["/report/portfolio"])
        self.assertIn("Scanning harshineeshree-portfolio.vercel.app.", page)
        balance = TagBalance()
        balance.feed(page)
        self.assertEqual((balance.errors, balance.stack), ([], []))

    def test_only_the_three_sites_map_to_urls(self):
        self.assertEqual(demo_web.target("example", "https://demo.test/"), "https://example.com/")
        self.assertEqual(demo_web.target("portfolio", "https://demo.test/"),
                         "https://harshineeshree-portfolio.vercel.app")
        self.assertEqual(demo_web.target("sample", "https://demo.test/"), "https://demo.test/sample/")
        for other in ("https://evil.example/", "../example", ""):
            with self.assertRaises(KeyError):
                demo_web.target(other, "https://demo.test/")

    def test_ownership_note_in_every_footer_and_the_readme(self):
        note = "If you scan a site you don't own, that report is yours, not this project's."
        self.assertEqual(demo_web.OWNERSHIP_NOTE, note)
        for page in (demo_web.home_page(), demo_web.home_page("sample"),
                     demo_web.message_page("Not found", "There is nothing at this address.")):
            footer = page.split("<footer>", 1)[1].split("</footer>", 1)[0]
            self.assertIn(f"<p>{note}</p>", footer)
        for page in (demo_web.home_page(), demo_web.home_page("sample")):
            self.assertEqual(page.count(note), 2)  # the picker card and the footer
            card = page.split('<div class="card picker">', 1)[1].split("</div>", 1)[0]
            self.assertIn(f'<p class="owner-note">{note}</p>', card)
            self.assertLess(card.index('class="note"'), card.index('class="owner-note"'))
            self.assertLess(card.index('class="owner-note"'), card.index('class="licence-note"'))
            self.assertIn('<a href="https://github.com/harshineeshree/consent-gap/blob/main/LICENSE">'
                          "See the licence</a>.", card)
        here = os.path.dirname(os.path.abspath(__file__))
        with open(os.path.join(here, "README.md"), encoding="utf-8") as f:
            limits = f.read().split("## Limits", 1)[1].split("\n## ", 1)[0]
        self.assertIn(f"- {note}", limits)

    def test_cached_reports_expire(self):
        self.assertFalse(demo_web.fresh(None))
        self.assertTrue(demo_web.fresh({"at": 1000.0, "html": ""}, now=1000.0 + 60))
        self.assertFalse(demo_web.fresh({"at": 1000.0, "html": ""}, now=1000.0 + demo_web.KEEP_SECONDS))


try:
    from fastapi.testclient import TestClient
except ImportError:
    TestClient = None


@unittest.skipIf(TestClient is None, "fastapi is not installed")
class DemoAppTest(unittest.TestCase):
    def client(self, get_report):
        return TestClient(demo_web.build_app(get_report))

    def test_routes(self):
        calls = []

        async def get_report(site_id, base_url):
            calls.append((site_id, base_url))
            return "<!doctype html><p>report</p>"

        client = self.client(get_report)
        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        self.assertIn("script-src 'sha256-", home.headers["content-security-policy"])
        self.assertEqual(form_parts(home.text).fields, [])
        report = client.get("/report/sample")
        self.assertEqual((report.status_code, report.text), (200, "<!doctype html><p>report</p>"))
        self.assertIn("frame-ancestors 'self'", report.headers["content-security-policy"])
        self.assertEqual(calls, [("sample", "http://testserver/")])
        for path in ("/?site=elsewhere", "/report/elsewhere", "/report/https:%2F%2Fevil.example"):
            self.assertEqual(client.get(path).status_code, 404, path)
        self.assertEqual(len(calls), 1)  # nothing else was scanned
        self.assertIn("Accept and continue", client.get("/sample/").text)
        self.assertIn("Disallow: /report/", client.get("/robots.txt").text)

    def test_head_answers_like_get_on_every_page(self):
        async def get_report(site_id, base_url):
            return "<!doctype html><p>report</p>"

        client = self.client(get_report)
        for path in ("/", "/?site=sample", "/?site=elsewhere", "/report/sample", "/report/elsewhere",
                     "/robots.txt", "/sample/", "/sample/privacy.html", "/no-such-page"):
            got, head = client.get(path), client.head(path)
            self.assertNotEqual(head.status_code, 405, path)
            self.assertEqual(head.status_code, got.status_code, path)
            self.assertEqual(dict(head.headers), dict(got.headers), path)
            self.assertEqual(head.content, b"", path)

    def test_head_sends_no_body_bytes(self):
        """Checked at the ASGI level, before any server could drop the body for us."""
        async def get_report(site_id, base_url):
            return "<p>r</p>"

        app = demo_web.build_app(get_report)

        async def call(method):
            sent = []

            async def receive():
                return {"type": "http.request", "body": b"", "more_body": False}

            async def send(message):
                sent.append(message)

            await app({"type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
                       "method": method, "scheme": "http", "path": "/", "raw_path": b"/",
                       "query_string": b"", "root_path": "", "headers": [(b"host", b"testserver")],
                       "client": ("127.0.0.1", 1), "server": ("testserver", 80)}, receive, send)
            start = next(m for m in sent if m["type"] == "http.response.start")
            body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
            return start["status"], dict(start["headers"]), body

        get_status, get_headers, get_body = asyncio.run(call("GET"))
        head_status, head_headers, head_body = asyncio.run(call("HEAD"))
        self.assertEqual((head_status, head_headers, head_body), (get_status, get_headers, b""))
        self.assertEqual(int(head_headers[b"content-length"]), len(get_body))

    def test_public_url_is_used_for_the_sample_shop(self):
        calls = []

        async def get_report(site_id, base_url):
            calls.append(base_url)
            return "<p>r</p>"

        client = TestClient(demo_web.build_app(get_report, "https://demo.test"))
        client.get("/report/sample", headers={"Host": "attacker.example"})
        self.assertEqual(calls, ["https://demo.test"])
        with mock.patch.dict(os.environ, {"PUBLIC_URL": "", "RENDER_EXTERNAL_URL": "https://d.test"}):
            self.assertEqual(demo_web.public_url_from_env(), "https://d.test")
        with mock.patch.dict(os.environ, {"PUBLIC_URL": "", "RENDER_EXTERNAL_URL": ""}):
            self.assertIsNone(demo_web.public_url_from_env())

    def test_scan_errors_become_a_message(self):
        async def failing(site_id, base_url):
            raise demo_web.ScanFailed("could not load the page: timed out")

        async def crashing(site_id, base_url):
            raise RuntimeError("secret internal detail")

        page = self.client(failing).get("/report/example")
        self.assertEqual(page.status_code, 502)
        self.assertIn("The scan of example.com stopped: could not load the page: timed out.", page.text)
        with contextlib.redirect_stderr(io.StringIO()):
            page = self.client(crashing).get("/report/example")
        self.assertIn("the scanner hit an unexpected error", page.text)
        self.assertNotIn("secret", page.text)


class DemoSampleShopTest(unittest.TestCase):
    """The made-up shop, scanned through the same code path the demo uses."""

    @classmethod
    def setUpClass(cls):
        try:
            from playwright.sync_api import sync_playwright
            with sync_playwright() as pw:
                pw.chromium.launch().close()
        except Exception as err:  # noqa: BLE001
            raise unittest.SkipTest(f"browser mode unavailable: {err}")
        handler = functools.partial(QuietFiles, directory=str(demo_web.SITE_DIR))
        cls.server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        url = f"http://127.0.0.1:{cls.server.server_address[1]}/"
        cls.page = demo_web.scan_to_html(url)

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def test_report_has_the_planted_gaps(self):
        self.assertIn('>Your page has <span class="flags">4 automated flags</span></h1>', self.page)
        self.assertEqual([self.page.count(f'<li class="cell is-{kind}">') for kind in ("fail", "pass", "hand")],
                         [4, 2, 2])

    def test_report_names_no_real_company(self):
        self.assertEqual(NoRealNamesTest.NAMES.findall(self.page), [])

    def test_local_runner_scans_one_site_at_a_time_and_caches(self):
        get_report = demo_web.local_report_source()
        with mock.patch.object(demo_web, "scan_to_html", return_value="<p>r</p>") as scan:
            async def twice():
                return await asyncio.gather(get_report("example", "http://x/"),
                                            get_report("example", "http://x/"))
            self.assertEqual(asyncio.run(twice()), ["<p>r</p>", "<p>r</p>"])
        scan.assert_called_once_with("https://example.com/")


class QuietFiles(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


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
        self.assertEqual(si.site_of("www.example.co.uk"), "example.co.uk")
        self.assertEqual(si.site_of("a.b.example.com"), "example.com")
        self.assertEqual(si.site_of("127.0.0.1"), "127.0.0.1")
        self.assertEqual(si.site_of("localhost"), "localhost")


if __name__ == "__main__":
    unittest.main()
