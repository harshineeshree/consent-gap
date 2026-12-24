#!/usr/bin/env python3
"""List every script a web page loads and every cookie it sets.

    python site_inspect.py https://example.com
    python site_inspect.py example.com --json
    python site_inspect.py example.com --browser
    python site_inspect.py example.com --dpdp report.md
    python site_inspect.py example.com --report report.html

The default is a static fetch with the standard library only. It follows
redirects, records each Set-Cookie header along the way (redirect hops and
error pages included), and reads the final HTML for <script> tags and for
<link rel="preload" as="script"> / <link rel="modulepreload">. It does not
run JavaScript, so scripts injected at runtime (tag managers, ad loaders)
and cookies set through document.cookie are not seen.

--browser loads the page in headless Chromium instead. It reports every
script requested by every frame, marking the ones injected at runtime, and
the final cookie jar, marking the cookies JavaScript set. Nothing is
clicked, so it shows what a site loads before any consent choice. It also
checks whether a cookie consent banner is on screen, then opens the privacy
policy the page links to and checks what it covers (policy.py; turn that
off with --no-policy). It needs:

    python -m pip install playwright
    python -m playwright install chromium

Both modes classify cookies (consent.py, from the Open Cookie Database) and
flag every analytics or marketing cookie as set without consent, since the
tool never clicks anything.
"""

from __future__ import annotations

import argparse
import http.client
import json
import re
import ssl
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections import Counter
from dataclasses import asdict, dataclass, field
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from http.cookiejar import CookieJar, http2time
from pathlib import Path

import dpdp
import html_report
from policy import (BLANK_PAGE_WORDS, LINK_JS, NOTICE_TOPICS, PRIVACY_EMAIL, TOPICS, WORDS_JS,
                    PolicyCheck, check_policy)
from consent import (TRACKING_CATEGORIES, ConsentCheck, classify_cookie, scan_page,
                     site_of, summarize)

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
MAX_BYTES = 10 * 1024 * 1024
# type="" values a browser runs as JavaScript (HTML spec); anything else is inert.
JS_TYPES = {
    "", "module", "text/javascript", "application/javascript",
    "application/ecmascript", "application/x-ecmascript",
    "application/x-javascript", "text/ecmascript", "text/jscript",
    "text/livescript", "text/x-ecmascript", "text/x-javascript",
}
STATIC_NOTE = (
    "Static fetch: scripts injected by JavaScript at runtime and cookies "
    "set via document.cookie are not included. Use --browser to see them."
)
BROWSER_NOTE = (
    "Browser mode: headless Chromium loaded the page and waited for the network "
    "to go quiet. Nothing was clicked, so this is what loads before any consent choice."
)


@dataclass
class Hop:
    url: str
    status: int
    set_cookie: list[str]


@dataclass
class Script:
    kind: str                  # external | inline | preload
    url: str | None            # resolved URL; None for inline
    type: str                  # type attribute, lowercased; "" when absent
    executes: bool             # False for data blocks and consent-gated type="text/plain"
    third_party: bool | None   # None when there is no host (inline, data:)
    flags: list[str] = field(default_factory=list)
    size: int | None = None    # bytes, inline only
    preview: str | None = None
    status: int | None = None  # browser mode: HTTP status of the script response
    frame: str | None = None   # browser mode: URL of the iframe that loaded it


@dataclass
class Cookie:
    name: str
    value: str
    domain: str
    host_only: bool            # no Domain attribute: sent to this exact host only
    path: str
    expires: str | None        # ISO-8601 UTC; None for a session cookie
    deleted: bool              # Max-Age<=0 or Expires in the past
    secure: bool
    http_only: bool
    same_site: str | None
    partitioned: bool
    third_party: bool
    set_by: str | None         # URL of the response that sent it; None if JavaScript set it
    status: int | None
    source: str = "http"       # http | javascript
    category: str | None = None  # analytics | marketing | functional | security | ...; None if unknown
    vendor: str | None = None
    tracking: bool = False     # analytics or marketing
    tracking_without_consent: bool = False  # set while no consent had been given


@dataclass
class Report:
    url: str
    final_url: str
    status: int
    content_type: str
    truncated: bool
    hops: list[Hop]
    scripts: list[Script]
    cookies: list[Cookie]
    mode: str = "static"       # static | browser
    consent: ConsentCheck | None = None  # browser mode only
    policy: PolicyCheck | None = None    # browser mode only
    page_words: int | None = None        # browser mode: words of text the page showed


# ---------------------------------------------------------------- fetching

class _HopRecorder(urllib.request.BaseHandler):
    """Records every response, redirects included. It runs before
    HTTPErrorProcessor (order 1000), which is what triggers redirects."""

    handler_order = 400

    def __init__(self) -> None:
        self.hops: list[Hop] = []

    def http_response(self, request, response):
        self.hops.append(Hop(request.full_url, response.status,
                             response.headers.get_all("Set-Cookie") or []))
        return response

    https_response = http_response


def fetch(url: str, timeout: float):
    """Return (hops, final headers, decoded body bytes, truncated)."""
    recorder = _HopRecorder()
    # The jar sends cookies from one redirect hop to the next, as a browser does.
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(CookieJar()), recorder)
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip, deflate",
    })
    try:
        response = opener.open(request, timeout=timeout)
    except urllib.error.HTTPError as err:  # 4xx/5xx pages still carry HTML and cookies
        response = err
    with response:
        raw = response.read(MAX_BYTES + 1)
        headers = response.headers
    truncated = len(raw) > MAX_BYTES
    body = _decompress(raw[:MAX_BYTES], headers.get("Content-Encoding", ""))
    return recorder.hops, headers, body, truncated


def _decompress(raw: bytes, encoding: str) -> bytes:
    encoding = encoding.strip().lower()
    if encoding in ("gzip", "x-gzip"):
        return zlib.decompressobj(wbits=31).decompress(raw, MAX_BYTES)
    if encoding == "deflate":
        try:
            return zlib.decompressobj().decompress(raw, MAX_BYTES)
        except zlib.error:  # raw deflate stream without the zlib header
            return zlib.decompressobj(wbits=-15).decompress(raw, MAX_BYTES)
    return raw


_META_CHARSET = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?([\w-]+)""", re.I)


def _to_text(body: bytes, headers) -> str:
    charset = headers.get_content_charset()
    if not charset:
        match = _META_CHARSET.search(body[:4096])
        charset = match.group(1).decode("ascii") if match else "utf-8"
    try:
        return body.decode(charset, errors="replace")
    except LookupError:
        return body.decode("utf-8", errors="replace")


# ----------------------------------------------------------------- scripts

class _ScriptParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.base: str | None = None
        self.found: list[tuple[str, dict[str, str], str]] = []
        self._script: dict[str, str] | None = None
        self._chunks: list[str] = []

    def handle_starttag(self, tag, attrs):
        a = {k: (v or "") for k, v in attrs}
        if tag == "base" and self.base is None and a.get("href"):
            self.base = a["href"].strip()
        elif tag == "script":
            self._script, self._chunks = a, []
        elif tag == "link" and a.get("href"):
            rel = a.get("rel", "").lower().split()
            if "modulepreload" in rel or (
                    "preload" in rel and a.get("as", "").lower() == "script"):
                self.found.append(("link", a, ""))

    def handle_data(self, data):
        if self._script is not None:
            self._chunks.append(data)

    def handle_endtag(self, tag):
        if tag == "script" and self._script is not None:
            self.found.append(("script", self._script, "".join(self._chunks)))
            self._script = None

    def close(self):
        super().close()
        self.handle_endtag("script")  # an unclosed <script> at end of file


def _is_js(script_type: str) -> bool:
    return script_type in JS_TYPES or re.fullmatch(r"text/javascript1\.[0-5]", script_type) is not None


def collect_scripts(html: str, page_url: str) -> list[Script]:
    parser = _ScriptParser()
    parser.feed(html)
    parser.close()
    base = urllib.parse.urljoin(page_url, parser.base) if parser.base else page_url
    page_host = urllib.parse.urlsplit(page_url).hostname or ""

    scripts = []
    for tag, attrs, body in parser.found:
        if tag == "link":
            url = urllib.parse.urljoin(base, attrs["href"].strip())
            rel = attrs.get("rel", "").lower().split()
            scripts.append(Script("preload", url, "", True, _third_party(url, page_host),
                                  ["modulepreload"] if "modulepreload" in rel else []))
            continue

        script_type = attrs.get("type", "").strip().lower()
        executes = _is_js(script_type)
        flags = [] if executes else [f"inert: type={script_type}"]
        flags += [f for f in ("async", "defer", "nomodule") if f in attrs]
        if script_type == "module":
            flags.append("module")
        if attrs.get("integrity"):
            flags.append("integrity")
        if "crossorigin" in attrs:
            flags.append("crossorigin")

        src = attrs.get("src", "").strip()
        if src:
            url = urllib.parse.urljoin(base, src)
            scripts.append(Script("external", url, script_type, executes,
                                  _third_party(url, page_host), flags))
        elif body.strip():
            scripts.append(Script("inline", None, script_type, executes, None, flags,
                                  size=len(body.encode()), preview=" ".join(body.split())[:120]))
    return scripts


def _third_party(url: str, page_host: str) -> bool | None:
    host = urllib.parse.urlsplit(url).hostname
    if not host:  # data:, blob:, javascript:
        return None
    return site_of(host) != site_of(page_host)


# ----------------------------------------------------------------- cookies

_EPOCH = datetime(1970, 1, 1, tzinfo=timezone.utc)


def _iso(timestamp: float) -> str:
    timestamp = min(max(timestamp, 0), 253402300799)  # keep within 1970..9999
    return (_EPOCH + timedelta(seconds=int(timestamp))).isoformat()


def _classified(cookie: Cookie) -> Cookie:
    """Fill in category and vendor. The tool never clicks anything, so no
    consent is ever given: every tracking cookie it sees was set without it."""
    cookie.category, cookie.vendor = classify_cookie(cookie.name, cookie.domain)
    cookie.tracking = cookie.category in TRACKING_CATEGORIES
    cookie.tracking_without_consent = cookie.tracking and not cookie.deleted
    return cookie


def parse_set_cookie(header: str, url: str, status: int, page_host: str,
                     now: float | None = None) -> Cookie:
    """Parse one Set-Cookie header the way RFC 6265 tells a browser to."""
    now = time.time() if now is None else now
    first, *rest = header.split(";")
    name, sep, value = first.partition("=")
    if not sep:  # "Set-Cookie: token" sets a nameless cookie
        name, value = "", name
    attrs: dict[str, str] = {}
    for part in rest:
        key, _, val = part.partition("=")
        attrs[key.strip().lower()] = val.strip()

    split = urllib.parse.urlsplit(url)
    domain = attrs.get("domain", "").lstrip(".").lower()
    host_only = not domain
    domain = domain or (split.hostname or "").lower()

    path = attrs.get("path", "")
    if not path.startswith("/"):  # default: the request path's directory
        request_path = split.path or "/"
        path = request_path[:request_path.rfind("/")] or "/"

    expires_at = None
    max_age = attrs.get("max-age", "")
    if re.fullmatch(r"-?\d+", max_age):  # Max-Age wins over Expires
        expires_at = now + int(max_age)
    elif attrs.get("expires"):
        expires_at = http2time(attrs["expires"])  # None if unparseable: a session cookie

    same_site = attrs.get("samesite") or None
    return _classified(Cookie(
        name=name.strip(),
        value=value.strip(),
        domain=domain,
        host_only=host_only,
        path=path,
        expires=None if expires_at is None else _iso(expires_at),
        deleted=expires_at is not None and expires_at <= now,
        secure="secure" in attrs,
        http_only="httponly" in attrs,
        same_site=same_site.capitalize() if same_site else None,
        partitioned="partitioned" in attrs,
        third_party=site_of(domain) != site_of(page_host),
        set_by=url,
        status=status,
    ))


# ----------------------------------------------------------------- browser

class BrowserError(RuntimeError):
    pass


def inspect_page_browser(url: str, timeout: float = 20.0, settle: float = 10.0,
                         policy: bool = True) -> Report:
    """Load the page in headless Chromium and report what it actually loaded.

    timeout bounds the wait for the page's HTML; settle bounds the extra wait
    for the load event and then for the network to go quiet. With policy, the
    privacy policy linked from the page is then opened and checked."""
    try:
        from playwright.sync_api import Error as PlaywrightError
        from playwright.sync_api import sync_playwright
    except ImportError:
        raise BrowserError("browser mode needs Playwright: python -m pip install playwright "
                           "&& python -m playwright install chromium") from None

    def set_cookie_values(response) -> list[str]:
        try:
            return response.header_values("set-cookie")
        except PlaywrightError:
            return []

    script_requests, responses, failed = [], [], set()
    try:
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            try:
                context = browser.new_context(user_agent=USER_AGENT, locale="en-US")
                page = context.new_page()
                page.on("request", lambda r: r.resource_type == "script" and script_requests.append(r))
                page.on("response", responses.append)
                page.on("requestfailed", lambda r: failed.add(r.url))

                main = page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
                if main is None:
                    raise BrowserError("the navigation returned no response")
                # Read the served HTML now: on heavy pages Chromium evicts response bodies
                # from its buffer, so asking later can fail and make every script look injected.
                try:
                    static_html = main.text()
                except PlaywrightError:
                    static_html = ""
                deadline = time.monotonic() + settle
                for state in ("load", "networkidle"):
                    remaining = deadline - time.monotonic()
                    try:
                        if remaining <= 0:
                            break
                        page.wait_for_load_state(state, timeout=remaining * 1000)
                    except PlaywrightError:  # pages that poll never go idle: report what loaded
                        break

                banner_scan, tcf = scan_page(page, PlaywrightError)
                if not any(r["found"] for r in banner_scan):
                    page.wait_for_timeout(1500)  # some consent managers show the banner late
                    banner_scan, tcf = scan_page(page, PlaywrightError)
                frame_urls = [f.url for f in page.frames]
                try:
                    page_words = page.evaluate(WORDS_JS)
                except PlaywrightError:
                    page_words = None
                page_links, frame_links = {}, []
                if policy:
                    for frame in page.frames:
                        try:
                            found = frame.evaluate(LINK_JS)
                        except PlaywrightError:  # detached or cross-process frame gone
                            continue
                        if frame == page.main_frame:
                            page_links = found
                        else:
                            frame_links += found["links"]

                page_url = page.url
                try:
                    rendered_html = page.content()
                except PlaywrightError:  # the page is navigating away
                    rendered_html = static_html

                chain, request = [], main.request
                while request is not None:
                    chain.append(request)
                    request = request.redirected_from
                hops = []
                for request in reversed(chain):
                    response = request.response()
                    hops.append(Hop(request.url, response.status if response else 0,
                                    set_cookie_values(response) if response else []))

                loaded = []  # (script URL, URL of its iframe or None for the main frame)
                for request in script_requests:
                    try:
                        frame = request.frame
                    except PlaywrightError:  # a service worker's request
                        frame = None
                    in_main = frame is None or frame == page.main_frame
                    # Ad iframes written by script often have no URL of their own.
                    loaded.append((request.url, None if in_main else frame.url or "about:blank"))
                statuses = {r.url: r.status for r in responses
                            if r.request.resource_type == "script"}
                set_cookies = [(value, r.url, r.status)
                               for r in responses for value in set_cookie_values(r)]
                jar = context.cookies()
                status, content_type = main.status, main.headers.get("content-type", "")
                main_url = main.url
                # Opened only now: the policy page sets cookies of its own, and those
                # must not count as set by the scanned page.
                policy_check = (check_policy(context, page_links, frame_links, page_url, timeout,
                                             PlaywrightError) if policy else None)
            finally:
                browser.close()
    except PlaywrightError as err:
        message = err.message.splitlines()[0]
        if "Executable doesn't exist" in message:
            message = "Chromium is not installed: python -m playwright install chromium"
        raise BrowserError(message) from None

    page_host = urllib.parse.urlsplit(page_url).hostname or ""
    scripts = merge_scripts(collect_scripts(static_html, main_url),
                            collect_scripts(rendered_html, page_url),
                            loaded, statuses, failed, page_host)
    cookies = jar_cookies(jar, set_cookies, page_host)
    consent = summarize(banner_scan, tcf, [u for u, _ in loaded] + frame_urls)
    consent.tracking_without_consent = sum(c.tracking_without_consent for c in cookies)
    return Report(url, page_url, status, content_type, False, hops, scripts, cookies,
                  "browser", consent, policy_check, page_words)


def merge_scripts(static: list[Script], rendered: list[Script],
                  loaded: list[tuple[str, str | None]], statuses: dict[str, int],
                  failed: set[str], page_host: str) -> list[Script]:
    """Scripts the browser requested, in order, then the inline and inert
    scripts of the final DOM. "injected" marks what the served HTML lacked."""
    static_urls = {s.url for s in static if s.url}
    static_inline = {s.preview for s in static if s.kind == "inline"}
    scripts, seen = [], set()
    for script_url, frame_url in loaded:
        if script_url in seen:
            continue
        seen.add(script_url)
        status = statuses.get(script_url)
        flags = []
        if script_url in failed:
            flags.append("failed")
        elif status is not None and status >= 400:
            flags.append(f"HTTP {status}")
        if frame_url is not None:
            flags.append(f"iframe: {urllib.parse.urlsplit(frame_url).hostname or frame_url}")
        elif script_url not in static_urls:
            flags.append("injected")
        scripts.append(Script("external", script_url, "", True,
                              _third_party(script_url, page_host), flags,
                              status=status, frame=frame_url))
    for s in rendered:
        if s.kind == "inline":
            if s.preview not in static_inline:
                s.flags.append("injected")
        elif s.executes:
            continue  # an executing external script shows up as a request above
        elif s.url not in static_urls:
            s.flags.append("injected")
        scripts.append(s)
    return scripts


def jar_cookies(jar: list[dict], set_cookies: list[tuple[str, str, int]],
                page_host: str) -> list[Cookie]:
    """Turn Playwright's cookie jar into Cookies. A cookie that no Set-Cookie
    header explains was set by JavaScript."""
    from_http = {}
    for header, response_url, status in set_cookies:  # later headers win
        c = parse_set_cookie(header, response_url, status, page_host)
        from_http[(c.name, c.domain, c.path)] = c
    cookies = []
    for jc in jar:
        domain = jc["domain"].lstrip(".").lower()
        http = from_http.get((jc["name"], domain, jc["path"]))
        expires = jc.get("expires", -1)
        cookies.append(_classified(Cookie(
            name=jc["name"],
            value=jc["value"],
            domain=domain,
            host_only=not jc["domain"].startswith("."),
            path=jc["path"],
            expires=_iso(expires) if expires and expires > 0 else None,
            deleted=False,
            secure=jc.get("secure", False),
            http_only=jc.get("httpOnly", False),
            same_site=jc.get("sameSite"),
            partitioned=bool(jc.get("partitionKey")),
            third_party=site_of(domain) != site_of(page_host),
            set_by=http.set_by if http else None,
            status=http.status if http else None,
            source="http" if http else "javascript",
        )))
    cookies.sort(key=lambda c: (c.third_party, c.domain, c.name))
    return cookies


# ------------------------------------------------------------------ report

def inspect_page(url: str, timeout: float = 20.0) -> Report:
    hops, headers, body, truncated = fetch(url, timeout)
    final = hops[-1]
    page_host = urllib.parse.urlsplit(final.url).hostname or ""
    cookies = [parse_set_cookie(header, hop.url, hop.status, page_host)
               for hop in hops for header in hop.set_cookie]
    scripts = collect_scripts(_to_text(body, headers), final.url)
    return Report(url, final.url, final.status, headers.get("Content-Type", ""),
                  truncated, hops, scripts, cookies)


def _size(n: int) -> str:
    return f"{n} B" if n < 1024 else f"{n / 1024:.1f} KB"


def _duration(seconds: float) -> str:
    if seconds < 3600:
        return f"{max(1, round(seconds / 60))} min"
    if seconds < 2 * 86400:
        return f"{round(seconds / 3600)} h"
    if seconds < 365 * 86400:
        return f"{round(seconds / 86400)} days"
    return f"{seconds / (365 * 86400):.1f} years"


def _lifetime(cookie: Cookie) -> str:
    if cookie.deleted:
        return "already expired (deletes the cookie)"
    if cookie.expires is None:
        return "session"
    left = (datetime.fromisoformat(cookie.expires) - datetime.now(timezone.utc)).total_seconds()
    return f"expires in {_duration(left)} ({cookie.expires[:10]})"


_CONTROL_CHARS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def _clip(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit - 3] + "..."


def _describe_tcf(tcf: dict) -> str:
    if not tcf.get("responded"):
        return "a consent manager answers TCF requests but did not reply"
    applies = tcf.get("gdprApplies")
    parts = ["GDPR applies to this visitor" if applies
             else "the consent manager says GDPR does not apply to this visitor" if applies is False
             else "GDPR status unknown"]
    status = {"cmpuishown": "consent UI shown",
              "tcloaded": "no consent UI shown",
              "useractioncomplete": "it reports a choice was made, though nothing was clicked",
              }.get(tcf.get("eventStatus"))
    if status:
        parts.append(status)
    if tcf.get("cmpId") is not None:
        parts.append(f"CMP id {tcf['cmpId']}")
    return ", ".join(parts)


def print_report(r: Report) -> None:
    def print(line: str = "") -> None:  # page-supplied text must not drive the terminal
        sys.stdout.write(_CONTROL_CHARS.sub("?", line) + "\n")

    browser = r.mode == "browser"
    print(f"Page: {r.url}" + ("  (browser mode)" if browser else ""))
    for hop in r.hops:
        print(f"  {hop.status}  {hop.url}")
    notes = [r.content_type or "no Content-Type"]
    if r.truncated:
        notes.append("body cut at 10 MB")
    if "html" not in r.content_type.lower():
        notes.append("not an HTML page")
    print(f"  ({'; '.join(notes)})")
    if browser and r.final_url != r.hops[-1].url:
        print(f"  then JavaScript moved the page to {r.final_url}")
    if browser and r.page_words is not None and r.page_words < BLANK_PAGE_WORDS:
        print(f"  WARNING: the page showed only {r.page_words} words of text; the site may have "
              "blocked the automated browser, so treat this report with care")

    print()
    if not r.scripts:
        print("Scripts: none" if browser else "Scripts: none in the HTML")
    else:
        kinds = Counter(s.kind for s in r.scripts)
        parts = [f"{kinds[k]} {k}" for k in ("external", "inline", "preload") if kinds[k]]
        inert = sum(not s.executes for s in r.scripts)
        if inert:
            parts.append(f"{inert} not executed")
        injected = sum("injected" in s.flags for s in r.scripts)
        if injected:
            parts.append(f"{injected} injected at runtime")
        in_frames = sum(s.frame is not None for s in r.scripts)
        if in_frames:
            parts.append(f"{in_frames} in iframes")
        print(f"Scripts: {len(r.scripts)} ({', '.join(parts)})")
        for i, s in enumerate(r.scripts, 1):
            flags = (["third-party"] if s.third_party else []) + s.flags
            tag = f"  [{', '.join(flags)}]" if flags else ""
            if s.kind == "inline":
                preview = s.preview if len(s.preview) <= 70 else s.preview[:67] + "..."
                print(f"  {i:>3}. inline    {_size(s.size):>8}  {preview}{tag}")
            else:
                print(f"  {i:>3}. {s.kind:<8}  {s.url}{tag}")

    print()
    if not r.cookies:
        print("Cookies: none" if browser else "Cookies: none set by HTTP headers")
    else:
        counts = [(sum(c.third_party for c in r.cookies), "third-party"),
                  (sum(c.source == "javascript" for c in r.cookies), "set by JavaScript"),
                  (sum(c.tracking_without_consent for c in r.cookies), "tracking")]
        parts = [f"{n} {what}" for n, what in counts if n]
        print(f"Cookies: {len(r.cookies)}" + (f" ({', '.join(parts)})" if parts else ""))
        for i, c in enumerate(r.cookies, 1):
            tags = ["third-party"] if c.third_party else []
            if c.tracking_without_consent:
                tags.append(f"TRACKING: {c.category} ({c.vendor}), set without consent")
            elif c.category:
                tags.append(f"{c.category} ({c.vendor})")
            print(f"  {i:>3}. {c.name}={_clip(c.value, 40)}" + (f"  [{', '.join(tags)}]" if tags else ""))
            where = f"{c.domain} (host only)" if c.host_only else f"{c.domain} and subdomains"
            attrs = [a for a, on in (("Secure", c.secure), ("HttpOnly", c.http_only),
                                     ("Partitioned", c.partitioned)) if on]
            if c.same_site:
                attrs.append(f"SameSite={c.same_site}")
            print(f"       {where}, path {c.path}, {_lifetime(c)}"
                  + (f", {' '.join(attrs)}" if attrs else ""))
            if c.source == "javascript":
                print("       set by JavaScript")
            elif browser or len(r.hops) > 1:
                print(f"       set by the {c.status} response from {_clip(c.set_by, 100)}")

    print()
    tracking = sum(c.tracking_without_consent for c in r.cookies)
    check = r.consent
    if check is None:
        print("Consent check")
        print("  Banner: not checked; that needs --browser")
    else:
        print("Consent check (nothing clicked, fresh browser profile)")
        if check.banner:
            where = "the page itself" if check.frame is None else f"an iframe from {check.frame}"
            print(f"  Banner: shown, in {where}" + (" as an overlay" if check.overlay else ""))
            if check.element:
                print(f"    element: {check.element}")
            if check.text:
                print(f'    text:    "{_clip(check.text, 110)}"')
            buttons = [f"{kind} " + " / ".join(f'"{label}"' for label in labels)
                       for kind, labels in (("accept", check.accept), ("reject", check.reject),
                                            ("settings", check.settings)) if labels]
            if buttons:
                print(f"    buttons: {'; '.join(buttons)}")
            if check.accept and not check.reject:
                print("    no reject button found next to the accept button")
        else:
            print("  Banner: none visible")
        if check.cmp:
            print(f"  Consent manager: {check.cmp}"
                  + ("" if check.banner else " (loaded, but no banner on screen)"))
        if check.tcf:
            print(f"  IAB TCF: {_describe_tcf(check.tcf)}")
    print(f"  Tracking cookies set without consent: {tracking} of {len(r.cookies)}")
    unknown = [c for c in r.cookies if c.category is None]
    if unknown:
        third = sum(c.third_party for c in unknown)
        print(f"  Not classified: {len(unknown)} ({third} third-party). The cookie list "
              "covers common trackers only, so check these by hand.")
    if check is not None and not check.banner:
        print("  Many sites show a banner only to visitors from some countries; "
              "this check ran from yours.")

    p = r.policy
    if browser and p is not None:
        print()
        print("Privacy notice")
        if not p.found:
            print("  Policy link: none found on the page" + (f" ({p.problem})" if p.problem else ""))
        else:
            print(f'  Policy link: "{_clip(p.link_text or "", 60)}" -> {_clip(p.link_url or "", 100)}')
            if not p.read:
                print(f"  Could not read it: {p.problem}")
            else:
                print(f"  Read: {_clip(p.url or '', 100)} ({p.words:,} words)")
            if p.read and not p.english:
                print(f"  Language: {p.lang or 'not English'}; the text checks read English only")
                print(f"  Languages offered: {', '.join(p.languages) or 'no English or scheduled language'}")
            elif p.read:
                found = [TOPICS[k] for k in NOTICE_TOPICS if p.topics.get(k)]
                missing = [TOPICS[k] for k in NOTICE_TOPICS if not p.topics.get(k)]
                if found:
                    print(f"  Mentions: {'; '.join(found)}")
                if missing:
                    print(f"  Missing:  {'; '.join(missing)}")
                if not p.topics.get("board") and p.regulators:
                    print(f"  Complaints go to: {', '.join(p.regulators)}")
                contact = ([f'"{_clip(p.topics["contact"], 70)}"'] if p.topics.get("contact") else []) \
                    + [e for e in p.emails if PRIVACY_EMAIL.match(e)][:1]
                print(f"  Privacy contact: {', '.join(contact) or 'none found'}"
                      + (f"; email {', '.join(p.emails)}" if p.emails and not contact else ""))
                print(f"  Languages: {', '.join(p.languages) or p.lang or 'not declared'}")
                if p.topics.get("children"):
                    print("  Children: mentioned" + (f"; age limit {', '.join(map(str, p.child_ages))}"
                                                     if p.child_ages else ""))
                else:
                    print("  Children: not mentioned")
        print('  Settings link outside the banner: '
              + (f'"{p.settings_control}"' if p.settings_control else "none found"))

    print()
    print(BROWSER_NOTE if browser else STATIC_NOTE)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="List the scripts a web page loads and the cookies it sets.")
    parser.add_argument("url", help="page to inspect; https:// is assumed when no scheme is given")
    parser.add_argument("--json", action="store_true", help="print the report as JSON")
    parser.add_argument("--timeout", type=float, default=20.0,
                        help="seconds to wait for each response, or in browser mode for "
                             "the page's HTML (default 20)")
    parser.add_argument("--browser", action="store_true",
                        help="load the page in headless Chromium (needs Playwright) to also "
                             "catch scripts and cookies added by JavaScript")
    parser.add_argument("--wait", type=float, default=10.0,
                        help="browser mode: most seconds to wait, after the HTML arrives, for "
                             "the page to finish loading and go quiet (default 10)")
    parser.add_argument("--no-policy", action="store_true",
                        help="browser mode: do not open the privacy policy the page links to")
    parser.add_argument("--dpdp", metavar="FILE",
                        help="write a DPDP Act consent report in Markdown to FILE ('-' for the "
                             "screen); turns on --browser")
    parser.add_argument("--report", metavar="FILE",
                        help="write the DPDP checks as a readable HTML page to FILE, for "
                             "non-technical readers; turns on --browser")
    args = parser.parse_args(argv)
    if args.dpdp and args.json:
        parser.error("--dpdp and --json cannot be combined")
    if args.report and args.json:
        parser.error("--report and --json cannot be combined")
    if args.dpdp or args.report:
        args.browser = True  # the banner checks need a browser

    url = args.url.strip()
    if "://" not in url:
        url = "https://" + url
    if urllib.parse.urlsplit(url).scheme not in ("http", "https"):
        parser.error("only http:// and https:// URLs are supported")

    try:
        if args.browser:
            report = inspect_page_browser(url, args.timeout, args.wait, not args.no_policy)
        else:
            report = inspect_page(url, args.timeout)
    except BrowserError as err:
        print(f"error: could not load {url} in the browser: {err}", file=sys.stderr)
        return 1
    except (urllib.error.URLError, http.client.HTTPException, OSError, ValueError) as err:
        reason = getattr(err, "reason", err)
        print(f"error: could not fetch {url}: {reason}", file=sys.stderr)
        if isinstance(reason, ssl.SSLCertVerificationError) and sys.platform == "win32":
            print("hint: Python only trusts root certificates already in the Windows store, "
                  "and Windows downloads missing ones on demand. Open the site once in a "
                  "browser (or run: curl -I " + url + "), then retry.", file=sys.stderr)
        return 1

    if args.report:
        findings = dpdp.check(report)
        page = html_report.render(report, findings, datetime.now(timezone.utc))
        Path(args.report).write_text(page, encoding="utf-8")
        print(f"HTML report written to {args.report}: {dpdp.count_line(findings)}",
              file=sys.stderr if args.dpdp == "-" else sys.stdout)  # keep piped Markdown clean
        if not args.dpdp:
            return 0
    if args.dpdp:
        findings = dpdp.check(report)
        markdown = dpdp.render(report, findings, datetime.now(timezone.utc))
        if args.dpdp == "-":
            sys.stdout.flush()
            if hasattr(sys.stdout, "buffer"):  # UTF-8 even when piped on Windows (₹ and quotes)
                sys.stdout.buffer.write((markdown + "\n").encode("utf-8"))
            else:
                sys.stdout.write(markdown + "\n")
        else:
            Path(args.dpdp).write_text(markdown + "\n", encoding="utf-8")
            print(f"DPDP report written to {args.dpdp}: {dpdp.count_line(findings)}")
        return 0
    if args.json:
        note = BROWSER_NOTE if report.mode == "browser" else STATIC_NOTE
        print(json.dumps({**asdict(report), "note": note}, indent=2))
    else:
        print_report(report)
    return 0


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")  # page text the console can't encode
    sys.exit(main())
