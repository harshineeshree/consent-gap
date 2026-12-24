"""Consent checks for site_inspect: cookie-banner detection and cookie classification.

Cookie categories come from the Open Cookie Database
(https://github.com/jkwakman/Open-Cookie-Database, Apache-2.0, commit f4c74cb),
copied unchanged into data/, plus the additions and ad-tech domains below.
"""

from __future__ import annotations

import csv
import functools
import ipaddress
import re
import urllib.parse
from dataclasses import dataclass, field
from pathlib import Path

COOKIE_DATABASE = Path(__file__).with_name("data") / "open-cookie-database.csv"
TRACKING_CATEGORIES = {"analytics", "marketing"}

# ------------------------------------------------------------------ sites

# A few second-level labels under country TLDs (co.uk, com.au, ac.in, ...).
_SECOND_LEVEL = {"co", "com", "net", "org", "gov", "edu", "ac", "ne", "or", "go"}


def site_of(host: str) -> str:
    """Approximate the registrable domain: www.example.co.uk -> example.co.uk.
    A heuristic, not the full public-suffix list."""
    host = host.lower().rstrip(".")
    try:
        ipaddress.ip_address(host.strip("[]"))
        return host
    except ValueError:
        pass
    labels = host.split(".")
    keep = 3 if len(labels) >= 3 and len(labels[-1]) == 2 and labels[-2] in _SECOND_LEVEL else 2
    return ".".join(labels[-keep:])


# --------------------------------------------------------- classification

# (name, prefix match, category, vendor, domain hint): cookies the database
# lacks or files in a way that hides their tracking purpose. They win over it.
EXTRA_RULES = [
    ("_cb", False, "analytics", "Chartbeat", ""),
    ("_cb_svref", False, "analytics", "Chartbeat", ""),
    ("_v__chartbeat3", False, "analytics", "Chartbeat", ""),
    ("pa_vid", False, "analytics", "Piano Analytics", ""),
    ("_scor_uid", False, "analytics", "Comscore", ""),
    ("_li_dcdm_c", False, "marketing", "LinkedIn", ""),
    ("cto_bundle", False, "marketing", "Criteo", ""),
    ("cto_bidid", False, "marketing", "Criteo", ""),
    ("cto_lwid", False, "marketing", "Criteo", ""),
    ("_lr_env_src_ats", False, "marketing", "LiveRamp", ""),
    ("_pubcid", False, "marketing", "Prebid SharedID", ""),
    # Filed as functional in the database; they identify a visitor for analytics.
    ("_hjSessionUser_", True, "analytics", "Hotjar", ""),
    ("_hjSession_", True, "analytics", "Hotjar", ""),
    ("_parsely_visitor", False, "analytics", "Parse.ly", ""),
    # Segment's analytics.js cookies, filed under Trustpilot in the database.
    ("ajs_anonymous_id", False, "analytics", "Segment", ""),
    ("ajs_user_id", False, "analytics", "Segment", ""),
]

# Ad-tech and analytics domains whose cookies track whatever their name.
# Platforms people log in to (google.com, facebook.com) are left out: their
# cookies are classified by name.
TRACKER_DOMAINS = {
    "doubleclick.net": ("marketing", "Google Ads (DoubleClick)"),
    "googlesyndication.com": ("marketing", "Google AdSense"),
    "googleadservices.com": ("marketing", "Google Ads"),
    "google-analytics.com": ("analytics", "Google Analytics"),
    "adnxs.com": ("marketing", "Xandr"),
    "rubiconproject.com": ("marketing", "Magnite"),
    "pubmatic.com": ("marketing", "PubMatic"),
    "openx.net": ("marketing", "OpenX"),
    "casalemedia.com": ("marketing", "Index Exchange"),
    "indexww.com": ("marketing", "Index Exchange"),
    "adsrvr.org": ("marketing", "The Trade Desk"),
    "criteo.com": ("marketing", "Criteo"),
    "criteo.net": ("marketing", "Criteo"),
    "taboola.com": ("marketing", "Taboola"),
    "outbrain.com": ("marketing", "Outbrain"),
    "bidswitch.net": ("marketing", "BidSwitch"),
    "demdex.net": ("marketing", "Adobe Audience Manager"),
    "everesttech.net": ("marketing", "Adobe Advertising"),
    "omtrdc.net": ("analytics", "Adobe Analytics"),
    "2o7.net": ("analytics", "Adobe Analytics"),
    "rlcdn.com": ("marketing", "LiveRamp"),
    "mathtag.com": ("marketing", "MediaMath"),
    "scorecardresearch.com": ("analytics", "Comscore"),
    "imrworldwide.com": ("analytics", "Nielsen"),
    "quantserve.com": ("marketing", "Quantcast"),
    "quantcount.com": ("marketing", "Quantcast"),
    "amazon-adsystem.com": ("marketing", "Amazon Ads"),
    "smartadserver.com": ("marketing", "Equativ"),
    "lijit.com": ("marketing", "Sovrn"),
    "sharethrough.com": ("marketing", "Sharethrough"),
    "33across.com": ("marketing", "33Across"),
    "teads.tv": ("marketing", "Teads"),
    "tapad.com": ("marketing", "Tapad"),
    "agkn.com": ("marketing", "Neustar"),
    "bluekai.com": ("marketing", "Oracle BlueKai"),
    "exelator.com": ("marketing", "Nielsen eXelate"),
    "crwdcntrl.net": ("marketing", "Lotame"),
    "krxd.net": ("marketing", "Salesforce Krux"),
    "yieldmo.com": ("marketing", "Yieldmo"),
    "sonobi.com": ("marketing", "Sonobi"),
    "media.net": ("marketing", "Media.net"),
    "adform.net": ("marketing", "Adform"),
    "spotxchange.com": ("marketing", "SpotX"),
    "stickyadstv.com": ("marketing", "FreeWheel"),
    "contextweb.com": ("marketing", "PulsePoint"),
    "gumgum.com": ("marketing", "GumGum"),
    "id5-sync.com": ("marketing", "ID5"),
    "bidr.io": ("marketing", "Beeswax"),
    "creativecdn.com": ("marketing", "RTB House"),
    "3lift.com": ("marketing", "TripleLift"),
    "adroll.com": ("marketing", "AdRoll"),
    "dotomi.com": ("marketing", "Epsilon"),
    "adsafeprotected.com": ("marketing", "Integral Ad Science"),
    "doubleverify.com": ("marketing", "DoubleVerify"),
    "moatads.com": ("marketing", "Moat"),
    "ads-twitter.com": ("marketing", "X Ads"),
    "clarity.ms": ("analytics", "Microsoft Clarity"),
    "hotjar.com": ("analytics", "Hotjar"),
    "a-mo.net": ("marketing", "Amobee"),
    "pippio.com": ("marketing", "LiveRamp"),
    "ladsp.com": ("marketing", "Logicad"),
    "rfihub.com": ("marketing", "Zeta Global"),
    "stackadapt.com": ("marketing", "StackAdapt"),
    "deepintent.com": ("marketing", "DeepIntent"),
    "ml314.com": ("marketing", "Bombora"),
    "appier.net": ("marketing", "Appier"),
    "mgid.com": ("marketing", "MGID"),
    "company-target.com": ("marketing", "Demandbase"),
    "ctnsnet.com": ("marketing", "Crimtan"),
    "flashtalking.com": ("marketing", "Flashtalking"),
    "blismedia.com": ("marketing", "Blis"),
    "bounceexchange.com": ("marketing", "Wunderkind"),
    "ad-stir.com": ("marketing", "AdStir"),
}

_CONTROL = re.compile(r"[\x00-\x1f\x7f-\x9f]")
_HOSTNAME = re.compile(r"[a-z0-9-]+(?:\.[a-z0-9-]+)+")


@dataclass(frozen=True)
class _Rule:
    name: str
    prefix: bool
    category: str
    vendor: str
    sites: frozenset
    extra: bool = False


def _sites(hint: str) -> frozenset:
    # Database hints look like "", ".adnxs.com" or "bing.com (3rd party) or microsoft.com".
    return frozenset(site_of(h) for h in _HOSTNAME.findall(hint.lower()))


@functools.lru_cache(maxsize=1)
def _rules() -> tuple[dict[str, list[_Rule]], list[_Rule]]:
    rules = []
    with COOKIE_DATABASE.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            rules.append(_Rule(row["Cookie / Data Key name"].strip(), row["Wildcard match"] == "1",
                               row["Category"].strip().lower(),
                               _CONTROL.sub("", row["Platform"]).strip(), _sites(row["Domain"])))
    rules += [_Rule(n, p, c, v, _sites(d), extra=True) for n, p, c, v, d in EXTRA_RULES]

    exact, prefixes = {}, []
    for rule in rules:
        if not rule.name:
            continue
        if not rule.prefix:
            exact.setdefault(rule.name, []).append(rule)
        # Prefixes like "_s" or "CT" would match unrelated cookies.
        elif len(rule.name) >= 4 or (len(rule.name) == 3 and rule.name[-1] in "_-"):
            prefixes.append(rule)
    return exact, prefixes


def classify_cookie(name: str, domain: str) -> tuple[str | None, str | None]:
    """Return (category, vendor) for a cookie, or (None, None) when unknown.

    Generic names ("fr", "uid", "token") are trusted only on the vendor's own
    domain, since a site may use the same name for something unrelated."""
    exact, prefixes = _rules()
    site = site_of(domain)
    generic = re.fullmatch(r"[a-z]+", name) is not None
    best, best_rank = None, None
    for rule in exact.get(name, []) + [r for r in prefixes if name.startswith(r.name)]:
        on_own_domain = site in rule.sites
        if rule.sites and not on_own_domain and (generic or len(name) < 4):
            continue
        if not rule.sites and generic and len(name) <= 3:
            continue
        rank = (rule.extra, on_own_domain, not rule.prefix)
        if best_rank is None or rank > best_rank:
            best, best_rank = rule, rank
    if best:
        return best.category, best.vendor
    return TRACKER_DOMAINS.get(site, (None, None))


# ----------------------------------------------------------- consent banner

# Hosts that serve a consent manager's scripts or frames (host or parent domain).
CMP_HOSTS = {
    "cdn.cookielaw.org": "OneTrust",
    "geolocation.onetrust.com": "OneTrust",
    "cookie-cdn.cookiepro.com": "CookiePro (OneTrust)",
    "consent.cookiebot.com": "Cookiebot",
    "consentcdn.cookiebot.com": "Cookiebot",
    "sdk.privacy-center.org": "Didomi",
    "usercentrics.eu": "Usercentrics",
    "cmp.quantcast.com": "Quantcast Choice",
    "cmp.inmobi.com": "InMobi Choice",
    "consent.trustarc.com": "TrustArc",
    "consent.truste.com": "TrustArc",
    "privacy-mgmt.com": "Sourcepoint",
    "cmp.osano.com": "Osano",
    "cookie-script.com": "CookieScript",
    "cdn-cookieyes.com": "CookieYes",
    "iubenda.com": "iubenda",
    "app.termly.io": "Termly",
    "consent.cookiefirst.com": "CookieFirst",
    "axept.io": "Axeptio",
    "fundingchoicesmessages.google.com": "Google Funding Choices",
    "consentmanager.net": "consentmanager",
    "consentframework.com": "Sirdata",
    "js.hs-banner.com": "HubSpot",
    "cc.cdn.civiccomputing.com": "Civic Cookie Control",
    "evidon.com": "Crownpeak (Evidon)",
    "ketchcdn.com": "Ketch",
    "transcend-cdn.com": "Transcend",
    "cookiehub.eu": "CookieHub",
}

# (CSS selector, consent manager) for the markup well-known consent managers insert.
CMP_CONTAINERS = [
    ("#onetrust-banner-sdk", "OneTrust"),
    ("#onetrust-consent-sdk", "OneTrust"),
    ("#CybotCookiebotDialog", "Cookiebot"),
    ("#didomi-host", "Didomi"),
    ("#usercentrics-root", "Usercentrics"),
    ("#usercentrics-cmp-ui", "Usercentrics"),
    ("#qc-cmp2-container", "Quantcast Choice"),
    ("#truste-consent-track", "TrustArc"),
    (".truste_box_overlay", "TrustArc"),
    ("[id^='sp_message_container']", "Sourcepoint"),
    (".osano-cm-window", "Osano"),
    ("#cookiescript_injected", "CookieScript"),
    (".cky-consent-container", "CookieYes"),
    ("#iubenda-cs-banner", "iubenda"),
    (".fc-consent-root", "Google Funding Choices"),
    ("#cmpbox", "consentmanager"),
    ("#hs-eu-cookie-confirmation", "HubSpot"),
    ("#ccc", "Civic Cookie Control"),
    ("#axeptio_overlay", "Axeptio"),
    ("#termly-code-snippet-support", "Termly"),
    ("#cookiefirst-root", "CookieFirst"),
    (".cc-window", "Cookie Consent (Osano open source)"),
]

# Runs inside each frame. A banner is a visible element whose text talks about
# cookies or consent and that holds a visible accept or reject button; open
# shadow roots are searched too. Known consent-manager markup counts as well.
BANNER_JS = r"""
(containers) => {
  const KEYWORDS = /cookie|consent|gdpr|ccpa|datenschutz|privacy (settings|choices|preferences)|your privacy|personal data|store and\/or access information|tracking technolog/i;
  const REJECT = /\b(reject|decline|deny|refuse|disagree|no,? thanks|(only|strictly) necessary|necessary only|essential only|only essential|continue without)\b|ablehnen|refuser|rechaz|rifiut|rejeit|weiger|afvis|odrzu|отклон|拒否|거부/i;
  const ACCEPT = /\b(accept|agree|allow|consent|got it|i understand|understood|ok|okay|i'?m happy|yes)\b|akzeptier|zustimm|einverstanden|accepter|j'accepte|acept|accett|aceit|accepteer|akkoord|acceptera|godkänn|zaakceptuj|zgadzam|принять|同意|동의/i;
  const SETTINGS = /\b(settings|preferences|manage|customi[sz]e|options|choices|configure)\b|einstellungen|paramètres|paramétrer|personnaliser|configurar|gestisci|preferenze|instellingen/i;
  const BUTTONS = 'button, a, [role="button"], input[type="button"], input[type="submit"]';
  const clean = (s) => (s || '').replace(/\s+/g, ' ').trim();

  const visible = (el) => {
    if (!el.isConnected) return false;
    if (el.checkVisibility && !el.checkVisibility({opacityProperty: true, visibilityProperty: true})) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 2 && r.height >= 2 && r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth;
  };
  const descendants = (el) => [el, ...el.querySelectorAll('*'), ...(el.shadowRoot ? el.shadowRoot.querySelectorAll('*') : [])];
  // Wrappers often have no size of their own while their fixed-position children show.
  const shownWithin = (el) => descendants(el).slice(0, 400).some((e) => visible(e) && clean(e.innerText).length > 0);
  const parentOf = (el) => el.parentElement || (el.parentNode instanceof ShadowRoot ? el.parentNode.host : null);
  const describe = (el) => {
    let s = el.tagName.toLowerCase() + (el.id ? '#' + el.id : '');
    const cls = typeof el.className === 'string' ? el.className.trim().split(/\s+/).filter(Boolean).slice(0, 2) : [];
    return (cls.length ? s + '.' + cls.join('.') : s).slice(0, 100);
  };
  const overlay = (el) => {
    for (let n = el; n && n.nodeType === 1; n = parentOf(n)) {
      const position = getComputedStyle(n).position;
      if (position === 'fixed' || position === 'sticky' || n.tagName === 'DIALOG' ||
          n.getAttribute('role') === 'dialog' || n.getAttribute('aria-modal') === 'true') return true;
    }
    return false;
  };

  const elements = [];
  const walk = (root) => { for (const el of root.querySelectorAll('*')) { elements.push(el); if (el.shadowRoot) walk(el.shadowRoot); } };
  walk(document);

  const found = new Map();  // banner element -> button labels by kind
  for (const el of elements) {
    if (!el.matches(BUTTONS)) continue;
    const label = clean(el.innerText || el.value || el.getAttribute('aria-label') || el.title);
    if (!label || label.length > 60) continue;
    const kind = REJECT.test(label) ? 'reject' : ACCEPT.test(label) ? 'accept' : SETTINGS.test(label) ? 'settings' : null;
    if (!kind || !visible(el)) continue;
    for (let node = parentOf(el), depth = 0; node && depth < 12; node = parentOf(node), depth++) {
      // In the top page <body> is the whole page; inside an iframe it can be the banner.
      if ((node === document.body && window === window.top) || node === document.documentElement) break;
      const text = clean(node.innerText);
      if (text.length > 4000) break;  // climbed past the banner into the page
      const rest = text.replace(label, '');  // the banner's own words, not just its buttons
      if (rest.length >= 30 && KEYWORDS.test(rest)) {
        if (!found.has(node)) found.set(node, {accept: [], reject: [], settings: []});
        const labels = found.get(node)[kind];
        if (!labels.includes(label)) labels.push(label);
        break;
      }
    }
  }
  // Buttons of one banner can resolve to nested elements: fold inner into outer.
  for (const inner of [...found.keys()]) {
    const outer = [...found.keys()].find((o) => o !== inner && o.contains(inner));
    if (!outer) continue;
    for (const kind of ['accept', 'reject', 'settings'])
      for (const label of found.get(inner)[kind])
        if (!found.get(outer)[kind].includes(label)) found.get(outer)[kind].push(label);
    found.delete(inner);
  }

  let best = null;
  for (const [node, b] of found) {
    if (!b.accept.length && !b.reject.length) continue;  // a footer "Manage cookies" link is not a banner
    const score = (b.accept.length > 0) + (b.reject.length > 0) + (b.settings.length > 0) + (overlay(node) ? 1 : 0);
    if (!best || score > best.score) best = {node, b, score};
  }

  const present = [], shown = [];
  let shownElement = null;
  for (const [selector, name] of containers) {
    let el = null;
    try { el = document.querySelector(selector); } catch (e) { continue; }
    if (!el) continue;
    if (!present.includes(name)) present.push(name);
    if (shownWithin(el)) {
      if (!shown.includes(name)) shown.push(name);
      shownElement = shownElement || el;
    }
  }

  const banner = best ? best.node : shownElement;
  return {
    found: !!banner,
    element: banner ? describe(banner) : null,
    text: banner ? clean(banner.innerText).slice(0, 300) || null : null,
    accept: best ? best.b.accept : [],
    reject: best ? best.b.reject : [],
    settings: best ? best.b.settings : [],
    overlay: banner ? overlay(banner) : false,
    score: best ? best.score : 0,
    cmpPresent: present,
    cmpShown: shown,
  };
}
"""

# Asks an IAB TCF v2 consent manager, if the page has one, what it decided.
TCF_JS = r"""
() => new Promise((resolve) => {
  if (typeof window.__tcfapi !== 'function') return resolve(null);
  const timer = setTimeout(() => resolve({responded: false}), 2000);
  try {
    window.__tcfapi('getTCData', 2, (data, success) => {
      clearTimeout(timer);
      resolve(success && data ? {responded: true, gdprApplies: data.gdprApplies ?? null,
                                 eventStatus: data.eventStatus ?? null, cmpId: data.cmpId ?? null}
                              : {responded: false});
    });
  } catch (e) { clearTimeout(timer); resolve({responded: false}); }
})
"""


@dataclass
class ConsentCheck:
    banner: bool                    # a consent banner was visible before anything was clicked
    cmp: str | None                 # consent manager, from its markup, scripts or frames
    frame: str | None               # URL of the iframe showing the banner; None for the page itself
    element: str | None             # tag#id.class of the banner element
    text: str | None                # start of the banner's text
    accept: list[str] = field(default_factory=list)    # button labels found in the banner
    reject: list[str] = field(default_factory=list)
    settings: list[str] = field(default_factory=list)
    overlay: bool = False           # fixed, sticky or a dialog
    tcf: dict | None = None         # IAB TCF getTCData: responded, gdprApplies, eventStatus, cmpId
    consent_given: bool = False     # nothing is clicked, so never
    tracking_without_consent: int = 0


def scan_page(page, error_cls) -> tuple[list[dict], dict | None]:
    """Run BANNER_JS in the page and in every iframe that is on screen,
    then read the IAB TCF state."""
    viewport = page.viewport_size or {"width": 1280, "height": 720}
    containers = [list(c) for c in CMP_CONTAINERS]
    results = []
    for frame in page.frames:
        is_main = frame == page.main_frame
        try:
            if not is_main:
                box = frame.frame_element().bounding_box()
                if (not box or box["width"] < 2 or box["height"] < 2
                        or box["x"] >= viewport["width"] or box["y"] >= viewport["height"]
                        or box["x"] + box["width"] <= 0 or box["y"] + box["height"] <= 0):
                    continue
            result = frame.evaluate(BANNER_JS, containers)
        except error_cls:  # the frame went away or navigated meanwhile
            continue
        result["frame"] = None if is_main else (frame.url or "about:blank")
        results.append(result)
    try:
        tcf = page.evaluate(TCF_JS)
    except error_cls:
        tcf = None
    return results, tcf


def cmp_from_urls(urls) -> str | None:
    for url in urls:
        host = (urllib.parse.urlsplit(url).hostname or "").lower()
        for suffix, name in CMP_HOSTS.items():
            if host == suffix or host.endswith("." + suffix):
                return name
    return None


def summarize(results: list[dict], tcf: dict | None, urls) -> ConsentCheck:
    """Pick the strongest banner across frames; the page itself wins ties."""
    found = [r for r in results if r.get("found")]
    best = max(found, key=lambda r: (r["score"], r["frame"] is None), default=None)
    cmp = (next((n for r in results for n in r.get("cmpShown", [])), None)
           or next((n for r in results for n in r.get("cmpPresent", [])), None)
           or cmp_from_urls(urls))
    if best is None:
        return ConsentCheck(False, cmp, None, None, None, tcf=tcf)
    return ConsentCheck(True, cmp, best["frame"], best["element"], best["text"],
                        best["accept"], best["reject"], best["settings"], best["overlay"], tcf)
