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
# How each result reads, with a symbol so it never depends on colour alone.
RESULTS = {
    PASS: ("pass", "✓", "Pass"),
    FAIL: ("fail", "✕", "Fail"),
    MANUAL: ("hand", "?", "Check by hand"),
    NOT_APPLICABLE: ("na", "–", "Not applicable"),
}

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

    strip = "".join(
        f"<li class=\"cell is-{RESULTS[f.result][0]}\"><a href=\"#check-{i}\">"
        f"<span class=\"cell-num\">{i}</span>"
        f"<span class=\"cell-name\">{_e(SHORT.get(f.title, f.title))}</span>"
        f"<span class=\"cell-result\"><span aria-hidden=\"true\">{RESULTS[f.result][1]}</span> "
        f"{RESULTS[f.result][2]}</span></a></li>"
        for i, f in enumerate(findings, 1))

    checks = []
    for i, f in enumerate(findings, 1):
        css, symbol, word = RESULTS[f.result]
        evidence = "".join(f"<li>{inline(line)}</li>" for line in f.evidence if line)
        checks.append(f"""
<article class="check is-{css}" id="check-{i}" aria-labelledby="check-{i}-title">
  <header class="check-head">
    <h3 id="check-{i}-title"><span class="check-num">{i}.</span> {_e(f.title)}</h3>
    <p class="result"><span aria-hidden="true">{symbol}</span> {word}</p>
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
    context = "".join(f"<div><dt>{_e(title)}</dt><dd>{inline(text)}</dd></div>"
                      for title, text in dpdp.context_notes())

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
<header class="top">
  <p class="subject">DPDP consent report for one page: <code>{_e(r.final_url)}</code></p>
  <h1 class="verdict is-{kind}">{_e(headline)}</h1>
  <p class="lede">{_e(lede)}</p>
  <p class="scope">This covers that one page, scanned once on {when}. Other pages of your site,
  and later runs, can give different results.</p>
</header>

<nav class="strip" aria-label="All checks at a glance">
  <ol>{strip}</ol>
</nav>

<section class="summary" aria-labelledby="summary-title">
  <h2 id="summary-title">What the scan found on your page</h2>
  {''.join(f'<p>{inline(block)}</p>' for block in blocks)}
</section>

{fix_list}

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
  --paper: #ffffff;
  --ink: #1f2330;
  --muted: #5a6072;
  --rule: #d9dbe3;
  --violet: #4b3aa6;      /* the violet of an Indian office rubber stamp */
  --violet-wash: #f1effa;
  --fail: #a4251c;  --fail-wash: #fbeceb;
  --pass: #1d6b3c;  --pass-wash: #e9f4ed;
  --hand: #855400;  --hand-wash: #fdf3dc;
  --na: #5a6072;    --na-wash: #eef0f4;
  --serif: "Iowan Old Style", "Charter", "Sitka Text", Cambria, Georgia, serif;
  --mono: ui-monospace, "Cascadia Mono", Consolas, "SF Mono", monospace;
}
* { box-sizing: border-box; }
html { background: var(--paper); color: var(--ink); }
body { margin: 0; font: 18px/1.6 var(--serif); font-variant-numeric: lining-nums; }
main { max-width: 46rem; margin: 0 auto; padding: 3rem 1.5rem 4rem; }
h1, h2, h3, h4 { line-height: 1.2; margin: 0; font-weight: 700; }
h2 { font-size: 1.5rem; margin: 3rem 0 1rem; padding-top: .75rem; border-top: 3px solid var(--violet); }
h3 { font-size: 1.1667rem; }
h4 { font-size: 1rem; margin: 1.25rem 0 .25rem; }
p, ul, ol, dl { margin: 0 0 1rem; }
ul, ol { padding-left: 1.4rem; }
li { margin-bottom: .4rem; }
a { color: var(--violet); }
a:focus-visible, summary:focus-visible { outline: 3px solid var(--violet); outline-offset: 2px; border-radius: 2px; }
code { font: .85em var(--mono); background: #f3f4f7; padding: .05em .3em; border-radius: 3px; overflow-wrap: anywhere; }

.subject { color: var(--muted); margin-bottom: .5rem; }
.subject strong { color: var(--ink); }
.verdict { font-size: clamp(2.25rem, 6vw, 3.33rem); letter-spacing: -.01em; margin-bottom: .75rem; }
.verdict.is-fail { color: var(--fail); }
.verdict.is-pass { color: var(--pass); }
.verdict.is-hand { color: var(--hand); }
.verdict.is-blank { color: var(--muted); }
.lede { font-size: 1.1667rem; margin-bottom: .5rem; }
.scope { color: var(--muted); }

.strip ol { list-style: none; padding: 0; margin: 2rem 0 0; display: grid; gap: .5rem;
  grid-template-columns: repeat(4, minmax(0, 1fr)); }
.strip li { margin: 0; }
.strip a { display: flex; flex-direction: column; height: 100%; padding: .6rem .7rem .7rem;
  border-top: 6px solid var(--c); background: var(--w); color: var(--ink); text-decoration: none; }
.strip a:hover .cell-name { text-decoration: underline; }
.cell-num { font-size: 1.5rem; font-weight: 700; line-height: 1; font-variant-numeric: tabular-nums; }
.cell-name { font-size: .8889rem; line-height: 1.3; margin: .35rem 0 .5rem; flex: 1; }
.cell-result { font-size: .8889rem; font-weight: 700; color: var(--c); }
.is-pass { --c: var(--pass); --w: var(--pass-wash); }
.is-fail { --c: var(--fail); --w: var(--fail-wash); }
.is-hand { --c: var(--hand); --w: var(--hand-wash); }
.is-na   { --c: var(--na);   --w: var(--na-wash); }

.fixes ol { padding-left: 1.6rem; }
.fixes li::marker { font-weight: 700; color: var(--violet); }

.context dl { background: var(--violet-wash); padding: 1rem 1.25rem; margin: 0; }
.context div + div { margin-top: .75rem; }
.context dt { font-weight: 700; }
.context dd { margin: 0; }

.note { color: var(--muted); font-size: .8889rem; }
.check { border-top: 1px solid var(--rule); padding: 1.5rem 0 .5rem; scroll-margin-top: 1rem; }
.check-head { display: flex; gap: 1rem; align-items: baseline; justify-content: space-between; }
.check-num { color: var(--muted); }
.result { flex: none; margin: 0; padding: .1rem .6rem; font-weight: 700; font-size: .8889rem;
  color: var(--c); background: var(--w); border: 1px solid var(--c); border-radius: 3px; }
.finding { font-size: 1.1667rem; margin: .5rem 0 0; }
.evidence li::marker { color: var(--c); }
.law { color: var(--muted); margin-bottom: .25rem; }
.ref { color: var(--muted); font-size: .8889rem; }

.details h3 { margin: 2rem 0 .5rem; }
details { border: 1px solid var(--rule); margin-bottom: .75rem; }
summary { cursor: pointer; padding: .6rem .9rem; font-weight: 700; }
details[open] summary { border-bottom: 1px solid var(--rule); }
.table-wrap { overflow-x: auto; }
table { border-collapse: collapse; width: 100%; font-size: .8889rem; }
th, td { text-align: left; padding: .4rem .9rem; border-bottom: 1px solid var(--rule); vertical-align: top; }
th { font-weight: 700; }
.scan div { display: grid; grid-template-columns: 9rem 1fr; gap: 1rem; padding: .4rem 0;
  border-bottom: 1px solid var(--rule); }
.scan dt { font-weight: 700; }
.scan dd { margin: 0; }
footer { margin-top: 3rem; color: var(--muted); font-size: .8889rem; }

@media (max-width: 40rem) {
  body { font-size: 17px; }
  main { padding: 2rem 1rem 3rem; }
  .strip ol { grid-template-columns: repeat(2, minmax(0, 1fr)); }
  .check-head { flex-direction: column; gap: .4rem; }
  .scan div { grid-template-columns: 1fr; gap: 0; }
}
@media print {
  body { font-size: 11pt; }
  main { max-width: none; padding: 0; }
  .strip a, .context dl, .result { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
  .check { break-inside: avoid; }
  a { color: inherit; text-decoration: none; }
}
"""
