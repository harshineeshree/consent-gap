"""Turn a site_inspect browser report into a DPDP consent report in Markdown.

A page-load scan can show three things: whether tracking starts before
consent, whether a notice is shown, and whether visitors can refuse. Those
get a PASS or FAIL with the evidence. The duties a scan cannot observe are
listed as CHECK BY HAND with what to look for.

References are to the Digital Personal Data Protection Act, 2023 ("s.") and
the Digital Personal Data Protection Rules, 2025 ("Rule").
"""

from __future__ import annotations

import re
import urllib.parse
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime

from policy import BLANK_PAGE_WORDS, NOTICE_TOPICS, PRIVACY_EMAIL

# The notice points, worded for the site owner reading the report.
TOPICS = {"data": "what personal data you collect", "purposes": "why you use it",
          "withdraw": "how to withdraw consent", "grievance": "how to raise a grievance with you",
          "board": "how to complain to the Data Protection Board"}

PASS, FAIL, NOT_APPLICABLE, MANUAL = "PASS", "FAIL", "NOT APPLICABLE", "CHECK BY HAND"
IN_FORCE = "13 May 2027"


@dataclass
class Finding:
    title: str                   # the requirement, phrased as a test
    reference: str               # where the duty comes from
    result: str                  # PASS | FAIL | NOT APPLICABLE | CHECK BY HAND
    outcome: str                 # one line for the results table
    law: str                     # what the provision requires, in plain words
    evidence: list[str] = field(default_factory=list)  # Markdown, one bullet each


# ------------------------------------------------------------- escaping

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")


def _md(text: str) -> str:
    """Page-supplied text, shown as text: no HTML, links or emphasis."""
    text = _CONTROL.sub(" ", text).replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    return re.sub(r"([\\`*_\[\]|#])", r"\\\1", text)


def _code(text: str) -> str:
    text = _CONTROL.sub(" ", text).replace("`", "'").replace("|", "\\|")
    return f"`{text}`"


def _host(url: str | None) -> str:
    return (urllib.parse.urlsplit(url or "").hostname or url or "").lower()


def _quote_list(labels: list[str]) -> str:
    return " / ".join(f'"{_md(label)}"' for label in labels)


def _and(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " and " + items[-1]


def _or(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def _n(count: int, word: str) -> str:
    return f"{count} {word}" + ("" if count == 1 else "s")


def _who_set(cookies) -> str:
    third = sum(c.third_party for c in cookies)
    by_script = sum(c.source == "javascript" for c in cookies)
    parts = [f"{third} belong to third parties" if third else "All are first-party",
             f"{by_script} were set by scripts on your page" if by_script else None,
             f"{len(cookies) - by_script} by server responses" if by_script < len(cookies) else None]
    return "; ".join(p for p in parts if p) + "."


# --------------------------------------------------------------- checks

def _blank(r) -> bool:
    """The page showed almost no text: probably a block, so absences prove nothing."""
    return r.mode == "browser" and r.page_words is not None and r.page_words < BLANK_PAGE_WORDS


def _blank_evidence(r) -> str:
    return (f"Your page showed the scanner only {r.page_words} words of text, which usually "
            "means your site blocked the automated browser. Seeing no tracking or banner on such "
            "a page proves nothing; run the scan again or check by hand.")


def _tracking(r) -> Finding:
    law = ("Personal data may be processed only with the person's consent or for a "
           "legitimate use the Act lists (s.4(1)). Consent must be free, specific, informed, "
           "unconditional and given by a clear affirmative action (s.6(1)). None of the "
           "legitimate uses in s.7 covers analytics or advertising, so tracking has to wait "
           "for consent.")
    title, ref = "No tracking before consent", "s.4(1), s.6(1)"
    tracking = [c for c in r.cookies if c.tracking_without_consent]
    unknown = [c for c in r.cookies if c.category is None]
    unknown_third = [c for c in unknown if c.third_party]

    if tracking:
        vendors = Counter(c.vendor for c in tracking)
        named = ", ".join(f"{_md(v)} ({n})" for v, n in vendors.most_common(8))
        evidence = [
            f"{len(tracking)} of the {len(r.cookies)} cookies set during the visit are analytics "
            "or advertising cookies. Nothing had been clicked, so no consent had been given.",
            f"They come from {len(vendors)} companies: {named}"
            + (", and others." if len(vendors) > 8 else "."),
            _who_set(tracking),
            "Appendix A lists every one.",
        ]
        if unknown:
            evidence.append(f"{len(unknown)} more " + ("cookie is" if len(unknown) == 1 else
                                                       "cookies are")
                            + " not in the cookie lists and were not counted (Appendix B).")
        return Finding(title, ref, FAIL,
                       f"{_n(len(tracking), 'tracking cookie')} from "
                       f"{len(vendors)} compan{'y' if len(vendors) == 1 else 'ies'} set "
                       "before any choice", law, evidence)

    if r.mode != "browser":
        return Finding(title, ref, MANUAL, "not tested: the scan did not run a browser", law,
                       ["A static fetch cannot see cookies set by scripts. Run with --browser."])
    if _blank(r):
        return Finding(title, ref, MANUAL, "your page showed almost no content; possibly blocked", law,
                       [_blank_evidence(r)])

    evidence = [f"None of the {_n(len(r.cookies), 'cookie')} set during the visit is a known "
                "analytics or advertising cookie." if r.cookies else
                "No cookies were set during the visit."]
    if unknown_third:
        evidence.append(f"{len(unknown_third)} third-party cookies are not in the cookie lists "
                        "(Appendix B). Third-party cookies are often trackers, so look them up "
                        "before relying on this result.")
        return Finding(title, ref, MANUAL,
                       f"no known tracking cookies, but {len(unknown_third)} unidentified "
                       "third-party cookies", law, evidence)
    if unknown:
        evidence.append(f"{_n(len(unknown), 'first-party cookie')} "
                        + ("is" if len(unknown) == 1 else "are")
                        + " not in the cookie lists (Appendix B).")
    return Finding(title, ref, PASS, "no known tracking cookies before any choice", law, evidence)


def _notice(r, tracking: Finding) -> Finding:
    law = ("A request for consent must come with or after a notice telling the person what "
           "personal data is collected and why, how to withdraw consent and raise grievances, "
           "and how to complain to the Data Protection Board (s.5(1)). The Rules require that "
           "notice to stand on its own, in clear and plain language (Rule 3).")
    title, ref = "Notice shown before tracking starts", "s.5(1), Rule 3"
    check = r.consent
    if check is None:
        return Finding(title, ref, MANUAL, "not tested: the scan did not run a browser", law)

    if check.banner:
        where = "on your page" if check.frame is None else f"in an iframe from {_md(_host(check.frame))}"
        evidence = [f"A consent banner was on screen {where} before anything was clicked"
                    + (", shown over your page." if check.overlay else ".")]
        if check.text:
            evidence.append(f"It begins: \"{_md(check.text[:300])}\"")
        if tracking.result == FAIL:
            evidence.append("Tracking had already started while it was waiting for an answer "
                            "(requirement 1).")
        evidence.append("Whether the notice says everything s.5(1) requires is requirement 4.")
        return Finding(title, ref, PASS, "consent banner shown on page load", law, evidence)

    if _blank(r):
        return Finding(title, ref, MANUAL, "your page showed almost no content; possibly blocked", law,
                       [_blank_evidence(r)])
    evidence = ["No consent banner or other notice was visible after your page had loaded and "
                "the network had gone quiet."]
    if check.cmp:
        evidence.append(f"Your page loads a consent manager ({_md(check.cmp)}), but it showed "
                        "nothing.")
    if check.tcf and check.tcf.get("gdprApplies") is False:
        evidence.append("Asked through the IAB TCF interface, the consent manager said GDPR does "
                        "not apply to this visitor, which is why it stayed hidden. DPDP has its "
                        "own consent rule and no such exception.")
    if tracking.result == FAIL:
        return Finding(title, ref, FAIL, "no banner or notice, yet tracking started", law, evidence)
    if tracking.result == MANUAL:
        return Finding(title, ref, MANUAL, "no banner; depends on the unidentified cookies",
                       law, evidence)
    evidence.append("No tracking was seen, so nothing on page load needed a notice.")
    return Finding(title, ref, PASS, "no tracking that needed a notice", law, evidence)


def _refuse(r, tracking: Finding) -> Finding:
    law = ("Consent must be free and unconditional (s.6(1)), so refusing has to be a real "
           "option. The Act also requires withdrawing consent to be as easy as giving it "
           "(s.6(4)).")
    title, ref = "Visitors can refuse as easily as accept", "s.6(1), s.6(4)"
    check = r.consent
    if check is None:
        return Finding(title, ref, MANUAL, "not tested: the scan did not run a browser", law)

    if not check.banner and _blank(r):
        return Finding(title, ref, MANUAL, "your page showed almost no content; possibly blocked", law,
                       [_blank_evidence(r)])
    if not check.banner:
        if tracking.result == FAIL:
            return Finding(title, ref, FAIL, "no banner, so no way to refuse the tracking", law,
                           ["No banner appeared, so visitors had no way to refuse the tracking "
                            "in requirement 1."])
        if tracking.result == MANUAL:
            return Finding(title, ref, MANUAL, "no banner; depends on the unidentified cookies",
                           law)
        return Finding(title, ref, NOT_APPLICABLE, "no banner and no tracking", law,
                       ["No consent was requested and no tracking was seen."])

    buttons = [f"{kind} {_quote_list(labels)}" for kind, labels in
               (("accept", check.accept), ("reject", check.reject), ("settings", check.settings))
               if labels]
    found = f"Buttons found on your banner: {'; '.join(buttons)}." if buttons else None
    if check.reject:
        return Finding(title, ref, PASS, "your banner has a reject option", law,
                       [found, "Whether it is as prominent as the accept button (size, colour, "
                               "position) needs a person to judge."])
    if check.accept:
        return Finding(title, ref, FAIL, "accept button but no way to refuse on your banner", law,
                       [found, "No button to refuse was found next to the accept button. "
                               "Refusing takes extra steps through settings, if it is possible "
                               "at all."])
    return Finding(title, ref, MANUAL, "banner found, but its buttons could not be read", law,
                   ["The banner was recognised from the consent manager's markup, but its "
                    "buttons could not be read (they may be in a closed shadow root)."])


# What the policy check can and cannot settle. A policy that never mentions a
# point fails it; one that mentions every point passes the text test, which says
# nothing about clarity or prominence, so the evidence quotes what was found.

_SHORT = {"data": "data collected", "purposes": "purposes", "withdraw": "withdrawal",
          "grievance": "grievance route", "board": "Data Protection Board"}
_LANGUAGE_NAMES = {"de": "German", "fr": "French", "es": "Spanish", "it": "Italian", "nl": "Dutch",
                   "pt": "Portuguese", "ja": "Japanese", "zh": "Chinese", "ko": "Korean",
                   "ru": "Russian", "pl": "Polish", "sv": "Swedish", "da": "Danish", "fi": "Finnish",
                   "no": "Norwegian", "nb": "Norwegian", "tr": "Turkish", "ar": "Arabic",
                   "id": "Indonesian", "th": "Thai", "vi": "Vietnamese", "cs": "Czech",
                   "el": "Greek", "he": "Hebrew", "hu": "Hungarian", "ro": "Romanian", "uk": "Ukrainian"}


def _policy_unread(p) -> tuple[str, list[str]] | None:
    """The outcome and evidence when the policy check has nothing to go on."""
    if not p.found and p.problem:
        return ("your page showed no content to search for a policy link",
                [f"No privacy policy link could be looked for: {_md(p.problem)}. Your site may "
                 "block automated browsers. Check by hand."])
    if not p.found:
        return ("no privacy policy link found on your page",
                ["No link to a privacy policy was found on your page or in its iframes. If "
                 "there is none, your page gives visitors no notice at all."])
    if not p.read:
        return ("your privacy policy could not be read automatically",
                [f"Your privacy policy link \"{_md(p.link_text or '')}\" points to "
                 f"{_code(p.link_url or '')}, but {_md(p.problem or 'it could not be read')}. "
                 "Read it by hand."])
    return None


def _not_english(p) -> tuple[str, list[str]] | None:
    if p.english:
        return None
    language = _language_name(p.lang) if p.lang else "a language other than English"
    return (f"your policy is in {language}; read it by hand",
            [_source(p), f"Your policy is in {language}. The text checks read English only, so a "
             "person needs to read it for these points."])


def _source(p) -> str:
    via = " (the link led to a summary page, which linked to this)" if p.followed else ""
    return (f"Policy read: {_code(p.url or '')}{via}, {p.words:,} words, found through the link "
            f"\"{_md(p.link_text or '')}\" on your page.")


def _quote(text: str | None) -> str:
    return f"\"{_md(text)}\"" if text else ""


def _language_name(code: str) -> str:
    base = code.lower().split("-")[0]
    return _LANGUAGE_NAMES.get(base, f'the language coded "{_md(code)}"')


def _contents(r) -> Finding:
    title, ref = "The notice says everything required", "s.5(1), s.6(3), Rule 3"
    law = ("The notice must say what personal data is collected and for which purposes, how to "
           "withdraw consent (s.6(4)) and seek redress of grievances (s.13), and how to complain "
           "to the Data Protection Board (s.5(1)). It must stand on its own in clear and plain "
           "language (s.6(3), Rule 3).")
    p, check_ = r.policy, r.consent
    if p is None or (unread := _policy_unread(p) or _not_english(p)):
        outcome, evidence = unread if p is not None else (
            "read your banner and its linked notice",
            ["Open your banner and its linked privacy notice, and check each of those points "
             "is covered in plain language."])
        if check_ is not None and check_.text:
            evidence.append(f"Start of your banner text, for reference: {_quote(check_.text[:300])}")
        return Finding(title, ref, MANUAL, outcome, law, evidence)

    evidence = [_source(p)]
    for key in NOTICE_TOPICS:
        quote = p.topics.get(key)
        evidence.append(f"{TOPICS[key][0].upper() + TOPICS[key][1:]}: "
                        + (f"covered, for example {_quote(quote)}" if quote else "**not found**"))
    if not p.topics.get("withdraw") and p.topics.get("opt_out"):
        evidence.append(f"Your policy explains opting out, for example {_quote(p.topics['opt_out'])}, but "
                        "never how to withdraw consent, which is what s.6(4) and s.5(1) ask for.")
    if not p.topics.get("board") and p.regulators:
        evidence.append(f"For complaints your policy names {_and([_md(x) for x in p.regulators])}, but "
                        "not India's Data Protection Board.")
    missing = [k for k in NOTICE_TOPICS if not p.topics.get(k)]
    if missing:
        evidence.append("A point counts as not found only when no wording of it appears anywhere "
                        "in your policy, collapsed sections included.")
        return Finding(title, ref, FAIL, "your policy lacks: " + ", ".join(_SHORT[k] for k in missing),
                       law, evidence)
    evidence.append("Each point is mentioned. Whether the notice is clear, plain and itemised, "
                    "and reachable from the consent request, needs a person to judge.")
    return Finding(title, ref, PASS, "your policy covers all five points", law, evidence)


def _language(r) -> Finding:
    title, ref = "Notice offered in English or a scheduled language", "s.5(3), s.6(3)"
    law = ("Visitors must have the option to read the notice and the consent request in English "
           "or a language listed in the Eighth Schedule to the Constitution.")
    p = r.policy
    if p is None or (unread := _policy_unread(p)):
        outcome, evidence = unread if p is not None else (
            "check the language options", ["Check your banner and notice for a language choice."])
        return Finding(title, ref, MANUAL, outcome, law, evidence)

    langs = p.languages
    scheduled = [x for x in langs if x != "English"]
    if scheduled:
        return Finding(title, ref, PASS, f"your policy is offered in {_and(langs)}", law,
                       [f"Your policy is offered in {_and(langs)}, from its language markup and "
                        "language links.",
                        "Check that your consent banner offers the same choice (s.6(3))."])
    if "English" in langs:
        return Finding(title, ref, MANUAL, "your policy is in English only; decide if that is enough",
                       law, ["Your policy is in English, and no scheduled Indian language was offered.",
                        "s.5(3) gives the option of English or any Eighth Schedule language. "
                        "Whether English alone meets it is not settled, so a person should decide."])
    if p.lang:
        name = _language_name(p.lang)
        return Finding(title, ref, FAIL, f"your policy is only in {name}", law,
                       [f"Your policy page is in {name} (lang=\"{_md(p.lang)}\") and links to no "
                        "English or scheduled-language version.",
                        "Your visitors in India cannot read the notice in English or any scheduled "
                        "language."])
    return Finding(title, ref, MANUAL, "your policy's language could not be detected", law,
                   ["Your policy page does not declare its language and links to no language "
                    "versions. Check by hand."])


def _withdraw(r) -> Finding:
    title, ref = "Withdrawing is as easy as consenting", "s.6(4)"
    law = "Withdrawing consent must be as easy as giving it."
    p, check_ = r.policy, r.consent
    if p is None:
        return Finding(title, ref, MANUAL, "accept, then try to withdraw", law,
                       ["Accept, then check that a link reopens the choices and that withdrawing "
                        "takes no more steps than accepting did."])
    evidence = [f"Your page has a lasting \"{_md(p.settings_control)}\" control outside the banner, "
                "so the choices can be reopened." if p.settings_control else
                "No cookie or privacy settings link was found on your page outside the banner."]
    read = p.read and p.english
    explains = p.topics.get("withdraw") if read else None
    if read:
        evidence.append(f"Your policy explains withdrawal: {_quote(explains)}" if explains else
                        "Your privacy policy does not explain how to withdraw consent.")
    asks = check_ is not None and check_.banner
    if not asks:
        evidence.append("No consent was asked for on page load, so there was nothing to withdraw "
                        "here. Check withdrawal wherever your site does collect consent, such as at "
                        "sign-up.")
        return Finding(title, ref, MANUAL, "no consent asked on page load; check where it is "
                       "collected", law, evidence)
    if not p.settings_control and read and not explains:
        evidence.append("Once a visitor accepts, nothing on your page or in your policy shows how to "
                        "take that back.")
        return Finding(title, ref, FAIL, "no settings link, and your policy does not explain "
                       "withdrawal", law, evidence)
    evidence.append("Whether withdrawing takes no more effort than accepting needs a person: "
                    "accept, then withdraw.")
    outcome = ("settings link found; accept, then try to withdraw" if p.settings_control
               else "accept, then try to withdraw")
    return Finding(title, ref, MANUAL, outcome, law, evidence)


def _contact(r) -> Finding:
    title, ref = "Contact for privacy questions and complaints", "s.6(3), s.8(9), s.8(10)"
    law = ("Your consent request must give contact details of a Data Protection Officer or "
           "another authorised person (s.6(3)). You must also publish that contact (s.8(9)) and "
           "run an effective grievance mechanism (s.8(10)).")
    p = r.policy
    if p is None or (unread := _policy_unread(p) or _not_english(p)):
        outcome, evidence = unread if p is not None else (
            "look for the contact and grievance details",
            ["Check your banner and privacy notice for a named contact and a way to raise "
             "complaints."])
        return Finding(title, ref, MANUAL, outcome, law, evidence)

    named = p.topics.get("contact")
    privacy_emails = [e for e in p.emails if PRIVACY_EMAIL.match(e)]
    grievance = p.topics.get("grievance")
    reach = bool(p.emails) or p.contact_route
    evidence = [_source(p)]
    if named:
        evidence.append(f"Privacy contact: {_quote(named)}")
    elif privacy_emails:
        evidence.append(f"Privacy contact: the address {_md(privacy_emails[0])}")
    else:
        evidence.append("Privacy contact: **not found** (no Data Protection Officer, grievance "
                        "officer, privacy team or privacy email address).")
    evidence.append("Ways to reach it: " + (", ".join(_md(e) for e in p.emails) if p.emails else
                                            "a contact form or \"contact us\" link" if reach else
                                            "**none found**"))
    evidence.append(f"Grievances: {_quote(grievance)}" if grievance else
                    "Grievances: **not found**; your policy gives visitors no way to complain to "
                    "you directly.")
    missing = [what for what, ok in (("privacy contact", named or privacy_emails),
                                     ("way to reach it", reach), ("grievance route", grievance))
               if not ok]
    if missing:
        return Finding(title, ref, FAIL, "your policy lacks: " + ", ".join(missing), law, evidence)
    evidence.append("s.6(3) also wants the contact in the consent request itself, and whether the "
                    "grievance mechanism is effective needs a person to judge.")
    return Finding(title, ref, PASS, "privacy contact and grievance route published", law, evidence)


def _children(r, tracking: Finding) -> Finding:
    title, ref = "No tracking or targeted ads aimed at children", "s.9(1), s.9(3)"
    law = ("Children's data needs verifiable parental consent (s.9(1)); tracking, behavioural "
           "monitoring and targeted advertising directed at children are banned (s.9(3)). A "
           "child is anyone under 18 (s.2(f)).")
    evidence = ["Decide whether children use your site. If they do, tracking, behavioural "
                "monitoring and targeted advertising aimed at them are banned outright, and "
                "processing their data needs verifiable parental consent."]
    outcome = "decide whether children use your site"
    if tracking.result == FAIL:
        evidence.append(f"This scan found {sum(c.tracking_without_consent for c in r.cookies)} "
                        "tracking cookies; on a site children use, those would fall under the "
                        "s.9(3) ban. Breaching the children's provisions carries a penalty of up "
                        "to ₹200 crore (Schedule, item 3).")
    p = r.policy
    if p is not None and p.read and p.english:
        quote = p.topics.get("children")
        evidence.append(f"What your policy says about children: {_quote(quote)}" if quote else
                        "Your privacy policy does not mention children.")
        if p.child_ages and min(p.child_ages) < 18:
            ages = _and([str(a) for a in p.child_ages])
            evidence.append(f"Your policy's age limit is {ages}. Under DPDP a child is anyone "
                            "under 18, so for India that limit is too low.")
            outcome += f"; your policy uses age {ages}, DPDP uses 18"
        if quote and not p.topics.get("parental"):
            evidence.append("Your policy does not mention parental consent.")
    return Finding(title, ref, MANUAL, outcome, law, evidence)


def check(r) -> list[Finding]:
    tracking = _tracking(r)
    return [tracking, _notice(r, tracking), _refuse(r, tracking), _contents(r), _language(r),
            _withdraw(r), _contact(r), _children(r, tracking)]


# --------------------------------------------------------------- report

def tally(findings: list[Finding]) -> tuple[int, int, int, int]:
    """(automated flags, checks that need a person, passed, not applicable)."""
    counts = Counter(f.result for f in findings)
    return counts[FAIL], counts[MANUAL], counts[PASS], counts[NOT_APPLICABLE]


def flags_text(flags: int) -> str:
    return "no automated flags" if flags == 0 else _n(flags, "automated flag")


def people_text(manual: int) -> str:
    if manual == 0:
        return "no checks need a person to look"
    return f"{_n(manual, 'check')} {'needs' if manual == 1 else 'need'} a person to look"


def others_text(passed: int, not_applicable: int) -> str:
    parts = ([f"{_n(passed, 'check')} passed"] if passed else []) + (
        [f"{not_applicable} did not apply"] if not_applicable else [])
    return (" and ".join(parts) + ".") if parts else ""


def count_line(findings: list[Finding]) -> str:
    """The counts in one line, for the terminal."""
    flags, manual, passed, not_applicable = tally(findings)
    parts = [flags_text(flags), f"{passed} passed"]
    if not_applicable:
        parts.append(f"{not_applicable} not applicable")
    parts.append(f"{manual} {'needs' if manual == 1 else 'need'} a person to look")
    return ", ".join(parts) + "."


def _policy_summary(r, findings: list[Finding]) -> tuple[str | None, list[str]]:
    p = r.policy
    if p is None:
        return None, []
    if not p.found and p.problem:
        return None, []  # the blank page is already explained
    if not p.found:
        return ("No link to a privacy policy was found on your page, so the notice checks need a "
                "person."), ["Link your privacy notice from every page and from the consent banner."]
    if not p.read:
        why = f" ({_md(p.problem)})" if p.problem else ""
        return (f"Your privacy policy could not be read automatically{why}, so the notice checks "
                "need a person."), []
    contents, language, withdraw, contact = findings[3:7]
    sentences, fixes = [], []
    if not p.english and language.result != FAIL:
        return ("Your privacy policy is not in English, so the notice checks need a person to "
                "read it."), []

    def subject():
        return "It" if sentences else "Your privacy policy"

    missing = [k for k in NOTICE_TOPICS if not p.topics.get(k)] if contents.result == FAIL else []
    if missing:
        sentences.append(f"{subject()} does not say {_or([TOPICS[k] for k in missing])}.")
        fixes.append(f"Add to your privacy notice {_and([TOPICS[k] for k in missing])}.")
    if language.result == FAIL:
        sentences.append(f"{subject()} is only in {_language_name(p.lang)}.")
        fixes.append("Offer your notice in English or a language of the Eighth Schedule.")
    if contact.result == FAIL:
        gaps = {"privacy contact": "names no privacy contact",
                "way to reach it": "gives no way to reach your privacy contact"}
        if "grievance" not in missing:
            gaps["grievance route"] = "gives visitors no way to raise a grievance with you"
        for key, text in gaps.items():
            if key in contact.outcome:
                sentences.append(f"{subject()} {text}.")
        fixes.append("Publish a contact for privacy questions (a Data Protection Officer or "
                     "another authorised person) and a way to raise grievances.")
    if withdraw.result == FAIL:
        sentences.append("Once visitors accept, your page offers no lasting link to change that "
                         "choice, and your policy does not explain how to withdraw consent.")
        fixes.append("Add a lasting link, such as \"Cookie settings\" in your footer, that reopens "
                     "the choices.")
    return (" ".join(sentences) or None), fixes


def summary_parts(r, findings: list[Finding]) -> tuple[list[str], list[str]]:
    """The plain-English summary as paragraphs, and the fixes, both in inline Markdown.
    Both speak to the site owner about the one page that was scanned."""
    tracking_f, notice_f, refuse_f = findings[:3]
    tracking = [c for c in r.cookies if c.tracking_without_consent]
    check_ = r.consent
    paragraphs, fixes = [], []

    if tracking_f.result == FAIL:
        vendors = Counter(c.vendor for c in tracking)
        names = _and([_md(v) for v, _ in vendors.most_common(5)])
        companies = (f"{len(vendors)} companies ({names})" if len(vendors) <= 5
                     else f"{len(vendors)} companies, including {names},")
        if len(vendors) == 1:
            companies = names
        text = ("Your page starts tracking visitors before asking for their consent. As soon as "
                f"it loaded, it set {_n(len(tracking), 'tracking cookie')} from {companies} "
                "without anything being clicked.")
        fixes.append("Hold back analytics and advertising tags until the visitor agrees.")
        if check_ is not None and not check_.banner:
            text += " No cookie banner or consent request appeared at all."
            if check_.tcf and check_.tcf.get("gdprApplies") is False:
                tool = f" ({_md(check_.cmp)})" if check_.cmp else ""
                text += (f" Your consent tool{tool} decided that GDPR does not apply to this "
                         "visitor and stayed hidden. DPDP has no such exception: if your visitors "
                         "in India get the same treatment, they are tracked with no notice and no "
                         "choice.")
                fixes.append("Set your consent tool to ask visitors in India too, not only those "
                             "covered by GDPR.")
            else:
                fixes.append("Show a consent notice before any tracking starts, saying what data "
                             "you collect and why.")
        elif check_ is not None:
            text += " Your consent banner does appear, but the tracking has already started by then."
        paragraphs.append(text)

    if check_ is not None and check_.banner and refuse_f.result == FAIL:
        offer = f"{_quote_list(check_.accept)} with no way to refuse, so visitors cannot freely say no."
        if tracking_f.result == FAIL:
            paragraphs.append(f"Your banner offers {offer}")
        else:
            paragraphs.append("Your page set no known tracking cookies on first load and shows a "
                              f"consent banner, but the banner offers {offer}")
        fixes.append("Add a reject button to your banner that is as easy to use as accept.")

    automated = findings[:3]
    if _blank(r):
        paragraphs.append(f"Your page showed the scanner only {r.page_words} words of text, which "
                          "usually means your site blocked it. Most checks below could not be "
                          "judged; run the scan again or check your page by hand.")
    elif not any(f.result == FAIL for f in automated):
        if all(f.result in (PASS, NOT_APPLICABLE) for f in automated):
            paragraphs.append("On first load, your page set no known tracking cookies"
                              + (" and showed a consent banner with a reject option"
                                 if check_ is not None and check_.banner and check_.reject
                                 else "") + ".")
        else:
            paragraphs.append("Your page set no known tracking cookies on first load, but some "
                              "checks could not be settled; see the results below.")

    blocks = [" ".join(paragraphs)] if paragraphs else []
    text, policy_fixes = _policy_summary(r, findings)
    if text:
        blocks.append(text)
    fixes += policy_fixes
    if not any(f.result == FAIL for f in findings) and not _blank(r):
        blocks[-1:] = [" ".join(blocks[-1:] + ["No automated check flagged anything."])]
    return blocks, fixes


def _summary(r, findings: list[Finding]) -> list[str]:
    blocks, fixes = summary_parts(r, findings)
    flags, manual, passed, not_applicable = tally(findings)
    others = others_text(passed, not_applicable)
    tally_line = (f"**Your page has {flags_text(flags)}, and {people_text(manual)}.**"
                  + (f" {others}" if others else "") + " This covers one page, scanned once.")
    lines = [line for block in blocks for line in (block, "")]
    if fixes:
        lines += ["What to fix:", "", *[f"- {fix}" for fix in fixes], ""]
    return lines + [tally_line]


def context_notes() -> list[tuple[str, str]]:
    """What the scan covers, when the duties apply, what breaching them costs, the disclaimer."""
    return [
        ("One page, one run", "This report covers only the page scanned, loaded once. Other pages "
         "of your site, later runs, and visitors in other countries or logged in can see different "
         "results, especially where the ads change on every load."),
        ("When this applies", "The DPDP Act applies to you if you process the personal data of "
         "people in India, including from abroad when you offer them goods or services (s.3(b)). "
         f"The notice and consent duties checked here take effect on {IN_FORCE}, 18 months after "
         "the DPDP Rules were notified in November 2025. Until then, a flag shows what you need to "
         "change by that date."),
        ("Penalties", "Breaching the notice or consent provisions can cost up to ₹50 crore "
         "(Schedule, item 7); the children's provisions up to ₹200 crore (item 3)."),
        ("Not legal advice", "This is an automated technical check, not legal advice."),
    ]


def method_notes(r) -> list[str]:
    """How the scan worked and what it cannot see."""
    return [
        "Your page was loaded once in a headless browser (Chromium) with an empty profile, so no "
        "earlier consent was stored. Nothing was clicked. The scan waited for your page to finish loading "
        "and the network to go quiet.",
        "A banner counts as shown when a visible element talks about cookies or consent and holds "
        "an accept or reject button, or when a known consent manager's markup is on screen. The "
        "page, open shadow roots and on-screen iframes are searched.",
        "Cookies are classified with the Open Cookie Database plus the lists in consent.py. "
        "Analytics and advertising cookies count as tracking. Unknown cookies are never counted "
        "as safe.",
        *(["Your privacy policy is found from your page's links (rel=\"privacy-policy\" first, then "
           "link text such as \"Privacy policy\"), opened in the same browser, and searched for "
           "each point, collapsed sections included. Finding a phrase shows a point is mentioned, "
           "not that it is explained well; a point counts as missing only when no wording of it "
           "appears."] if r.policy is not None else []),
        "One page load cannot show what happens after a choice, on other pages, when logged in, "
        "or in forms.",
    ]


def render(r, findings: list[Finding], scanned_at: datetime) -> str:
    out = ["# DPDP consent report for one page", ""]
    ended = "" if r.final_url == r.url else f", which ended at {_md(r.final_url)}"
    out += [f"- **Page scanned:** {_md(r.url)}{ended}",
            f"- **When:** {scanned_at:%Y-%m-%d %H:%M} UTC, in a single run",
            "- **How:** " + ("headless Chromium with a fresh profile; nothing was clicked"
                             if r.mode == "browser" else "static fetch without a browser"),
            "- **From:** the scanner's own location. Many sites decide by country whether to "
            "show a banner, so run this from India to see what your visitors in India get."]
    p = r.policy
    if p is not None:
        out.append("- **Privacy policy:** " + (_code(p.url or "") if p.read else
                                               f"{_code(p.link_url or '')} (not readable)" if p.found
                                               else "no link found on your page"))
    out.append("")

    out += ["## Summary", "", *_summary(r, findings), ""]
    notes = [f"> **{title}.** {text}" for title, text in context_notes()]
    out += [line for note in notes for line in (note, ">")][:-1] + [""]

    out += ["## Results", "", "| # | Requirement | DPDP reference | Result | Finding |",
            "|---|---|---|---|---|"]
    for i, f in enumerate(findings, 1):
        out.append(f"| {i} | {f.title} | {f.reference} | **{f.result}** | {f.outcome} |")
    out.append("")

    out += ["## Evidence", ""]
    for i, f in enumerate(findings, 1):
        out += [f"### {i}. {f.title}: {f.result}", "", f"*What the law requires:* {f.law}", ""]
        out += [f"- {line}" for line in f.evidence if line]
        out.append("")

    scripts = r.scripts
    third = sum(1 for s in scripts if s.third_party)
    injected = sum("injected" in s.flags for s in scripts)
    out += ["## Other observations", "",
            f"- Your page ran or loaded {_n(len(scripts), 'script')}, {third} of them from third "
            f"parties; {injected} were added by other scripts after your page arrived.",
            f"- {_n(len(r.cookies), 'cookie')} {'was' if len(r.cookies) == 1 else 'were'} set in total, "
            f"{sum(c.third_party for c in r.cookies)} of them by third parties.", ""]

    out += ["## How this was checked", "", *[f"- {note}" for note in method_notes(r)], ""]

    tracking = [c for c in r.cookies if c.tracking_without_consent]
    if tracking:
        out += ["## Appendix A: tracking cookies set before consent", "",
                "| Cookie | Company | Type | Domain | Set by |", "|---|---|---|---|---|"]
        for c in sorted(tracking, key=lambda c: (c.vendor or "", c.name)):
            set_by = "a script on your page" if c.source == "javascript" else _md(_host(c.set_by))
            out.append(f"| {_code(c.name)} | {_md(c.vendor or '')} | {c.category} | "
                       f"{_md(c.domain)} | {set_by} |")
        out.append("")
    unknown = [c for c in r.cookies if c.category is None]
    if unknown:
        out += ["## Appendix B: cookies not in the cookie lists", "",
                "| Cookie | Domain | Third-party | Set by |", "|---|---|---|---|"]
        for c in sorted(unknown, key=lambda c: (not c.third_party, c.domain, c.name)):
            set_by = "a script on your page" if c.source == "javascript" else _md(_host(c.set_by))
            out.append(f"| {_code(c.name)} | {_md(c.domain)} | "
                       f"{'yes' if c.third_party else 'no'} | {set_by} |")
        out.append("")
    return "\n".join(out)
