# consent-gap

Free to use; run it only on sites you own or have permission to scan. See the [licence](LICENSE).

List every script a web page loads and every cookie it sets, check whether
the page shows a cookie consent banner, and flag every tracking cookie set
before the visitor made any consent choice.

```
python site_inspect.py example.com              # static fetch, standard library only
python site_inspect.py example.com --browser    # headless Chromium, with the banner check
python site_inspect.py example.com --json       # machine-readable report
python site_inspect.py example.com --dpdp report.md   # DPDP consent report (Markdown)
python site_inspect.py example.com --report report.html   # the same checks as a readable web page
python site_inspect.py example.com --browser --no-policy   # skip opening the privacy policy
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
_xa=EX1.123  [TRACKING: analytics (Example Analytics), set without consent]
```

Generic names such as `fr` or `uid` only count on the vendor's own domain,
since a site may use the same name for something unrelated. Cookies the
lists do not know are counted as "not classified" so they can be checked
by hand.

**The banner (browser mode).** After the page settles, the tool looks in the
page, in open shadow roots and in every on-screen iframe for a visible
element that talks about cookies or consent and holds a visible accept or
reject button. It also recognises the markup and scripts of about 25 widely
used consent managers, and asks an IAB TCF consent manager, if present, whether it thinks
GDPR applies. It reports where the banner is, its text, the buttons it found,
and whether a reject button sits next to the accept button.

```
Consent check (nothing clicked, fresh browser profile)
  Banner: none visible
  Consent manager: Example CMP (loaded, but no banner on screen)
  IAB TCF: the consent manager says GDPR does not apply to this visitor, no consent UI shown, CMP id 6
  Tracking cookies set without consent: 12 of 30
```

Many sites decide by the visitor's country whether to show a banner, so run
the check from the country you care about.

## DPDP report

`--dpdp FILE` turns the browser findings into a report against India's
Digital Personal Data Protection Act, 2023 and the DPDP Rules, 2025, written
as Markdown (`-` prints it). It speaks to the site owner about the one page
that was scanned, in one run: a plain-English summary of what the scan found
and what to fix, how many automated flags the page has and how many checks
need a person to look, then each requirement with its result and the
evidence behind it:

| Requirement | Reference | How it is decided |
|---|---|---|
| No tracking before consent | s.4(1), s.6(1) | tracking cookies set on page load |
| Notice shown before tracking starts | s.5(1), Rule 3 | banner on screen, or tracking with none |
| Visitors can refuse as easily as accept | s.6(1), s.6(4) | a reject button next to accept |
| The notice says everything required | s.5(1), s.6(3), Rule 3 | the privacy policy mentions all five points |
| Notice in English or a scheduled language | s.5(3), s.6(3) | the policy's languages |
| Withdrawing is as easy as consenting | s.6(4) | FAIL only with no settings link and no withdrawal text |
| Contact for privacy questions and complaints | s.6(3), s.8(9), s.8(10) | a privacy contact, a way to reach it, a grievance route |
| No tracking or targeted ads aimed at children | s.9(1), s.9(3) | always by hand; the policy's age limit is evidence |

Results are PASS, FAIL (an automated flag), NOT APPLICABLE or CHECK BY HAND.
A check never gets
a made-up result: it falls back to CHECK BY HAND when unidentified
third-party cookies leave it open, when the policy cannot be read, or when
the page shows the browser almost no text (usually a block, where seeing no
tracking proves nothing). Section references were checked against the text
of the Act.

`--report FILE` writes the same checks as a self-contained HTML page for
readers who will never open a terminal. It opens with the counts (how many
automated flags the page has, how many checks need a person to look) and a
reminder that it covers one page in one run, then a strip showing all eight
results at a glance, the plain-English summary and what to fix,
then each check with its result, the evidence and what the law asks. The
cookie tables and scan details sit at the end. The page loads nothing from
the network, so it works offline, prints cleanly and tracks no one.
`--report` and `--dpdp` can be used together on one scan.

### Privacy notice check

Browser mode finds the privacy policy the page links to
(`rel="privacy-policy"` first, then link text such as "Privacy policy",
preferring the main policy to a product's), opens it in the same browser
after the page's own cookies have been recorded, and follows one more link
when it lands on a short summary page. It reads all the text, sections
collapsed on screen included, and looks for:

- the five points s.5(1) puts in a notice: what data is collected, why, how
  to withdraw consent, how to raise a grievance with the site, and how to
  complain to the Data Protection Board. "European Data Protection Board"
  does not count, and a complaint to a regulator is not a grievance route.
- a privacy contact (a Data Protection Officer, grievance officer, privacy
  team or a `privacy@` style address) and a way to reach it
- the policy's language and the languages it links to; a policy only in
  English is left for a person, since whether that meets s.5(3) is not settled
- what it says about children, and any age limit below DPDP's 18 (s.2(f))
- a lasting cookie or privacy settings link outside the banner

Finding a phrase shows a point is mentioned, not that it is explained well.
A point counts as missing only when no wording of it appears, and the
report quotes what it found so a reader can judge. The phrase checks read
English only: a policy in another language fails the language row and
leaves the rest to a person. PDFs, bot checks and pages that will not load
are reported as unreadable. `--no-policy` skips the whole check.

The notice and consent duties take effect on 13 May 2027, 18 months after
the Rules were notified, and the report says so: until then a FAIL shows
what has to change by that date. It is an automated technical check, not
legal advice.

## Live demo

**Try it: <https://consent-gap-demo.onrender.com/>**

A public page runs the same scan on three fixed pages: example.com, the
author's portfolio, and a made-up shop with gaps on purpose (`demo_site/`).
It has no box to type an address, and the server accepts only those three,
so the demo cannot be pointed at anyone else's site. Each button runs
`site_inspect.py --report` and shows the report underneath. A page's latest
report is reused for 15 minutes, so repeat clicks don't start new browsers.

Run it on your own machine (needs `python -m pip install "fastapi[standard]"`):

```
python demo_web.py        # then open http://127.0.0.1:8000
```

It runs online as one free web service built from the `Dockerfile`
(Python, the scanner and a headless Chromium). `render.yaml` describes the
service, so creating your own copy takes one link:
<https://render.com/deploy?repo=https://github.com/harshineeshree/consent-gap>.
Free services sleep after 15 idle minutes, so the first visit after a quiet
spell takes about a minute to wake the page before the scan starts. The
server answers HEAD as well as GET, so an uptime checker pointed at the home
page sees the same status a visitor would.

The command line is unchanged and still scans any URL.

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
- `policy.py`: finding and reading the privacy policy
- `dpdp.py`: the DPDP checks and the Markdown report
- `html_report.py`: the HTML report
- `demo_web.py`: the demo page, its three fixed sites and a local runner
- `Dockerfile`, `render.yaml`: the demo as a free web service
- `demo_site/`: the made-up shop the demo scans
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
banner. Others serve privacy policies: a summary page leading to the full
policy, a GDPR-style policy, a CAPTCHA, a policy in German and an empty app
shell. They are skipped when Playwright or Chromium is missing. The demo
tests check that the page has nowhere to type an address, that the server
accepts only the three fixed sites, and that the made-up shop's report shows
its four planted flags and names no real company.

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
- The privacy notice check matches phrases. It can miss a point worded in an
  unusual way and cannot judge clarity, so read the quotes it gives. It
  reads one policy, not every notice a site has.
- If you scan a site you don't own, that report is yours, not this project's.

## License

The cookie data in `data/` is from the Open Cookie Database by Jesse Kwakman,
licensed under Apache-2.0; see `data/open-cookie-database.LICENSE`.
