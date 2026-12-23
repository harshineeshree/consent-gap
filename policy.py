"""Find a page's privacy policy, open it, and check what it says about the DPDP points.

Finding a phrase shows that a topic is covered, not that it is covered well.
A topic counts as missing only when none of its phrasings appears anywhere in
the policy, including sections collapsed on screen.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass, field

# Runs in the scanned page: links and buttons that look like a privacy policy
# or a privacy-settings control, plus <link rel="privacy-policy">.
LINK_JS = r"""
() => {
  const WANTED = /privacy|privacidad|datenschutz|confidential|cookie|consent|choices|do not sell|informativa|privacybeleid|integritet|गोपनीयता/i;
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();
  const up = (n) => n.parentElement || (n.parentNode && n.parentNode.host) || null;
  // Inside the consent banner: an ancestor close by also holds an accept button.
  const ACCEPT = /^(accept|agree|allow|i agree|got it|ok\b|okay|consent and|akzeptieren|zustimmen|accepter|aceptar)/i;
  const inBanner = (el) => {
    let n = el;
    for (let i = 0; i < 6; i++) {
      n = up(n);
      if (!n || n === document.body || n === document.documentElement) return false;
      for (const b of n.querySelectorAll('button, [role="button"], a')) {
        if (b !== el && ACCEPT.test(clean(b.innerText || b.textContent))) return true;
      }
    }
    return false;
  };
  const all = [];
  const walk = (root) => { for (const el of root.querySelectorAll('*')) { all.push(el); if (el.shadowRoot) walk(el.shadowRoot); } };
  walk(document);
  const links = [];
  for (const el of all) {
    const isLink = el.tagName === 'A' && el.href;
    if (!isLink && el.tagName !== 'BUTTON' && el.getAttribute('role') !== 'button') continue;
    const text = clean(el.innerText || el.textContent || el.getAttribute('aria-label') || el.title).slice(0, 120);
    const href = isLink ? String(el.href) : null;
    if (!WANTED.test(text) && !(href && WANTED.test(href))) continue;
    links.push({href, text, footer: !!el.closest('footer, [role="contentinfo"]'), inBanner: inBanner(el)});
  }
  const rel = document.querySelector('link[rel~="privacy-policy"]');
  const words = document.body ? (document.body.innerText || '').split(/\s+/).filter(Boolean).length : 0;
  return {links, relPolicy: rel ? rel.href : null, words};
}
"""

# Runs in the policy page. Takes all the text, hidden sections included, since
# policies often fold sections away; a space after each element keeps words apart.
POLICY_JS = r"""
() => {
  const lang = document.documentElement.lang || '';
  const alternates = [...document.querySelectorAll('link[rel~="alternate"][hreflang]')].map((l) => l.getAttribute('hreflang'));
  if (!document.body) return {text: '', lang, alternates, links: [], mailtos: []};
  const clone = document.body.cloneNode(true);
  clone.querySelectorAll('script, style, noscript, template, svg').forEach((e) => e.remove());
  clone.querySelectorAll('*').forEach((e) => e.append(' '));
  const links = [...document.body.querySelectorAll('a[href]')].map((a) => ({
    href: String(a.href), text: (a.innerText || a.textContent || '').replace(/\s+/g, ' ').trim().slice(0, 120)}));
  return {
    text: clone.textContent.replace(/\s+/g, ' ').trim().slice(0, 500000),
    lang, alternates,
    links: links.slice(0, 3000),
    mailtos: links.filter((l) => l.href.startsWith('mailto:')).map((l) => l.href.slice(7).split('?')[0]),
  };
}
"""

# Fewer words than this on screen usually means the site blocked the automated
# browser (an empty app shell or a bot check), not that the page has no text.
BLANK_PAGE_WORDS = 20
WORDS_JS = "() => document.body ? (document.body.innerText || '').split(/\\s+/).filter(Boolean).length : 0"

STRONG_LINK = re.compile(r"privacy (and cookies? |& cookies? )?(policy|notice|statement)|data protection "
                         r"(policy|notice)|datenschutzerkl|politique de confidentialit|"
                         r"pol[ií]tica de privacidad|गोपनीयता नीति", re.I)
WEAK_LINK = re.compile(r"privacy|datenschutz|confidentialit|privacidad|informativa|privacybeleid|"
                       r"integritet|गोपनीयता", re.I)
NOT_POLICY = re.compile(r"settings|choices|preferences|manage|options|do not sell|opt[- ]?out|"
                        r"dashboard|request|faq", re.I)
POLICY_PATH = re.compile(r"privacy|datenschutz|privacidad|confidentialit|data-protection", re.I)
HUB_LINK = re.compile(r"privacy (and cookies? |& cookies? )?(policy|notice|statement)|full (privacy )?"
                      r"(policy|notice)|read (our|the) (full )?privacy", re.I)
SETTINGS_CONTROL = re.compile(r"(cookie|privacy|consent|tracking)\s*(settings|preferences|choices|options)|"
                              r"manage (cookies|cookie|consent|privacy|preferences)|your privacy choices|"
                              r"do not sell|(change|update|withdraw) (your )?consent|"
                              r"(cookie|datenschutz|privatsph\u00e4re)-?einstellungen|"
                              r"param\u00e8tres (des )?cookies|g\u00e9rer les cookies|gestion des cookies|"
                              r"configuraci\u00f3n de (las )?cookies|impostazioni (dei )?cookie", re.I)

# The notice points of s.5(1), plus the contact and children's points.
TOPICS = {
    "data": "what personal data is collected",
    "purposes": "why it is used",
    "withdraw": "how to withdraw consent",
    "grievance": "how to raise a grievance with the site",
    "board": "how to complain to the Data Protection Board",
    "contact": "a named privacy contact",
    "children": "children's data",
    "parental": "parental consent",
}
NOTICE_TOPICS = ["data", "purposes", "withdraw", "grievance", "board"]

_PATTERNS = {
    "data": re.compile(r"\bwe(?: may| might| also| will| only| automatically| can)*"
                       r"(?: collect| obtain| receive| gather| hold)\b|"
                       r"\b(?:may|might|will) (?:collect|gather)\b|"
                       r"(?:personal (?:data|information)|information about you)[^.]{0,80}\b"
                       r"(?:we|you) (?:collect|obtain|receive|provide|give)|"
                       r"(?:personal (?:data|information)|information) (?:we|that we) collect|"
                       r"(?:personal (?:data|information)|information) collected\b|"
                       r"collection of (?:your )?(?:personal )?(?:data|information)|"
                       r"(?:categories|types|kinds) of (?:personal )?(?:data|information)", re.I),
    "purposes": re.compile(r"\bpurposes?\b|\bwe use (your |this |the |such )?(personal )?(data|information)"
                           r" (to|for)\b|why we (collect|use|process)|how we use", re.I),
    "withdraw": re.compile(r"withdraw\w*[^.]{0,40}\bconsent|\bconsent[^.]{0,40}withdraw\w*|"
                           r"revok\w*[^.]{0,40}\bconsent", re.I),
    # India's Board, not the European Data Protection Board.
    "board": re.compile(r"(?<!european )data protection board", re.I),
    "contact": re.compile(r"data protection officer|\bDPO\b|grievance officer|privacy officer|"
                          r"chief privacy|privacy team|data protection team|privacy office\b", re.I),
    "children": re.compile(r"\b(child|children|children's|minors?|kids)\b", re.I),
    "parental": re.compile(r"verifiable (parental )?consent|parental consent|consent (of|from) (a |the |"
                           r"their |your )?(parent|guardian)|parents? or (legal )?guardian", re.I),
}
_GRIEVANCE = re.compile(r"grievance|complain\w*|raise (a |any |your )?concerns?|"
                        r"\b(unhappy|not happy|dissatisfied)\b", re.I)
# ...with a way to act on it, so "we use data to handle complaints" alone does not count.
_ROUTE_WORDS = re.compile(r"contact|e-?mail|write to|reach|@|\bform\b|officer|\bteam\b|\bus\b|"
                          r"\b(raise|make|submit|refer)\b|procedure|\bpolicy\b", re.I)
_OPT_OUT = re.compile(r"\bopt(-| )?out\b|unsubscrib\w*", re.I)
# A complaint sentence about a regulator is not the site's own grievance route.
_REGULATOR_WORDS = re.compile(r"authorit|commissioner|\bboard\b|regulator|\bICO\b|\bCNIL\b|\bFTC\b", re.I)

REGULATORS = [
    (re.compile(r"information commissioner", re.I), "the UK Information Commissioner's Office"),
    (re.compile(r"\bICO\b"), "the UK Information Commissioner's Office"),
    (re.compile(r"\bCNIL\b"), "France's CNIL"),
    (re.compile(r"european data protection board|\bEDPB\b", re.I), "the European Data Protection Board"),
    (re.compile(r"data protection commission\b", re.I), "Ireland's Data Protection Commission"),
    (re.compile(r"supervisory authorit", re.I), "a GDPR supervisory authority"),
    (re.compile(r"federal trade commission|\bFTC\b"), "the US Federal Trade Commission"),
]

# The 22 languages of the Eighth Schedule to the Constitution: code -> names.
SCHEDULED_LANGUAGES = {
    "as": ("Assamese", "অসমীয়া"), "bn": ("Bengali", "বাংলা"), "brx": ("Bodo", "बड़ो"),
    "doi": ("Dogri", "डोगरी"), "gu": ("Gujarati", "ગુજરાતી"), "hi": ("Hindi", "हिन्दी", "हिंदी"),
    "kn": ("Kannada", "ಕನ್ನಡ"), "ks": ("Kashmiri", "कॉशुर", "کٲشُر"), "kok": ("Konkani", "कोंकणी"),
    "mai": ("Maithili", "मैथिली"), "ml": ("Malayalam", "മലയാളം"), "mni": ("Manipuri", "ꯃꯤꯇꯩꯂꯣꯟ"),
    "mr": ("Marathi", "मराठी"), "ne": ("Nepali", "नेपाली"), "or": ("Odia", "ଓଡ଼ିଆ"),
    "pa": ("Punjabi", "ਪੰਜਾਬੀ"), "sa": ("Sanskrit", "संस्कृतम्"), "sat": ("Santali", "ᱥᱟᱱᱛᱟᱲᱤ"),
    "sd": ("Sindhi", "سنڌي"), "ta": ("Tamil", "தமிழ்"), "te": ("Telugu", "తెలుగు"), "ur": ("Urdu", "اردو"),
}

BOT_CHECK = re.compile(r"captcha|are you (a )?(human|robot)|verify (that )?you are (a )?human|"
                       r"unusual traffic|access denied|checking your browser|just a moment", re.I)
PRIVACY_EMAIL = re.compile(r"^(privacy|dpo|data|dataprotection|data-protection|gdpr|grievance|"
                           r"legal|compliance)[\w.+-]*@", re.I)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(?:\.[\w-]+)+")
_CONTACT_ROUTE = re.compile(r"contact (us|form)|get in touch|online form|web ?form|write to us", re.I)
_AGE = re.compile(r"\b(?:under|below|younger than|less than)\s+(?:the\s+age\s+of\s+)?(\d{1,2})\b|"
                  r"\b(\d{1,2})\s*(?:years?\s+(?:of\s+age|old)|\+)", re.I)
_SENTENCE = re.compile(r"(?<=[.!?])\s+")


@dataclass
class PolicyCheck:
    found: bool                     # a privacy policy link was found on the scanned page
    link_text: str | None = None
    link_url: str | None = None     # where the link pointed
    url: str | None = None          # the page read (after a hub page, if one was followed)
    followed: bool = False          # the link led to a summary page that linked to the policy
    read: bool = False
    problem: str | None = None      # why it could not be read
    words: int = 0
    topics: dict = field(default_factory=dict)   # topic -> quote, or None when not found
    emails: list[str] = field(default_factory=list)
    contact_route: bool = False     # mentions a contact form or "contact us"
    regulators: list[str] = field(default_factory=list)  # other regulators the policy names
    child_ages: list[int] = field(default_factory=list)  # ages it gives for children
    lang: str = ""                  # the policy page's own lang attribute
    english: bool = False           # the text checks read English only
    languages: list[str] = field(default_factory=list)   # English and scheduled languages offered
    settings_control: str | None = None  # a lasting cookie or privacy settings control on the page


# ---------------------------------------------------------------- finding

def find_link(links: list[dict], rel_policy: str | None, page_url: str) -> dict | None:
    """Pick the page's privacy policy link: rel="privacy-policy" first, then by its text."""
    if rel_policy and rel_policy.startswith(("http://", "https://")):
        return {"text": 'the page\'s <link rel="privacy-policy">', "href": rel_policy}
    page = page_url.split("#")[0]
    best, best_score = None, 0
    for link in links:
        href, text = link.get("href") or "", link.get("text") or ""
        if not href.startswith(("http://", "https://")) or href.split("#")[0] == page:
            continue
        if NOT_POLICY.search(text):
            continue
        path_hint = bool(POLICY_PATH.search(urllib.parse.urlsplit(href).path))
        if STRONG_LINK.search(text):
            score = 50
        elif WEAK_LINK.search(text) and len(text) <= 40:
            score = 30
        elif path_hint and not text:
            score = 10
        else:
            continue
        score += (10 if path_hint else 0) + (5 if link.get("footer") else 0)
        # Prefer the main policy to a product's: "Privacy Policy" at /privacy over
        # "Airtel Finance Privacy Policy" at /finance/personal-loan/privacy-policy.
        depth = len([part for part in urllib.parse.urlsplit(href).path.split("/") if part])
        score -= 3 * max(0, len(text.split()) - 3) + 2 * max(0, depth - 1)
        if score > best_score:
            best, best_score = link, score
    return best


def find_settings_control(links: list[dict]) -> str | None:
    """A cookie or privacy settings control that stays on the page, such as a footer
    link. Controls inside the consent banner itself do not count."""
    for link in links:
        text = link.get("text") or ""
        if not link.get("inBanner") and len(text) <= 60 and SETTINGS_CONTROL.search(text):
            return text
    return None


# --------------------------------------------------------------- analysing

def _quote(sentence: str, match: re.Match) -> str:
    """The matched words with some context, cut at word boundaries."""
    start, end = max(0, match.start() - 90), min(len(sentence), match.end() + 130)
    while 0 < start < match.start() and not sentence[start - 1].isspace():
        start += 1
    while match.end() < end < len(sentence) and not sentence[end].isspace():
        end -= 1
    return ("..." if start else "") + sentence[start:end].strip() + ("..." if end < len(sentence) else "")


def languages(lang: str, alternates: list[str], link_texts: list[str]) -> list[str]:
    found = []

    def add(name):
        if name not in found:
            found.append(name)

    for code in [lang, *alternates]:
        base = (code or "").lower().split("-")[0]
        base = "kok" if base == "gom" else base
        if base == "en":
            add("English")
        elif base in SCHEDULED_LANGUAGES:
            add(SCHEDULED_LANGUAGES[base][0])
    for text in link_texts:
        folded = text.strip().casefold()
        if folded == "english":
            add("English")
        for name, *native in SCHEDULED_LANGUAGES.values():
            if folded == name.casefold() or text.strip() in native:
                add(name)
    return found


def analyze(text: str) -> dict:
    """What the policy text covers: a quote per topic, or None when absent."""
    sentences = _SENTENCE.split(text)
    topics = {}
    for key, pattern in _PATTERNS.items():
        topics[key] = next((_quote(s, m) for s in sentences if (m := pattern.search(s))), None)
    topics["opt_out"] = next((_quote(s, m) for s in sentences if (m := _OPT_OUT.search(s))), None)
    topics["grievance"] = next((_quote(s, m) for s in sentences
                                if (m := _GRIEVANCE.search(s)) and _ROUTE_WORDS.search(s)
                                and not _REGULATOR_WORDS.search(s)), None)

    regulators = []
    for pattern, name in REGULATORS:
        if pattern.search(text) and name not in regulators:
            regulators.append(name)
    ages = sorted({int(a or b) for s in sentences if _PATTERNS["children"].search(s)
                   for a, b in _AGE.findall(s) if 10 <= int(a or b) <= 21})
    return {"topics": topics, "regulators": regulators, "child_ages": ages,
            "contact_route": bool(_CONTACT_ROUTE.search(text))}


_COMMON_ENGLISH = re.compile(r"\b(the|and|of|to|your|we|you|is|for|with)\b", re.I)


def is_english(lang: str, text: str) -> bool:
    """From the page's lang attribute, or failing that from how much of the text is
    common English words."""
    if lang:
        return lang.lower().split("-")[0] == "en"
    words = len(text.split())
    return words > 0 and len(_COMMON_ENGLISH.findall(text)) / words > 0.12


def _emails(text: str, mailtos: list[str]) -> list[str]:
    found = []
    for email in [*mailtos, *_EMAIL.findall(text)]:
        email = email.strip().strip(".").lower()
        if email and email not in found and not re.search(r"\.(png|jpe?g|gif|svg|webp)$", email):
            found.append(email)
    return found[:3]


# ----------------------------------------------------------------- reading

def _open(context, url: str, timeout: float, error_cls, attempts: int = 2) -> dict:
    page = context.new_page()
    try:
        response = page.goto(url, wait_until="domcontentloaded", timeout=timeout * 1000)
        if response is not None and "pdf" in (response.headers.get("content-type") or ""):
            return {"problem": "it is a PDF, which this check does not read"}
        if response is not None and response.status >= 400:
            return {"problem": f"it returned HTTP {response.status}"}
        try:
            page.wait_for_load_state("networkidle", timeout=5000)
        except error_cls:
            pass  # some pages never go quiet; the text is usually there by now
        data = page.evaluate(POLICY_JS)
        if len(data["text"].split()) < 1500:  # pages that render their text late
            page.wait_for_timeout(2000)
            again = page.evaluate(POLICY_JS)
            if len(again["text"]) > len(data["text"]):
                data = again
        data["url"] = page.url
        return data
    except error_cls as err:
        message = err.message.splitlines()[0]
        if "Download is starting" in message:
            return {"problem": "it downloads a file (probably a PDF), which this check does not read"}
        if "Timeout" in message and attempts > 1:
            page.close()
            return _open(context, url, timeout, error_cls, attempts - 1)
        return {"problem": f"it could not be opened ({message})"}
    finally:
        if not page.is_closed():
            page.close()


def _covers_enough(text: str) -> bool:
    found = sum(1 for k in NOTICE_TOPICS if analyze(text)["topics"].get(k))
    return len(text.split()) >= 1500 or found >= 4


def check_policy(context, page_links: dict, frame_links: list[dict], page_url: str,
                 timeout: float, error_cls) -> PolicyCheck:
    """Find the policy link on the scanned page (or, failing that, in its iframes,
    such as the consent banner's), open it, follow it once more if it leads to a
    short hub page, and analyse the text."""
    links = page_links.get("links", [])
    settings = find_settings_control(links)
    link = (find_link(links, page_links.get("relPolicy"), page_url)
            or find_link(frame_links, None, page_url))
    if link is None:
        empty = page_links.get("words", 0) < BLANK_PAGE_WORDS
        return PolicyCheck(False, settings_control=settings,
                           problem=("the page showed the browser almost no content "
                                    f"({page_links.get('words', 0)} words), so there was nothing "
                                    "to search for a link") if empty else None)
    base = PolicyCheck(True, link["text"], link["href"], settings_control=settings)

    first = _open(context, link["href"], timeout, error_cls)
    if "problem" in first:
        base.problem = first["problem"]
        return base
    pages = [first]
    if not _covers_enough(first["text"]):
        here = first["url"].split("#")[0]
        onward = find_link([l for l in first["links"] if HUB_LINK.search(l["text"])
                            and l["href"].split("#")[0] != link["href"].split("#")[0]], None, here)
        if onward:
            second = _open(context, onward["href"], timeout, error_cls)
            if "problem" not in second:
                pages.append(second)

    text = " ".join(p["text"] for p in pages)
    base.followed = len(pages) > 1
    base.url, base.words = pages[-1]["url"], len(text.split())
    if base.words < 400 and BOT_CHECK.search(text):
        base.problem = "it showed a bot check (such as a CAPTCHA) instead of the policy"
        return base
    if base.words < 100:
        base.problem = (f"it had too little text to be a policy ({base.words} words); it may need a "
                        "login or block automated browsers")
        return base
    base.read = True
    base.lang = pages[-1]["lang"]
    base.english = is_english(base.lang, text)
    result = analyze(text) if base.english else {"topics": {}, "regulators": [], "child_ages": [],
                                                  "contact_route": False}
    base.topics, base.regulators = result["topics"], result["regulators"]
    base.child_ages, base.contact_route = result["child_ages"], result["contact_route"]
    base.emails = _emails(text, [m for p in pages for m in p["mailtos"]])
    seen = []
    for p in pages:
        for name in languages(p["lang"], p["alternates"], [l["text"] for l in p["links"]]):
            if name not in seen:
                seen.append(name)
    base.languages = seen
    return base
