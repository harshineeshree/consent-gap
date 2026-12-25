"""The public demo page: three fixed pages, each scanned by the same code as the command line.

Visitors cannot scan an address of their own. The page has no box to type one in, and the server
only accepts the three site ids in SITES, which it maps to fixed URLs. Each scan runs
`site_inspect.main(["--report", ...])`, the exact command-line code path.

Run it on your own machine with `python demo_web.py`, then open http://127.0.0.1:8000.
Online it runs from the Dockerfile, which sets HOST and PORT. The public address of the made-up
shop comes from PUBLIC_URL, or RENDER_EXTERNAL_URL where the host sets it; never from a request.
"""

import asyncio
import base64
import contextlib
import hashlib
import html
import io
import os
import sys
import tempfile
import time
from pathlib import Path

SITE_DIR = Path(__file__).with_name("demo_site")  # the made-up shop, served at /sample/
SOURCE_URL = "https://github.com/harshineeshree/consent-gap"
LICENCE_URL = SOURCE_URL + "/blob/main/LICENSE"
KEEP_SECONDS = 15 * 60  # a page's latest report is reused for this long
# In the footer of every page, and set off in a box in the picker card on the home page.
OWNERSHIP_NOTE = "If you scan a site you don't own, that report is yours, not this project's."

# Site id -> (button text, what it is, URL). The made-up shop has no URL of its own: this app
# serves it at /sample/, so its address depends on where the app runs.
SITES = {
    "example": ("example.com", "The reserved example domain", "https://example.com/"),
    "portfolio": ("harshineeshree-portfolio.vercel.app", "The author's portfolio",
                  "https://harshineeshree-portfolio.vercel.app"),
    "sample": ("Sample Shop", "A made-up shop with gaps on purpose", None),
}


class ScanFailed(Exception):
    """The scan could not produce a report; the message is safe to show visitors."""


def target(site_id: str, base_url: str) -> str:
    """The fixed URL for a site id. Raises KeyError for anything else."""
    url = SITES[site_id][2]
    return url or base_url.rstrip("/") + "/sample/"


def scan_to_html(url: str) -> str:
    """Run the command line's `--report` on url and return the HTML page it writes."""
    import site_inspect  # needs Playwright; the web front end alone does not

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "report.html"
        errors = io.StringIO()
        with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(errors):
            code = site_inspect.main(["--report", str(path), url])
        if code != 0 or not path.exists():
            reason = errors.getvalue().strip().splitlines() or [f"exit code {code}"]
            raise ScanFailed(reason[0].removeprefix("error: ")[:300])
        return path.read_text(encoding="utf-8")


def fresh(entry: dict | None, now: float | None = None) -> bool:
    """Whether a cached {"at": time, "html": page} entry can still be shown."""
    return bool(entry) and (now or time.time()) - entry["at"] < KEEP_SECONDS


# --- Pages -------------------------------------------------------------------------------

CSS = """
:root {
  color-scheme: light;
  --page: #EFE6D6; --card: #FCF8F0; --strip: #F5EDDF;
  --ink: #211A17; --muted: #6B5F55; --line: #D9CBB4; --line-soft: #E7DCC9;
  --maroon: #6E1B23; --maroon-wash: #F3E3DF;
  --serif: "Palatino Linotype", Palatino, "Book Antiqua", Georgia, serif;  /* as in the report */
  --shadow: 0 1px 2px rgba(33, 26, 23, .05), 0 12px 28px -18px rgba(33, 26, 23, .35);
}
* { box-sizing: border-box; }
html { background: var(--page); color: var(--ink); }
body { margin: 0; font: 17px/1.6 var(--serif); }
.page { max-width: 74rem; margin: 0 auto; padding: 1.5rem 2rem 2.5rem; }
p { margin: 0 0 1rem; }
a { color: var(--maroon); text-underline-offset: .15em; }
a:focus-visible, button:focus-visible { outline: 2px solid var(--maroon); outline-offset: 2px; }
.hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }

/* Top row: mark, name, two links */
.topbar { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: .75rem 1.5rem;
  padding-bottom: 1.25rem; border-bottom: 1px solid var(--line); }
.brand { display: flex; align-items: center; gap: .75rem; color: var(--ink); text-decoration: none; }
.mark { display: grid; place-items: center; flex: none; width: 2.4rem; height: 2.4rem; border-radius: 8px;
  background: var(--ink); }
.brand-text strong { display: block; font-size: 1.1rem; line-height: 1.2; }
.brand-text span { display: block; font-size: .8rem; line-height: 1.3; color: var(--muted); }
.toplinks { display: flex; gap: 1.25rem; font-size: .9rem; }
.toplinks a { color: var(--muted); text-decoration: none; }
.toplinks a:hover { color: var(--maroon); text-decoration: underline; }

/* Headline beside the picker */
.hero { display: grid; grid-template-columns: minmax(0, 1.2fr) minmax(0, 1fr); gap: 3.5rem;
  align-items: start; margin-top: 3rem; }
h1 { font-size: clamp(2.3rem, 4.6vw, 3.75rem); font-weight: 700; line-height: 1.06; letter-spacing: -.015em;
  margin: 0 0 1.25rem; text-wrap: balance; }
.accent { color: var(--maroon); }
.lead { max-width: 34rem; font-size: 1.12rem; line-height: 1.65; color: var(--muted); }

.card { background: var(--card); border: 1px solid var(--line); border-radius: 8px; box-shadow: var(--shadow); }
.picker { padding: 1.5rem; }
.sites { display: flex; flex-direction: column; gap: .6rem; min-width: 0; margin: 0; padding: 0; border: 0; }
.label { padding: 0; margin-bottom: .9rem; font-size: .72rem; font-weight: 700; letter-spacing: .12em;
  text-transform: uppercase; color: var(--muted); }
.sites button { display: flex; align-items: center; justify-content: space-between; gap: 1rem; width: 100%;
  padding: .8rem 1rem; font: inherit; text-align: left; color: var(--ink); cursor: pointer;
  background: var(--card); border: 1px solid var(--line-soft); border-radius: 6px; overflow-wrap: anywhere; }
.sites button:hover { background: var(--strip); border-color: var(--line); }
.site-text { min-width: 0; }
.site-text strong { display: block; font-size: 1.02rem; line-height: 1.3; }
.site-text span { display: block; margin-top: .15rem; font-size: .85rem; color: var(--muted); }
.sites button[aria-pressed="true"] { background: var(--maroon-wash); border-color: var(--maroon);
  box-shadow: inset 0 0 0 1px var(--maroon); }
.picked { flex: none; font-size: .75rem; font-weight: 700; letter-spacing: .04em; color: var(--maroon); }
.note { margin: 1.25rem 0 0; padding-top: 1rem; border-top: 1px solid var(--line-soft); font-size: .85rem;
  color: var(--muted); }
.owner-note { margin: 1rem 0 0; padding: .6rem .8rem; font-size: .85rem; line-height: 1.5; color: var(--maroon);
  background: var(--maroon-wash); border-left: 3px solid var(--maroon); border-radius: 4px; }
.licence-note { margin: .6rem 0 0; font-size: .8rem; line-height: 1.5; color: var(--muted); }

/* The report, in its own card under a thin strip */
.report { margin-top: 2.5rem; overflow: hidden; }
.report-head { display: flex; align-items: center; gap: .55rem; padding: .5rem 1rem; font-size: .8rem;
  color: var(--muted); background: var(--strip); border-bottom: 1px solid var(--line-soft); }
.dot { flex: none; width: .5rem; height: .5rem; border-radius: 50%; background: var(--maroon); }
.frame { position: relative; }
.status { position: absolute; inset: 0 0 auto 0; padding: 2.5rem 1.5rem 0; }
.status p { margin: 0 0 .75rem; }
.bar { height: 4px; max-width: 18rem; overflow: hidden; border-radius: 2px; background: var(--line-soft); }
.bar::after { content: ""; display: block; width: 35%; height: 100%; background: var(--maroon);
  animation: slide 1.4s ease-in-out infinite; }
@keyframes slide { from { transform: translateX(-100%); } to { transform: translateX(290%); } }
@media (prefers-reduced-motion: reduce) { .bar::after { animation: none; width: 100%; opacity: .5; } }
.frame.is-loaded .status { display: none; }
iframe { display: block; width: 100%; height: 80vh; border: 0; background: transparent; }

/* The two footer notes side by side */
footer { display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 1rem 2.5rem;
  margin-top: 2.5rem; padding-top: 1.25rem; border-top: 1px solid var(--line); }
footer p { margin: 0; font-size: .82rem; line-height: 1.55; color: var(--muted); }

/* Error and not-found pages, alone or inside the report card */
body.message { min-height: 100vh; background: var(--card); }
.message .wrap { max-width: 46rem; padding: 2.5rem 1.5rem 1rem; }
.message h1 { font-size: 1.8rem; }
.message footer { display: block; max-width: 46rem; margin: 0; padding: 1rem 1.5rem 2rem; border-top: 0; }

@media (max-width: 52rem) {
  .hero { grid-template-columns: minmax(0, 1fr); gap: 2rem; margin-top: 2rem; }
}
@media (max-width: 40rem) {
  .page { padding: 1rem 1rem 2rem; }
  .picker { padding: 1rem; }
  .status { padding: 2rem 1rem 0; }
  footer { grid-template-columns: minmax(0, 1fr); }
}
"""

# A shield with a tick, drawn inline so the page loads nothing.
MARK = ('<svg viewBox="0 0 24 24" width="22" height="22" aria-hidden="true" focusable="false">'
        '<path d="M12 2.6 4.6 5.4v5.9c0 4.5 3.1 8.5 7.4 9.9 4.3-1.4 7.4-5.4 7.4-9.9V5.4z" fill="none" '
        'stroke="#FCF8F0" stroke-width="1.6" stroke-linejoin="round"/>'
        '<path d="m8.6 12 2.4 2.4 4.4-4.8" fill="none" stroke="#FCF8F0" stroke-width="1.6" '
        'stroke-linecap="round" stroke-linejoin="round"/></svg>')

# Grows the report frame to the report's full height, so the page scrolls as one.
SCRIPT = """
document.querySelectorAll(".frame").forEach(function (box) {
  var frame = box.querySelector("iframe");
  frame.addEventListener("load", function () {
    var doc = frame.contentDocument;
    box.classList.add("is-loaded");
    if (!doc) return;
    var fit = function () { frame.style.height = doc.documentElement.scrollHeight + "px"; };
    fit();
    doc.addEventListener("toggle", fit, true);
    window.addEventListener("resize", fit);
  });
});
"""

SCRIPT_HASH = base64.b64encode(hashlib.sha256(SCRIPT.encode()).digest()).decode()
HOME_HEADERS = {
    "Content-Security-Policy": f"default-src 'none'; style-src 'unsafe-inline'; "
                               f"script-src 'sha256-{SCRIPT_HASH}'; frame-src 'self'; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}
REPORT_HEADERS = {
    "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; "
                               "form-action 'none'; frame-ancestors 'self'",
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
    "Cache-Control": "no-store",
}


def home_page(selected: str | None = None) -> str:
    """The demo page; with a site id, its report loads in a frame under the buttons."""
    buttons = "\n".join(
        f'    <button type="submit" name="site" value="{key}" '
        f'aria-pressed="{"true" if key == selected else "false"}">'
        f'<span class="site-text"><strong>{html.escape(label)}</strong><span>{html.escape(about)}</span></span>'
        + ('<span class="picked" aria-hidden="true">Selected</span>' if key == selected else "")
        + "</button>"
        for key, (label, about, _) in SITES.items())
    result = ""
    if selected is not None:
        label = html.escape(SITES[selected][0])
        result = f"""
<section class="card report" aria-labelledby="result-title">
  <h2 id="result-title" class="hidden">Report for {label}</h2>
  <div class="report-head"><span class="dot" aria-hidden="true"></span>Report · one page · one run</div>
  <div class="frame">
    <div class="status" role="status">
      <p>Scanning {label}. A fresh scan takes up to a minute.</p>
      <div class="bar"></div>
    </div>
    <iframe src="/report/{selected}" title="DPDP consent report for {label}"
            sandbox="allow-same-origin"></iframe>
  </div>
</section>"""
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Scan a page for DPDP consent gaps</title>
<style>{CSS}</style>
</head>
<body>
<div class="page">
<header class="topbar">
  <a class="brand" href="/">
    <span class="mark">{MARK}</span>
    <span class="brand-text"><strong>consent-gap</strong><span>DPDP readiness scanner</span></span>
  </a>
  <nav class="toplinks" aria-label="About this project">
    <a href="{SOURCE_URL}">Source code</a>
    <a href="{SOURCE_URL}#readme">How it works</a>
  </nav>
</header>

<div class="hero">
  <div class="intro">
    <h1>Scan a page for <span class="accent">DPDP consent gaps</span></h1>
    <p class="lead">The scanner opens a page once in a fresh browser, notes every cookie set before
    anyone clicks, looks for a consent banner and a way to refuse, reads the privacy policy, and
    checks what it finds against India's Digital Personal Data Protection Act. Choose a page to see
    the report it writes.</p>
  </div>
  <div class="card picker">
    <form action="/" method="get">
    <fieldset class="sites">
      <legend class="label">Pick a page to scan</legend>
{buttons}
    </fieldset>
    </form>
    <p class="note">Only these three pages can be scanned here. To scan any other page, run the
    command-line tool from the <a href="{SOURCE_URL}">source code</a>. The sample shop is made up
    for this demo; you can <a href="/sample/">open it</a> to see what the scanner sees.</p>
    <p class="owner-note">{OWNERSHIP_NOTE}</p>
    <p class="licence-note">Free to use. Run it on sites you own or have permission to scan.
    <a href="{LICENCE_URL}">See the licence</a>.</p>
  </div>
</div>
{result}
<footer>
  <p>Each page's latest report is kept for 15 minutes, so a repeat click within that time shows
  the same scan. The scanner runs in a cloud data centre, so a site may show it something
  different from what visitors in India see.</p>
  <p>{OWNERSHIP_NOTE}</p>
</footer>
</div>
<script>{SCRIPT}</script>
</body>
</html>
"""


def message_page(title: str, text: str) -> str:
    """A small page for errors, shown on its own or inside the report frame."""
    return f"""<!doctype html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>{html.escape(title)}</title><style>{CSS}</style></head>
<body class="message"><div class="wrap"><h1>{html.escape(title)}</h1><p>{html.escape(text)}</p></div>
<footer><p>{OWNERSHIP_NOTE}</p></footer></body>
</html>
"""


ROBOTS = "User-agent: *\nDisallow: /report/\nDisallow: /sample/\n"


# --- App -----------------------------------------------------------------------------------

class HeadAsGet:
    """Answer HEAD exactly as GET: the same status and headers, and no body.

    The routes are declared for GET only, so without this, uptime checkers (which send HEAD)
    get 405. Handing the request on as a GET keeps every page, 404s included, in step."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope["method"] != "HEAD":
            await self.app(scope, receive, send)
            return

        async def send_without_body(message):
            if message["type"] == "http.response.body":
                message = {**message, "body": b""}
            await send(message)

        await self.app({**scope, "method": "GET"}, receive, send_without_body)


def build_app(get_report, public_url: str | None = None):
    """The web app. get_report(site_id, base_url) is an async function returning report HTML,
    or raising ScanFailed. base_url is this app's own address, for the made-up shop: public_url
    when given, otherwise the address the request came in on (fine on your own machine)."""
    from fastapi import FastAPI, Request
    from fastapi.responses import HTMLResponse, PlainTextResponse
    from fastapi.staticfiles import StaticFiles

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    def not_found():
        return HTMLResponse(message_page("Not found", "There is nothing at this address."),
                            status_code=404, headers=HOME_HEADERS)

    @app.get("/")
    def home(site: str | None = None):
        if site is not None and site not in SITES:
            return not_found()
        return HTMLResponse(home_page(site), headers=HOME_HEADERS)

    @app.get("/report/{site_id}")
    async def report(site_id: str, request: Request):
        if site_id not in SITES:
            return not_found()
        try:
            page = await get_report(site_id, public_url or str(request.base_url))
        except Exception as err:  # noqa: BLE001 - any failure becomes a page, not a stack trace
            if not isinstance(err, ScanFailed):
                print(f"scan of {site_id} failed: {err!r}", file=sys.stderr)
                err = "the scanner hit an unexpected error"
            label = SITES[site_id][0]
            return HTMLResponse(
                message_page("The scan did not finish",
                             f"The scan of {label} stopped: {err}. Try again in a minute."),
                status_code=502, headers=REPORT_HEADERS)
        return HTMLResponse(page, headers=REPORT_HEADERS)

    @app.get("/robots.txt")
    def robots():
        return PlainTextResponse(ROBOTS)

    app.mount("/sample", StaticFiles(directory=SITE_DIR, html=True), name="sample")
    app.add_middleware(HeadAsGet)
    return app


def local_report_source():
    """get_report for running on your own machine: one scan at a time, kept in memory."""
    cache: dict[str, dict] = {}
    lock = asyncio.Lock()

    async def get_report(site_id: str, base_url: str) -> str:
        async with lock:
            if not fresh(cache.get(site_id)):
                page = await asyncio.to_thread(scan_to_html, target(site_id, base_url))
                cache[site_id] = {"at": time.time(), "html": page}
            return cache[site_id]["html"]

    return get_report


def public_url_from_env() -> str | None:
    return os.environ.get("PUBLIC_URL") or os.environ.get("RENDER_EXTERNAL_URL") or None


if __name__ == "__main__":
    import uvicorn

    port = int(sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PORT", 8000))
    uvicorn.run(build_app(local_report_source(), public_url_from_env()),
                host=os.environ.get("HOST", "127.0.0.1"), port=port)
