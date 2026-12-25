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
KEEP_SECONDS = 15 * 60  # a page's latest report is reused for this long
OWNERSHIP_NOTE = "If you scan a site you don't own, that report is yours, not this project's."  # in the footer of every page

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
  --paper: #ffffff; --ink: #1f2330; --muted: #5a6072; --rule: #d9dbe3;
  --violet: #4b3aa6; --violet-dark: #3a2c86; --violet-wash: #f1effa;
  --serif: "Iowan Old Style", "Charter", "Sitka Text", Cambria, Georgia, serif;
}
* { box-sizing: border-box; }
html { background: var(--paper); color: var(--ink); }
body { margin: 0; font: 18px/1.6 var(--serif); }
.band { background: var(--violet-wash); border-bottom: 3px solid var(--violet); }
/* The same column as the report's own (46rem, 1.5rem padding), so the two line up. */
.wrap, .result, footer { max-width: 46rem; margin: 0 auto; padding-left: 1.5rem; padding-right: 1.5rem; }
.wrap { padding-top: 2.5rem; padding-bottom: 2rem; }
h1 { font-size: clamp(2rem, 5vw, 2.75rem); line-height: 1.15; margin: 0 0 1rem; color: var(--violet-dark);
  text-wrap: balance; }
p { margin: 0 0 1rem; max-width: 40rem; }
a { color: var(--violet); }
.sites { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); gap: .75rem;
  margin: 1.5rem 0 1.25rem; padding: 0; border: 0; }
.sites button { font: inherit; text-align: left; cursor: pointer; padding: .9rem 1rem;
  background: var(--paper); color: var(--ink); border: 2px solid var(--violet); border-radius: 6px;
  overflow-wrap: anywhere; }
.sites button strong { display: block; font-size: 1.05rem; line-height: 1.3; }
.sites button span { display: block; margin-top: .2rem; font-size: .9rem; color: var(--muted); }
.sites button:hover { background: var(--violet-wash); }
.sites button[aria-pressed="true"] { background: var(--violet); color: #fff; }
.sites button[aria-pressed="true"] span { color: #e4e0f7; }
.sites button:focus-visible { outline: 3px solid var(--ink); outline-offset: 2px; }
.note { font-size: .9rem; color: var(--muted); margin: 0; }
.hidden { position: absolute; width: 1px; height: 1px; overflow: hidden; clip-path: inset(50%); }
.frame { position: relative; margin: 0 -1.5rem; }
.status { position: absolute; inset: 0 0 auto 0; padding: 3rem 1.5rem 0; }
.status p { margin: 0 0 .75rem; }
.bar { height: 4px; max-width: 18rem; background: var(--violet-wash); overflow: hidden; border-radius: 2px; }
.bar::after { content: ""; display: block; width: 35%; height: 100%; background: var(--violet);
  animation: slide 1.4s ease-in-out infinite; }
@keyframes slide { from { transform: translateX(-100%); } to { transform: translateX(290%); } }
@media (prefers-reduced-motion: reduce) { .bar::after { animation: none; width: 100%; opacity: .5; } }
.frame.is-loaded .status { display: none; }
iframe { display: block; width: 100%; height: 80vh; border: 0; background: transparent; }
footer { padding-top: .5rem; padding-bottom: 3rem; }
@media (max-width: 40rem) {
  body { font-size: 17px; }
  .wrap, .result, footer { padding-left: 1rem; padding-right: 1rem; }
  .wrap { padding-top: 1.75rem; }
  .sites { grid-template-columns: 1fr; }
  .frame { margin: 0 -1rem; }
  .status { padding: 2rem 1rem 0; }
}
footer p { font-size: .9rem; color: var(--muted); }
"""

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
        f"<strong>{html.escape(label)}</strong><span>{html.escape(about)}</span></button>"
        for key, (label, about, _) in SITES.items())
    result = ""
    if selected is not None:
        label = html.escape(SITES[selected][0])
        result = f"""
<section class="result" aria-labelledby="result-title">
  <h2 id="result-title" class="hidden">Report for {label}</h2>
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
<div class="band"><div class="wrap">
  <h1>Scan a page for DPDP consent gaps</h1>
  <p>The scanner opens a page once in a fresh browser, notes every cookie set before anyone
  clicks, looks for a consent banner and a way to refuse, reads the privacy policy, and checks
  what it finds against India's Digital Personal Data Protection Act. Choose a page to see the
  report it writes.</p>
  <form action="/" method="get">
  <fieldset class="sites">
    <legend class="hidden">Page to scan</legend>
{buttons}
  </fieldset>
  </form>
  <p class="note">Only these three pages can be scanned here. To scan any other page, run the
  command-line tool from the <a href="{SOURCE_URL}">source code</a>. The sample shop is made up
  for this demo; you can <a href="/sample/">open it</a> to see what the scanner sees.</p>
</div></div>
{result}
<footer>
  <p>Each page's latest report is kept for 15 minutes, so a repeat click within that time shows
  the same scan. The scanner runs in a cloud data centre, so a site may show it something
  different from what visitors in India see.</p>
  <p>{OWNERSHIP_NOTE}</p>
</footer>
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
<body><div class="wrap"><h1>{html.escape(title)}</h1><p>{html.escape(text)}</p></div>
<footer><p>{OWNERSHIP_NOTE}</p></footer></body>
</html>
"""


ROBOTS = "User-agent: *\nDisallow: /report/\nDisallow: /sample/\n"


# --- App -----------------------------------------------------------------------------------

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
