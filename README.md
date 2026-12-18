# consent-gap

List every script a web page loads and every cookie it sets, including the
ones a site loads before the visitor has made any consent choice.

```
python site_inspect.py example.com              # static fetch, standard library only
python site_inspect.py example.com --browser    # headless Chromium
python site_inspect.py example.com --json       # machine-readable report
```

## Two modes

**Static (default)** follows redirects, records every `Set-Cookie` header
along the way (redirect hops and error pages included), and reads the HTML
for `<script>` tags and script preloads. No dependencies, but it cannot see
anything JavaScript adds.

**Browser (`--browser`)** loads the page in headless Chromium and reports:

- every script requested by any frame, marked `injected` when the served
  HTML did not contain it and `iframe: <host>` when an iframe loaded it
- the final cookie jar, each cookie marked as set by JavaScript or by the
  HTTP response that sent it
- nothing is clicked, so the report is what loads *before* consent

Both modes flag third-party scripts and cookies, and mark scripts the
browser will not run, such as data blocks and consent-gated
`type="text/plain"` tags.

### What the browser mode finds

Measured on 2026-12-18:

| Site | Static | Browser |
|---|---|---|
| bbc.co.uk | 64 scripts, 0 cookies | 72 scripts (8 injected), 3 cookies, 2 from a third-party tracker |
| github.com | 50 scripts, 3 cookies | 61 scripts (12 injected), 6 cookies (3 set by JavaScript) |
| edition.cnn.com | | 101 scripts (24 in iframes), 196 cookies (146 third-party) |

## Install

Tested with Python 3.12. Static mode needs nothing else. Browser mode needs
Playwright and its Chromium build:

```
python -m pip install playwright
python -m playwright install chromium
```

## Tests

```
python -m unittest -v
```

The tests run against a local HTTP server. The browser tests start a real
headless Chromium and are skipped when Playwright or Chromium is missing.

## Limits

- "Third-party" compares registrable domains with a heuristic, not the full
  public-suffix list, so unusual country domains can be misjudged.
- "Set by JavaScript" means no `Set-Cookie` header with that name, domain
  and path was seen. A cookie the server set and JavaScript later
  overwrote still shows as set by the server.
- Ad-funded sites serve different ads on each load, so counts vary between
  runs, and some sites treat headless browsers differently.
