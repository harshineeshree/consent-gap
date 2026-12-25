"""Turn the DPDP findings into a readable, self-contained HTML page for non-technical readers.

The checks are the ones in dpdp.py, unchanged; this module only presents them,
speaking to the site owner: the counts first (automated flags, and checks that
need a person), then every check with its result and evidence. The page loads
nothing from the network, so it works offline and tracks no one.
"""

from __future__ import annotations

import html
import re
from collections import Counter
from datetime import datetime

import dpdp
from dpdp import FAIL, MANUAL, NOT_APPLICABLE, PASS

# Short names for the at-a-glance strip, keyed by the check's full title.
SHORT = {
    "No tracking before consent": "Tracking waits for consent",
    "Notice shown before tracking starts": "Notice comes first",
    "Visitors can refuse as easily as accept": "Easy to refuse",
    "The notice says everything required": "Notice is complete",
    "Notice offered in English or a scheduled language": "Language choice",
    "Withdrawing is as easy as consenting": "Easy to withdraw",
    "Contact for privacy questions and complaints": "Privacy contact",
    "No tracking or targeted ads aimed at children": "Children",
}
# How each result reads. The word is always printed, so a result never depends on colour.
RESULTS = {
    PASS: ("pass", "Pass"),
    FAIL: ("fail", "Fail"),
    MANUAL: ("hand", "Check by hand"),
    NOT_APPLICABLE: ("na", "Not applicable"),
}
SCOPE_NOTE = "One page, one run"  # shown under the headline; the other notes form the footer band

_TOKEN = re.compile(r"\\(.)|`([^`]*)`|\*\*|[^\\`*]+|.", re.S)


def inline(markdown: str) -> str:
    """dpdp.py writes its text as inline Markdown with page-supplied text already
    escaped (backslashes, and & < > as entities). Turn that into safe HTML."""
    out, bold = [], False
    for m in _TOKEN.finditer(markdown):
        escaped, code, token = m.group(1), m.group(2), m.group(0)
        if escaped is not None:
            out.append(html.escape(escaped))
        elif code is not None:
            out.append(f"<code>{html.escape(code.replace(chr(92) + '|', '|'))}</code>")
        elif token == "**":
            out.append("</strong>" if bold else "<strong>")
            bold = not bold
        else:
            out.append(html.escape(html.unescape(token)))
    if bold:
        out.append("</strong>")
    return "".join(out)


def _e(text) -> str:
    return html.escape(str(text if text is not None else ""))


def _sentence(text: str) -> str:
    return text[:1].upper() + text[1:]


def verdict(r, findings: list[dpdp.Finding]) -> tuple[str, str, str]:
    """(kind, headline, one-line explanation) for the top of the page."""
    flags, manual, passed, not_applicable = dpdp.tally(findings)
    people = dpdp.people_text(manual)
    if dpdp._blank(r) and not flags:
        return ("blank", "Your page could not be checked",
                f"It showed the scanner almost no content, so these results cannot be relied on. "
                f"{people[0].upper() + people[1:]}.")
    kind = "fail" if flags else "hand" if manual else "pass"
    others = dpdp.others_text(passed, not_applicable)
    return (kind, f"Your page has {dpdp.flags_text(flags)}",
            f"{people[0].upper() + people[1:]}." + (f" {others}" if others else ""))


def _cookie_table(cookies, columns) -> str:
    head = "".join(f"<th scope=\"col\">{_e(name)}</th>" for name, _ in columns)
    rows = "".join("<tr>" + "".join(f"<td>{cell(c)}</td>" for _, cell in columns) + "</tr>"
                   for c in cookies)
    return (f"<div class=\"table-wrap\"><table><thead><tr>{head}</tr></thead>"
            f"<tbody>{rows}</tbody></table></div>")


def _set_by(c) -> str:
    return "a script on your page" if c.source == "javascript" else _e(dpdp._host(c.set_by))


def render(r, findings: list[dpdp.Finding], scanned_at: datetime) -> str:
    site = _e(dpdp._host(r.final_url))
    kind, headline, lede = verdict(r, findings)
    blocks, fixes = dpdp.summary_parts(r, findings)
    when = f"{scanned_at:%d %B %Y} at {scanned_at:%H:%M} UTC".lstrip("0")
    flags = dpdp.tally(findings)[0]
    headline_html = _e(headline)
    if flags:  # the number of flags is the one part of the headline set in red
        phrase = _e(dpdp.flags_text(flags))
        headline_html = headline_html.replace(phrase, f"<span class=\"flags\">{phrase}</span>", 1)

    strip = "".join(
        f"<li class=\"cell is-{RESULTS[f.result][0]}\"><a href=\"#check-{i}\">"
        f"<span class=\"cell-num\">{i}</span>"
        f"<span class=\"cell-name\">{_e(SHORT.get(f.title, f.title))}</span>"
        f"<span class=\"cell-result\">{RESULTS[f.result][1]}</span></a></li>"
        for i, f in enumerate(findings, 1))
    rows = (len(findings) + 1) // 2  # the strip fills its two columns top to bottom

    checks = []
    for i, f in enumerate(findings, 1):
        css, word = RESULTS[f.result]
        evidence = "".join(f"<li>{inline(line)}</li>" for line in f.evidence if line)
        checks.append(f"""
<article class="check is-{css}" id="check-{i}" aria-labelledby="check-{i}-title">
  <header class="check-head">
    <h3 id="check-{i}-title"><span class="check-num">{i}.</span> {_e(f.title)}</h3>
    <p class="result">{word}</p>
  </header>
  <p class="finding">{inline(_sentence(f.outcome))}.</p>
  {f'<h4>What the scan found</h4><ul class="evidence">{evidence}</ul>' if evidence else ''}
  <h4>What the law asks</h4>
  <p class="law">{inline(f.law)}</p>
  <p class="ref">Reference: {_e(f.reference)}</p>
</article>""")

    fix_list = ("<section class=\"fixes\" aria-labelledby=\"fixes-title\">"
                "<h2 id=\"fixes-title\">What to fix</h2><ol>"
                + "".join(f"<li>{inline(fix)}</li>" for fix in fixes) + "</ol></section>"
                if fixes else "")
    notes = dpdp.context_notes()
    scope_note = "".join(f"<p class=\"scope-note\"><strong>{_e(title)}.</strong> {inline(text)}</p>"
                         for title, text in notes if title == SCOPE_NOTE)
    context = "".join(f"<div><dt>{_e(title)}</dt><dd>{inline(text)}</dd></div>"
                      for title, text in notes if title != SCOPE_NOTE)

    tracking = sorted((c for c in r.cookies if c.tracking_without_consent),
                      key=lambda c: (c.vendor or "", c.name))
    unknown = sorted((c for c in r.cookies if c.category is None),
                     key=lambda c: (not c.third_party, c.domain, c.name))
    cookie_parts = []
    if tracking:
        cookie_parts.append(
            f"<details><summary>Tracking cookies set before any choice ({len(tracking)})</summary>"
            + _cookie_table(tracking, [("Cookie", lambda c: f"<code>{_e(c.name)}</code>"),
                                       ("Company", lambda c: _e(c.vendor)),
                                       ("Type", lambda c: _e(c.category)),
                                       ("Domain", lambda c: _e(c.domain)),
                                       ("Set by", _set_by)])
            + "</details>")
    if unknown:
        cookie_parts.append(
            f"<details><summary>Cookies the scanner could not identify ({len(unknown)})</summary>"
            + _cookie_table(unknown, [("Cookie", lambda c: f"<code>{_e(c.name)}</code>"),
                                      ("Domain", lambda c: _e(c.domain)),
                                      ("Third-party", lambda c: "yes" if c.third_party else "no"),
                                      ("Set by", _set_by)])
            + "</details>")

    p = r.policy
    policy_row = ""
    if p is not None:
        policy_row = ("<div><dt>Privacy policy</dt><dd>"
                      + (f"<code>{_e(p.url)}</code>" if p.read else
                         f"<code>{_e(p.link_url)}</code> (could not be read)" if p.found else
                         "no link found on your page") + "</dd></div>")
    ended = (f"<div><dt>Ended at</dt><dd><code>{_e(r.final_url)}</code></dd></div>"
             if r.final_url != r.url else "")
    method = "".join(f"<li>{inline(note)}</li>" for note in dpdp.method_notes(r))

    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>DPDP consent report for one page: {site}</title>
<style>{CSS}</style>
</head>
<body>
<main>
<header class="masthead">
  <p class="paper">Consent Gap</p>
  <p class="subject">DPDP consent report for one page: <code>{_e(r.final_url)}</code></p>
</header>

<header class="top">
  <h1 class="verdict is-{kind}">{headline_html}</h1>
  <p class="lede">{_e(lede)}</p>
  <p class="scope">This covers that one page, scanned once on {when}. Other pages of your site,
  and later runs, can give different results.</p>
  {scope_note}
</header>

<nav class="strip" aria-label="All checks at a glance">
  <ol style="--rows: {rows}">{strip}</ol>
</nav>

<div class="body{' has-fixes' if fixes else ''}">
<section class="summary" aria-labelledby="summary-title">
  <h2 id="summary-title">What the scan found on your page</h2>
  {''.join(f'<p>{inline(block)}</p>' for block in blocks)}
</section>
{fix_list}
</div>

<section class="context" aria-labelledby="context-title">
  <h2 id="context-title">Before you act on this</h2>
  <dl>{context}</dl>
</section>

<section class="checks" aria-labelledby="checks-title">
  <h2 id="checks-title">The {len(findings)} checks</h2>
  <p class="note">Each check passes, fails (an automated flag), needs a person to look, or does
  not apply to your page. In the references, “s.” is a section of the Digital Personal Data Protection
  Act, 2023 and “Rule” is one of the Digital Personal Data Protection Rules, 2025.</p>
  {''.join(checks)}
</section>

<section class="details" aria-labelledby="details-title">
  <h2 id="details-title">Details</h2>
  {''.join(cookie_parts)}
  <h3>How this was checked</h3>
  <ul>{method}</ul>
  <h3>About this scan</h3>
  <dl class="scan">
    <div><dt>Page scanned</dt><dd><code>{_e(r.url)}</code></dd></div>
    {ended}
    <div><dt>When</dt><dd>{when}</dd></div>
    <div><dt>How</dt><dd>{'Loaded once in an automated browser (Chromium) with a fresh '
                          'profile; nothing was clicked.'
                          if r.mode == 'browser' else 'A plain download of the page, without a browser.'}</dd></div>
    <div><dt>From</dt><dd>The scanner's own location. Many sites decide by country whether to
    show a banner, so run the scan from India to see what your visitors in India get.</dd></div>
    {policy_row}
  </dl>
</section>

<footer>
  <p>Made with consent-gap, an automated scanner. This report is a technical check of one page
  in one run, not legal advice.</p>
</footer>
</main>
</body>
</html>
"""


CSS = """
:root {
  color-scheme: light;
  --paper: #FCFAF4;   /* cream stock */
  --ink: #1c1a17;     /* near-black, a little warm */
  --grey: #6b675e;    /* quiet: passes, notes, captions */
  --hair: #d8d1c2;    /* hairlines between items */
  --red: #8A1C1C;     /* the only colour: automated flags */
  --serif: "Palatino Linotype", Palatino, "Book Antiqua", Georgia, serif;
  --mono: ui-monospace, "Cascadia Mono", Consolas, "SF Mono", monospace;
}
* { box-sizing: border-box; }
html { background: var(--paper); color: var(--ink); }
body { margin: 0; font: 18px/1.6 var(--serif); }
main { max-width: 64rem; margin: 0 auto; padding: 2.25rem 2rem 4rem; }
h1, h2, h3, h4 { line-height: 1.2; margin: 0; }
p, ul, ol, dl { margin: 0 0 1rem; }
ul, ol { padding-left: 1.3rem; }
li { margin-bottom: .4rem; }
a { color: inherit; text-decoration-thickness: 1px; text-underline-offset: .15em; }
a:focus-visible, summary:focus-visible { outline: 2px solid var(--ink); outline-offset: 3px; }
code { font: .82em var(--mono); overflow-wrap: anywhere; }

/* Masthead, a double rule, then the dateline */
.masthead { text-align: center; }
.paper { font-size: clamp(2rem, 5vw, 3.1rem); font-weight: 700; line-height: 1; letter-spacing: .01em;
  margin: 0; padding-bottom: .75rem; border-bottom: 5px double var(--ink); }
.subject { margin: 0; padding: .55rem 0; border-bottom: 1px solid var(--ink); font-size: .9rem;
  font-style: italic; color: var(--grey); }
.subject code { font-style: normal; color: var(--ink); }

/* The verdict */
.top { padding-top: 2.5rem; }
.verdict { font-size: clamp(2.6rem, 7.5vw, 5.25rem); font-weight: 400; line-height: 1.03;
  letter-spacing: -.02em; margin: 0 0 1.25rem; text-wrap: balance; }
.flags { color: var(--red); }
.lede { font-size: 1.4rem; line-height: 1.45; max-width: 40rem; margin-bottom: .75rem; }
.scope, .scope-note { color: var(--grey); max-width: 40rem; }
.scope { font-style: italic; margin-bottom: .5rem; }
.scope-note { font-size: .9rem; }
.scope-note strong { color: var(--ink); }

/* The eight checks: two columns filled top to bottom, hairlines between */
.strip { margin-top: 2.75rem; }
.strip ol { position: relative; list-style: none; margin: 0; padding: 0; display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); grid-template-rows: repeat(var(--rows, 4), auto);
  grid-auto-flow: column; column-gap: 3rem; border-top: 1px solid var(--ink); }
.strip ol::before { content: ""; position: absolute; top: 0; bottom: 0; left: 50%;
  border-left: 1px solid var(--hair); }
.strip li { margin: 0; border-bottom: 1px solid var(--hair); }
.strip a { display: grid; grid-template-columns: 1.9rem minmax(0, 1fr); padding: .8rem 0 .85rem;
  color: var(--grey); text-decoration: none; }
.strip a:hover .cell-name { text-decoration: underline; }
.cell-name { font-size: 1.05rem; line-height: 1.3; }
.cell-result { grid-column: 2; font-size: .9rem; margin-top: .4rem; }

/* How a result reads, in the strip and on each check: a short rule above the word */
.cell-result::before, .result::before { content: ""; display: block; width: 1.75rem;
  margin-bottom: .3rem; border-top: 2px solid transparent; }
.is-fail .cell-num, .is-fail .cell-name { color: var(--ink); font-weight: 700; }
.is-fail .cell-result, .is-fail .result { color: var(--red); }
.is-fail .cell-result::before, .is-fail .result::before { border-top-color: var(--red); }
.is-hand a, .is-hand .result { color: var(--ink); font-style: italic; }
.is-hand .cell-result::before, .is-hand .result::before { border-top: 2px dashed var(--ink); }
.is-pass .result, .is-na .result { color: var(--grey); }

/* What the scan found, beside what to fix */
.body { margin-top: 3rem; }
.body.has-fixes { display: grid; grid-template-columns: minmax(0, 3fr) minmax(0, 2fr); }
.body.has-fixes .summary { padding-right: 2.5rem; }
.body.has-fixes .fixes { padding-left: 2.5rem; border-left: 1px solid var(--hair); }
.body:not(.has-fixes) .summary p { max-width: 42rem; }
.body h2 { font-size: 1.3rem; font-weight: 700; padding-top: .65rem; margin-bottom: .9rem;
  border-top: 1px solid var(--ink); }
.fixes ol { padding-left: 1.5rem; }
.fixes li { margin-bottom: .6rem; }

/* Footer band: three columns between a double rule and a rule */
.context { margin-top: 3.5rem; padding-top: .9rem; border-top: 5px double var(--ink); }
.context h2 { font-size: .95rem; font-weight: 400; font-style: italic; color: var(--grey); margin-bottom: .9rem; }
.context dl { display: grid; grid-template-columns: repeat(3, minmax(0, 1fr)); margin: 0;
  padding-bottom: 1.25rem; border-bottom: 1px solid var(--ink); }
.context dl > div { padding: 0 1.5rem; }
.context dl > div:first-child { padding-left: 0; }
.context dl > div:last-child { padding-right: 0; }
.context dl > div + div { border-left: 1px solid var(--hair); }
.context dt { font-weight: 700; margin-bottom: .3rem; }
.context dd { margin: 0; font-size: .9rem; line-height: 1.55; }

/* Inside pages: every check in full, then the details */
.checks > h2, .details > h2 { font-size: 1.6rem; font-weight: 700; margin: 4rem 0 .75rem;
  padding-top: .7rem; border-top: 1px solid var(--ink); }
.note { color: var(--grey); font-size: .9rem; font-style: italic; max-width: 44rem; }
.check { display: grid; grid-template-columns: minmax(0, 15rem) minmax(0, 1fr); column-gap: 2.5rem;
  border-top: 1px solid var(--hair); padding: 1.4rem 0 .6rem; scroll-margin-top: 1rem; }
.check > * { grid-column: 2; max-width: 42rem; }
.check-head { grid-column: 1; grid-row: 1 / span 20; }
.check h3 { font-size: 1.2rem; font-weight: 400; margin-bottom: .6rem; }
.check.is-fail h3 { font-weight: 700; }
.check.is-hand h3 { font-style: italic; }
.check.is-pass h3, .check.is-na h3 { color: var(--grey); }
.check-num { color: var(--grey); }
.result { margin: 0; font-size: .9rem; }
.finding { font-size: 1.15rem; margin: 0; }
.check h4 { font-size: .95rem; font-weight: 400; font-style: italic; color: var(--grey); margin: 1.1rem 0 .25rem; }
.evidence li::marker { color: var(--grey); }
.law { margin-bottom: .25rem; }
.ref { color: var(--grey); font-size: .85rem; }

.details h3 { font-size: 1.2rem; margin: 2rem 0 .5rem; }
.details > ul { max-width: 44rem; }
details { border-top: 1px solid var(--hair); }
details:last-of-type { border-bottom: 1px solid var(--hair); }
summary { cursor: pointer; padding: .7rem 0; font-weight: 700; }
.table-wrap { overflow-x: auto; margin-bottom: 1rem; }
table { border-collapse: collapse; width: 100%; font-size: .85rem; }
th, td { text-align: left; padding: .4rem 1.2rem .4rem 0; border-bottom: 1px solid var(--hair); vertical-align: top; }
th { font-weight: 400; font-style: italic; color: var(--grey); border-bottom-color: var(--ink); }
.scan div { display: grid; grid-template-columns: 9rem minmax(0, 1fr); gap: 1rem; padding: .45rem 0;
  border-bottom: 1px solid var(--hair); }
.scan dt { font-style: italic; color: var(--grey); }
.scan dd { margin: 0; }
footer { margin-top: 3rem; padding-top: .8rem; border-top: 1px solid var(--ink); text-align: center;
  color: var(--grey); font-size: .85rem; font-style: italic; }

@media (min-width: 40rem) { .flags { white-space: nowrap; } }
@media (max-width: 48rem) {
  .check { display: block; }
  .check-head { margin-bottom: .6rem; }
}
@media (max-width: 40rem) {
  body { font-size: 17px; }
  main { padding: 1.5rem 1rem 3rem; }
  .body.has-fixes { display: block; }
  .body.has-fixes .summary { padding-right: 0; }
  .body.has-fixes .fixes { padding-left: 0; border-left: 0; margin-top: 2rem; }
  .context dl { grid-template-columns: 1fr; }
  .context dl > div { padding: 0; }
  .context dl > div + div { border-left: 0; border-top: 1px solid var(--hair); margin-top: .9rem; padding-top: .9rem; }
  .scan div { grid-template-columns: 1fr; gap: 0; }
}
@media (max-width: 34rem) {
  .strip ol { grid-template-columns: minmax(0, 1fr); grid-template-rows: none; grid-auto-flow: row; }
  .strip ol::before { display: none; }
}
@media print {
  html { background: none; }
  body { font-size: 10.5pt; }
  main { max-width: none; padding: 0; }
  .flags, .is-fail .cell-result, .is-fail .result { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  .checks { break-before: page; }
  .strip li, .check, .context dl > div { break-inside: avoid; }
  a { text-decoration: none; }
}
"""
