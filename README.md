# consent-gap

List every script a web page loads and every cookie it sets, check whether
the page shows a cookie consent banner, and flag every tracking cookie set
before the visitor made any consent choice.

```
python site_inspect.py example.com              # static fetch, standard library only
python site_inspect.py example.com --browser    # headless Chromium, with the banner check
python site_inspect.py example.com --json       # machine-readable report
```

## Two modes

**Static (default)** follows redirects, records every `Set-Cookie` header
along the way (redirect hops and error pages included), and reads the HTML
for `<script>` tags and script preloads. No dependencies, but it cannot see
anything JavaScript adds, and it cannot check for a banner.

**Browser (`--browser`)** loads the page in a fresh headless Chromium
profile and reports:

- every script requested by any frame, marked `injected` when the served
  HTML did not contain it and `iframe: <host>` when an iframe loaded it
- the final cookie jar, each cookie marked as set by JavaScript or by the
  HTTP response that sent it
- the consent check below

Both modes flag third-party scripts and cookies, and mark scripts the
browser will not run, such as data blocks and consent-gated
`type="text/plain"` tags.

## Consent check

Nothing is ever clicked, so no consent is given during a run. That makes
every tracking cookie the tool sees a cookie set without consent.

**Tracking cookies.** Each cookie is classified by name and domain using
the [Open Cookie Database](https://github.com/jkwakman/Open-Cookie-Database)
(Apache-2.0, copied unchanged into `data/`), plus a few additions and a list
of ad-tech domains in `consent.py`. Analytics and marketing cookies count as
tracking and are flagged:

```
_ga=GA1.1.123.456  [TRACKING: analytics (Google Analytics), set without consent]
```

Generic names such as `fr` or `uid` only count on the vendor's own domain,
since a site may use the same name for something unrelated. Cookies the
lists do not know are counted as "not classified" so they can be checked
by hand.

**The banner (browser mode).** After the page settles, the tool looks in the
page, in open shadow roots and in every on-screen iframe for a visible
element that talks about cookies or consent and holds a visible accept or
reject button. It also recognises the markup and scripts of about 25 consent
managers (OneTrust, Cookiebot, Didomi, Sourcepoint, Usercentrics and
others), and asks an IAB TCF consent manager, if present, whether it thinks
GDPR applies. It reports where the banner is, its text, the buttons it found,
and whether a reject button sits next to the accept button.

```
Consent check (nothing clicked, fresh browser profile)
  Banner: none visible
  Consent manager: Sourcepoint (loaded, but no banner on screen)
  IAB TCF: the consent manager says GDPR does not apply to this visitor, no consent UI shown, CMP id 6
  Tracking cookies set without consent: 32 of 57
```

### Results

Measured from India on 2026-12-18. Many sites decide by the visitor's
country whether to show a banner, so results elsewhere will differ.

| Site | Banner | Tracking cookies before consent |
|---|---|---|
| bbc.co.uk | none; Sourcepoint loaded, TCF says GDPR does not apply | 32 of 57 |
| edition.cnn.com | none; OneTrust loaded | over 100 of about 200 (varies with the ads) |
| www.spiegel.de | yes, Sourcepoint iframe; accept and settings, no reject | 0 of 4 |
| www.lemonde.fr | yes, page overlay; accept, reject and settings | 0 of 10 |

## Install

Tested with Python 3.12. Static mode needs nothing else. Browser mode needs
Playwright and its Chromium build:

```
python -m pip install playwright
python -m playwright install chromium
```

## Files

- `site_inspect.py`: fetching, both modes, the report and the command line
- `consent.py`: cookie classification and the banner check
- `data/`: the Open Cookie Database and its license
- `test_site_inspect.py`: tests

## Tests

```
python -m unittest -v
```

The tests run against a local HTTP server. The browser tests start a real
headless Chromium on local pages: banners fixed to the screen, hidden, in an
iframe, in a shadow root, consent-manager markup without buttons, a TCF
consent manager, and cookie links in a footer that must not count as a
banner. They are skipped when Playwright or Chromium is missing.

## Limits

- The banner check is a heuristic. Banners with unusual wording, labels in
  languages it does not cover, or buttons drawn on a canvas can be missed.
- Cookie categories come from the database and the lists above. Unknown
  cookies are reported as not classified, never as safe.
- "Third-party" compares registrable domains with a heuristic, not the full
  public-suffix list, so unusual country domains can be misjudged.
- "Set by JavaScript" means no `Set-Cookie` header with that name, domain
  and path was seen. A cookie the server set and JavaScript later
  overwrote still shows as set by the server.
- Ad-funded sites serve different ads on each load, so counts vary between
  runs, and some sites treat headless browsers differently.

## License

The cookie data in `data/` is from the Open Cookie Database by Jesse Kwakman,
licensed under Apache-2.0; see `data/open-cookie-database.LICENSE`.
