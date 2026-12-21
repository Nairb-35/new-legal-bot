import feedparser
import requests
import time
import os
import re
import sys
import json
import subprocess
import threading
import calendar
import glob
from html import unescape
from html.parser import HTMLParser
from itertools import zip_longest
from urllib.parse import quote_plus, urlparse
from datetime import datetime, timezone, timedelta
from deep_translator import GoogleTranslator
from news_history import load_recent_news_history
from news_policy import (classify_geography, canonical_url, normalize_headline, is_duplicate, story_is_full,
                         strip_publishers)

# The bot borrows your existing LawGPT AI (Gemini via its proxy) to write a REAL,
# article-specific LENS analysis + video script — no separate API key needed.
# The proxy accepts requests from its own origins, so we send that Origin header.
AI_ENDPOINT = "https://lawgpt-app.vercel.app/api/claude"
AI_ORIGIN = "https://lawgpt-app.vercel.app"

# Matches GitHub Secret names:
TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAMBOTTOKEN")
NOTION_TOKEN = os.getenv("NOTIONTOKEN")
BOT_REPO = "Nairb-35/new-legal-bot"
BOT_GH_TOKEN = os.getenv("BOT_GH_TOKEN")  # PAT (Actions secret): lets a dispatched run clear its job file

TELEGRAM_CHAT_ID = "-1004348673663"
NEWS_CONFIG_FILE = os.path.join(os.path.dirname(__file__), "newscfg.json")
PARLIAMENT_SOURCES_FILE = os.path.join(os.path.dirname(__file__), "parliament_sources.json")
# Correct 32-char database id (the old one was missing a character, so every
# Notion save 404'd — which caused BOTH the repeated news and the broken
# "page couldn't be found" LENS/Video buttons).
NOTION_DATABASE_ID = "3b0ffaadad14803f8aa7e473024f8cb7"
NOTION_DATABASE_URL = f"https://www.notion.so/{NOTION_DATABASE_ID}"
MYT = timezone(timedelta(hours=8))  # Malaysia time (no daylight saving)

# Several focused Google News RSS searches are more complete than one long
# query. They remain free, cover English and Malay reporting, and include both
# large national publishers and specialist legal/business outlets.
_GOOGLE_NEWS_MY = "https://news.google.com/rss/search?hl=en-MY&gl=MY&ceid=MY:en&q="


def _google_news_my(query):
    """Build an HTTP-safe Google News RSS URL for the past day's matches.

    "when:1d" goes first: Google ignores the tail of a long query. Without it the
    results span years and only a handful are today's.
    """
    return _GOOGLE_NEWS_MY + quote_plus("when:1d " + query)


_LOCAL_CONTEXT = (
    "(Malaysia OR Malaysian OR Putrajaya OR Kuala Lumpur OR MACC OR SPRM OR "
    "Dewan Rakyat OR Parliament Malaysia)"
)
_LOCAL_SOURCES = (
    "(site:thestar.com.my OR site:freemalaysiatoday.com OR site:nst.com.my OR "
    "site:malaymail.com OR site:bernama.com OR site:theedgemalaysia.com OR "
    "site:malaysiakini.com OR site:thevibes.com OR site:astroawani.com OR "
    "site:channelnewsasia.com OR site:themalaysianreserve.com)"
)
LOCAL_FEED_URLS = [
    _google_news_my(_LOCAL_CONTEXT + " (court OR judge OR lawsuit OR appeal OR judgment OR MACC OR SPRM OR corruption OR inquest OR tribunal OR constitutional) " + _LOCAL_SOURCES),
    _google_news_my(_LOCAL_CONTEXT + " (law OR bill OR parliament OR constitution OR regulation OR policy OR rights OR election OR cabinet OR minister OR Anwar OR opposition OR reform) " + _LOCAL_SOURCES),
    _google_news_my("(Malaysia OR Putrajaya OR SPRM OR Parlimen OR Anwar) (mahkamah OR undang-undang OR RUU OR pertuduhan OR rayuan OR siasatan OR rasuah OR dasar OR subsidi OR cukai OR gaji OR pilihan raya OR hak) (site:bernama.com OR site:bharian.com.my OR site:sinarharian.com.my OR site:astroawani.com OR site:malaysiakini.com)"),
    # Big stories with a legal or public-interest angle: killings, exam leaks, scams, scandals.
    _google_news_my("(Malaysia OR Malaysian OR SPM) (murder OR killing OR bunuh OR bully OR rape OR abuse OR leak OR resit OR scandal OR scam OR cartel) " + _LOCAL_SOURCES),
    # Everyday-life impact (BBK style): subsidies, cost of living, taxes, EPF, wages, housing, economy.
    _google_news_my("(Malaysia OR Malaysian OR Putrajaya OR ringgit) (subsidy OR RON95 OR petrol OR SST OR tax OR EPF OR KWSP OR \"minimum wage\" OR \"cost of living\" OR inflation OR tariff OR housing OR toll OR budget OR \"Bank Negara\") " + _LOCAL_SOURCES),
]

# Backwards-compatible singular name for integrations and older tests.
LOCAL_FEED_URL = LOCAL_FEED_URLS[0]

# Free international feeds focused on major geopolitics, trade, economy, tech and
# ASEAN developments that actually affect Malaysians' lives (not random local court blotter).
_GOOGLE_NEWS_WORLD = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="


def _google_news_world(query):
    return _GOOGLE_NEWS_WORLD + quote_plus("when:1d " + query)


INTERNATIONAL_FEED_URLS = [
    _google_news_world("(Trump OR China OR ASEAN OR Singapore OR Indonesia OR \"United States\" OR \"European Union\" OR global) (tariff OR trade OR economy OR election OR war OR sanctions OR policy OR parliament OR \"supreme court\" OR AI OR tech OR regulation) (site:reuters.com OR site:apnews.com OR site:bbc.com OR site:channelnewsasia.com)"),
    _google_news_world("(ASEAN OR Singapore OR Indonesia OR Thailand OR China OR \"South China Sea\" OR Asia) (politics OR economy OR trade OR law OR policy OR security OR visa OR border) (site:channelnewsasia.com OR site:reuters.com OR site:bbc.com)"),
]
INTERNATIONAL_FEED_URL = INTERNATIONAL_FEED_URLS[0]

# Backwards-compatible name for anything importing the old constant.
FEED_URL = LOCAL_FEED_URL

# Parliament topics use only RTM's official chamber feeds. General local and
# international coverage keep their existing sources and analysis pipeline.
PARLIAMENT_SECTIONS = ("dewan_negara", "dewan_rakyat")
PARLIAMENT_DEFAULT_SOURCES = {
    section: {
        "name": section.replace("_", " ").title(),
        "feed_url": f"https://berita.rtm.gov.my/tag/{section.replace('_', '-')}/feed/",
        "live_url": f"https://rtmklik.rtm.gov.my/live/khas/{section.replace('_', '')}",
        "agenda_url": f"https://www.parlimen.gov.my/aum-{section.replace('_', '-')}.html?uweb={'dn' if section == 'dewan_negara' else 'dr'}&lang=bm",
        "hansard_url": f"https://www.parlimen.gov.my/hansard-{section.replace('_', '-')}.html?uweb={'dn' if section == 'dewan_negara' else 'dr'}&lang=bm",
    }
    for section in PARLIAMENT_SECTIONS
}

NOTION_HEADERS = {
    "Authorization": f"Bearer {(NOTION_TOKEN or '').strip()}",
    "Content-Type": "application/json",
    "Notion-Version": "2022-06-28",
}

_JUNK_TERMS = re.compile(r"0\+ articles|articles\)")
_LEISURE_TERMS = re.compile(r"\b(?:tennis|basketball|badminton|sports|match|champion|tournament|concert|"
                            r"showbiz|thriller|movies?|films?|filem|box office|netflix|trailer)\b")
_PLAYING_COURTS = re.compile(r"\b(?:food|tennis|basketball|badminton|squash|futsal|netball|volleyball|pickleball)[ -]courts?\b")
# A sports or entertainment word does not disqualify a story with one of these.
_STRONG_LEGAL_TERMS = re.compile(r"\b(?:courts?|lawsuits?|parliament|dewan rakyat|dewan negara|bill|charged|mahkamah)\b")
# Whole words only: bare substrings let "billion", "bright", "administer" and
# "charger" count as legal news.
_LEGAL_TERMS = re.compile(r"\b(?:" + "|".join((
    r"courts?", r"courtrooms?", r"courthouse", r"laws?", r"lawyers?", r"lawmakers?",
    r"lawful(?:ly)?", r"lawsuits?", r"suits?", r"sue[sd]?", r"suing", r"legal\w*",
    r"illegal(?:ly)?", r"legislat\w*", r"judges?", r"judiciary", r"judicial",
    r"judge?ments?", r"magistrates?", r"justice", r"tribunals?", r"bar council",
    # Not a bill you pay.
    r"(?<!electricity )(?<!water )(?<!utility )(?<!phone )(?<!hospital )(?<!medical )(?<!power )(?<!energy )bills?",
    r"royal assent", r"malaysian bar", r"bid to challenge", r"syndicates?", r"public accounts committee",
    r"pac(?!-)", r"enact(?:s|ed|ment|ments)?", r"statut\w*",
    r"constitution\w*", r"amend(?:s|ed|ing|ment|ments)?", r"policy", r"policies",
    r"attorney[ -]general", r"district attorney", r"prosecut\w*", r"verdicts?",
    # Not "Dewan Rakyat" or "MPs" on their own: that lets in every daily agenda round-up.
    r"parliament\w*", r"politic\w*",
    r"ministers?", r"ministerial", r"cabinet", r"elections?", r"electoral",
    r"police(?:man|men|woman)?", r"cops", r"investigat\w*", r"probe[sd]?", r"probing",
    r"appeal(?:s|ed|ing)?", r"convict(?:s|ed|ion|ions)?", r"sentenc\w*", r"acquit\w*",
    r"arrest(?:s|ed|ing)?", r"charged", r"charges", r"indict\w*", r"accused",
    r"alleg(?:es?|ed|edly|ations?)", r"remand(?:ed)?", r"detain(?:s|ed|ees?)?",
    r"detention", r"custody", r"bail", r"jail(?:s|ed)?", r"prisons?", r"fined",
    r"penalt(?:y|ies)", r"offen[cs]es?", r"crimes?", r"criminal\w*", r"murder\w*",
    r"fraud\w*", r"scam(?:s|med|mers?)?", r"brib\w*", r"graft", r"corrupt(?:ion|ed)?",
    r"smuggl\w*", r"traffick\w*", r"contempt",
    r"testimony", r"testif\w*", r"guilty", r"on trial", r"stand(?:s|ing)? trial",
    r"trial (?:of|for|over|begins|starts|date|judge)", r"regulat\w*", r"rights",
    r"right to", r"inquest\w*", r"inquir(?:y|ies)", r"royal commission", r"rci",
    r"macc", r"sprm", r"enforcement", r"ordinances?", r"gazette[sd]?", r"bans?",
    r"banned", r"sanctions?", r"deport\w*", r"extradit\w*", r"syariah", r"shariah",
    r"ruled", r"rulings?(?!\s+(?:part(?:y|ies)|bloc|coalition|government|alliance))",r"impeach\w*", r"referendum", r"treaty", r"whistle-?blow\w*",
    # Big stories with a legal angle that need no courtroom word: violence, abuse,
    # exam leaks. Not "killed" (mostly road accidents) or "bunuh diri" (suicide).
    r"killings?(?!\s+(?:\d|at least|about|dozens|scores|hundreds|several|more|one|two|three|four|five|six|seven|eight|nine|ten))",
    r"stabb(?:ed|ing|ings)", r"shot dead", r"gunshot", r"slain", r"homicide",
    r"(?:hacked|beaten|slashed) to death", r"strangled", r"rape[sd]?", r"raping",
    r"assaulted", r"abuse[sd]?", r"harass\w*", r"bully\w*", r"bullied", r"kidnap\w*",
    r"abduct\w*", r"scandals?", r"claim(?:s|ed) trial", r"re-?sit(?:s|ting)?",
    r"(?:spm|stpm|exam\w*) retakes?", r"retak(?:e|ing) (?:the )?(?:spm|stpm|exam\w*|papers?)",
    r"(?:spm|stpm|exam|examination|paper|question|data)s?(?: \w+)? leak(?:s|ed|ing)?",
    r"leaked(?: \w+){0,2} papers?",
    # Everyday-life policy, politics & economic impact (BBK style)
    r"subsid(?:y|ies)", r"ron95", r"tariff(?:s)?", r"tax(?:es|ation)?", r"sst",
    r"epf", r"kwsp", r"minimum wage", r"cost of living", r"inflation",
    r"geopolitic\w*", r"ceasefire", r"trade war", r"central bank", r"interest rates?",
    r"bank negara", r"opposi\w*", r"reforms?", r"cartels?",
    # Bahasa Malaysia
    r"mahkamah", r"undang-undang", r"parlimen", r"pertuduhan", r"didakwa", r"dituduh",
    r"dakwaan", r"rayuan", r"siasatan", r"disiasat", r"rasuah", r"polis", r"ditahan",
    r"tahanan", r"hukuman", r"penjara", r"jenayah", r"peguam", r"saman",
    r"perlembagaan", r"pilihan raya", r"ruu", r"subsidi", r"cukai", r"dasar", r"gaji minimum",
    r"(?:di|mem|pem|ter)?bunuh(?:an)?(?!\s+diri)", r"(?:di)?tembak", r"(?:di)?tikam(?:an)?",
    r"(?:di)?reman", r"dipenjara\w*", r"sebatan", r"(?:di)?buli", r"(?:di)?rogol",
    r"(?:di)?culik", r"(?:soalan|kertas)(?: \w+){0,2} bocor", r"skandal",
)) + r")\b")


# ---------------------------------------------------------------------------
# Classification & rating
# ---------------------------------------------------------------------------
def is_genuinely_legal_or_political(title, summary):
    # Outlet names are not article wording ("Malaysia Gazette" is not a gazette).
    text = f"{strip_publishers(title)} {strip_publishers(summary)}".lower()
    text = _PLAYING_COURTS.sub(" ", text)
    if _JUNK_TERMS.search(text):
        return False
    if _LEISURE_TERMS.search(text) and not _STRONG_LEGAL_TERMS.search(text):
        return False
    return bool(_LEGAL_TERMS.search(text))


def get_importance_rating(title, summary):
    text = f"{title} {summary}".lower()
    if any(k in text for k in ['federal court', 'constitution', 'parliament passed', 'landmark', 'bill passed', 'cabinet decision']):
        return "⭐⭐⭐⭐⭐ (Landmark / Legislation)"
    elif any(k in text for k in ['court of appeal', 'high court', 'charged', 'macc', 'prosecutor', 'judicial review', 'minister', 'election']):
        return "⭐⭐⭐⭐☆ (Major Legal / Political Issue)"
    elif any(k in text for k in ['police', 'investigation', 'suspect', 'probe', 'abuse', 'policy', 'case']):
        return "⭐⭐⭐☆☆ (Important Case / Update)"
    else:
        return "⭐⭐☆☆☆ (Moderate Update)"


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------
def normalize_title(title):
    """Drop the ' - Publisher' suffix Google News adds, lowercase, collapse spaces."""
    return normalize_headline(title)


def tg(method, payload=None, params=None):
    """Call a Telegram Bot API method."""
    if not TELEGRAM_BOT_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/{method}"
    try:
        # 60s so long-polling getUpdates(timeout=50) never times out the HTTP call.
        return requests.post(url, json=payload, params=params, timeout=60)
    except Exception as e:
        print("Telegram error:", method, e)
        return None


def load_news_topics():
    """Return saved Telegram topic ids; malformed/missing config means General."""
    try:
        with open(NEWS_CONFIG_FILE, "r", encoding="utf-8") as fh:
            cfg = json.load(fh)
        return cfg if isinstance(cfg, dict) else {}
    except (OSError, ValueError, TypeError):
        return {}


def news_thread_id(section):
    value = load_news_topics().get(f"{section}_thread_id")
    try:
        return int(value) if value else None
    except (TypeError, ValueError):
        return None


def parliament_sources():
    """Use checked-in official links, with working RTM tag-page fallbacks."""
    sources = {section: dict(value) for section, value in PARLIAMENT_DEFAULT_SOURCES.items()}
    try:
        with open(PARLIAMENT_SOURCES_FILE, "r", encoding="utf-8") as fh:
            saved = json.load(fh)
        for section in PARLIAMENT_SECTIONS:
            if isinstance(saved.get(section), dict):
                sources[section].update({key: value for key, value in saved[section].items() if value})
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return sources


class _ArticleTextParser(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.hidden = 0

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.hidden += 1
        elif tag in ("br", "p", "div", "li"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.hidden = max(0, self.hidden - 1)
        elif tag in ("p", "div", "li"):
            self.parts.append(" ")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(data)


def article_plain_text(value):
    """Decode RSS HTML/entities before classification, translation or analysis."""
    parser = _ArticleTextParser()
    parser.feed(unescape(str(value or "")))
    return re.sub(r"\s+", " ", unescape("".join(parser.parts))).strip()


def route_news_section(source_section, title, summary, configured_sections,
                       authoritative_chamber=False):
    """A chamber name alone is not evidence of an official Parliament source."""
    if source_section == "international":
        return source_section
    if authoritative_chamber and source_section in configured_sections:
        return source_section
    return "local"


def is_official_rtm_url(value):
    """Accept the exact official HTTPS host; reject lookalikes and URL userinfo."""
    if not isinstance(value, str) or re.search(r"[\x00-\x20\\]", value):
        return False
    try:
        parsed = urlparse(value)
        return (parsed.scheme == "https" and parsed.hostname == "berita.rtm.gov.my"
                and parsed.port in (None, 443) and not parsed.username and not parsed.password)
    except ValueError:
        return False


def parliament_excerpt(value, limit=1600):
    """A plain excerpt, never a generated summary. Ellipsis marks truncation."""
    text = article_plain_text(value)
    return text if len(text) <= limit else text[:limit].rsplit(" ", 1)[0] + "…"


def bilingual_titles(source_title):
    """Auto-detect RTM's Malay as well as English headlines; never guess a language.

    Empty outputs mean translation was unavailable. Callers keep a neutral
    source headline rather than marking the unverified text as English/Malay.
    """
    titles = []
    for target in ("en", "ms"):
        try:
            translated = GoogleTranslator(source="auto", target=target).translate(source_title)
            titles.append(article_plain_text(translated))
        except Exception:
            titles.append("")
    return tuple(titles)


def fetch_news_feed(url):
    """Bound each publisher request so one unavailable feed cannot stall a run."""
    response = requests.get(url, timeout=(10, 25), headers={
        "User-Agent": "Mozilla/5.0 (compatible; LegalNewsBot/1.0)",
    })
    response.raise_for_status()
    if is_official_rtm_url(url) and not is_official_rtm_url(response.url):
        raise ValueError("RTM feed redirected outside the official HTTPS host")
    return feedparser.parse(response.content)


# ---------------------------------------------------------------------------
# Deduplication  ── THE FIX for repeated news.
# Google News RSS 'link' is an UNSTABLE redirect URL that changes between
# fetches, so the old "Source Link equals" check kept missing and re-posting.
# We now de-dupe primarily by the ARTICLE TITLE (stable), and by URL as a
# secondary guard.
# ---------------------------------------------------------------------------
def already_in_notion(title, link):
    if not NOTION_TOKEN:
        raise RuntimeError('News history credentials unavailable; posting paused')
    url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
    payload = {
        "page_size": 1,
        "filter": {
            "or": [
                {"property": "Name", "title": {"equals": title[:200]}},
                {"property": "Source Link", "url": {"equals": link}},
                {"property": "Source Link", "url": {"equals": canonical_url(link)}},
            ]
        },
    }
    try:
        res = requests.post(url, json=payload, headers=NOTION_HEADERS, timeout=30)
        if res.status_code == 200:
            data = res.json()
            if not isinstance(data, dict) or not isinstance(data.get('results'), list):
                raise RuntimeError('Invalid duplicate-check response')
            return len(data['results']) > 0
        print("Notion dedup query error:", res.status_code, res.text[:300])
    except Exception as e:
        print("Dedup error:", e)
    raise RuntimeError('Duplicate check unavailable; posting paused')


# ---------------------------------------------------------------------------
# Notion page creation.
# NOTE: this now writes a "Date" property so the /search-by-date feature works.
# ⚠️ You must add a property called  Date  (type: Date)  to the Notion database
#    'Legal News & Interview Prep'. If it's missing, posting still works (it
#    retries without the date) but date-search will return nothing.
# ---------------------------------------------------------------------------
def ai_lens(title, summary, section="local"):
    """Ask the LawGPT AI for a sharp, relatable BBK-style current-affairs brief +
    relevance gate + video script for this article. Returns a dict, or None on failure."""
    try:
        body = {
            "model": "claude-sonnet-4-6",
            "max_tokens": 4000,
            "system": (
                "You are a sharp, insightful Malaysian political, economic and legal commentator (think BBK Network in crisp, "
                "conversational English: smart, relatable, slightly punchy, zero textbook stiffness, zero PR fluff). "
                "Your reader is a young Malaysian who cares about politics, policy, and news that ACTUALLY affects their real "
                "life — their wallet, rights, career, prices, or how Malaysia and the world really work.\n"
                "FIRST, act as a strict editor with 'worth_posting' (boolean) and 'skip_reason' (short string):\n"
                "- Set worth_posting=true ONLY for: Malaysian politics, power plays, Parliament/cabinet/policy decisions, "
                "cost of living / subsidies (RON95, petrol, SST, tax, EPF, wages, housing, inflation), major corruption/MACC/institutional "
                "scandals, landmark court rulings or rights issues, big national public-interest stories (e.g. SPM leaks, major scams/cartels), "
                "OR international politics/geopolitics/US-China/ASEAN/trade/tariffs/economy/big tech shifts that genuinely affect Malaysians "
                "or reshape the region/world.\n"
                "- Set worth_posting=false for: petty one-off local crime blotter (minor theft, routine traffic/remand/drug-possession arrests "
                "with no wider policy or national angle), routine ceremonial PR quotes, or obscure foreign local court/crime stories with no "
                "connection to Malaysia or global politics.\n"
                "ACCURACY RULES: Work only from the headline and short snippet. Use ONLY the jurisdiction and facts supported by the source. "
                "International stories must NOT be recast as Malaysian events or given Malaysian statutes. Only name a statute or constitutional "
                "Article when the supplied source identifies it; otherwise set brief.statute to '' (empty string). Never invent case citations, "
                "fake section numbers, or fake doctrines. Separate reported facts from analysis.\n"
                "Output ONLY valid JSON (no markdown fences) with EXACTLY these keys: "
                "worth_posting (boolean), "
                "skip_reason (string, '' when worth_posting is true, otherwise a short reason e.g. 'petty local crime blotter'), "
                "category (string, ONE of: '🏛 Politics & Policy', '💰 Wallet & Economy', '⚖️ Law & Rights', '🔥 National Spotlight', '🌏 Global Impact'), "
                "jurisdiction (string, e.g. 'Malaysia'), "
                "areas (array of 2–4 short strings, e.g. 'Politics', 'Cost of Living'), "
                "lens (object with 'label' — ONE theme from: 'Politics & Power', 'Cost of Living & Economy', 'Constitutional Rights', "
                "'Criminal Liability', 'Administrative Power', 'Judicial Review', 'Statutory Regulation', 'Corporate Governance', 'Human Rights', 'Geopolitics & Trade' — "
                "and 'why' (1–2 sentences: the bigger pattern or recurring issue behind this story)), "
                "ratings (object with integer keys legal_impact, interview_value, exam_relevance, public_importance, longterm — each 1–5, using the full range), "
                "brief (object with "
                "'facts' (1–2 crisp sentences in plain English: what actually happened, no newsroom jargon), "
                "'affects_you' (1–2 punchy, relatable sentences: how this actually affects an ordinary Malaysian's life, wallet, rights, or future — for international news, connect the dots to Malaysia/ASEAN/ringgit/prices/jobs/tech), "
                "'real_angle' (1–2 sharp, insightful sentences: what's really going on behind the headline — the political chess move, policy trade-off, who wins/loses, or the catch people miss), "
                "'statute' (exact statute/Article ONLY if named in the source; otherwise ''), "
                "'importance' (1 concise sentence takeaway)), "
                "breakdown (object with 'principle' (the legal or policy rule behind this, no invented doctrine names), "
                "'interests' (who wants what / competing interests in tension, one line), 'impact' (who is actually affected in practice, one line)), "
                "certainty (object with 'reported' (a fact the article states), 'implication' (your sharp inference), "
                "'forecast' (what to watch next) — each one sentence), "
                "interview (object with 'why_topic' (why this is a great discussion/interview topic), 'insight' (one non-obvious observation), "
                "'followups' (array of exactly 3 likely follow-up questions), 'model_answer' (a strong ~30-second / ~70-word spoken answer)), "
                "think_deeper (string, ONE sharp open question to spark debate), "
                "learn_more (object with 'act' (one relevant statute or policy), 'case' (one relevant real case or precedent, else a real principle), "
                "'issue' (one related issue to watch)), "
                "video (object for a 55–60s vertical short — keys: "
                "hooks (array of 2 scroll-stopping BBK-style opening lines, each <= 10 words, one bold/provocative and one curiosity-gap), "
                "script (string, WORD-FOR-WORD spoken narration of ~130–150 words in a punchy, relatable Malaysian creator voice: "
                "open with a scroll-stopping hook in <=10 words, explain what happened in plain speech, explain how it hits an ordinary Malaysian's wallet/life, "
                "reveal the real political/legal catch nobody mentions, and end with ONE sharp debate question that makes viewers comment — no stage directions inside it), "
                "beats (array of 4–5 objects each with 'say', 'caption' (<= 6 words) and 'visual'), "
                "broll (array of 10–16 SHORT, LITERAL stock-video search phrases, 2–4 plain English words each, universal nouns only), "
                "takeaway (string, one memorable pinned-comment line), "
                "post_caption (string, ready-to-paste caption), "
                "hashtags (array of 5–7 short hashtag strings without spaces), "
                "title (string, catchy <= 60 char video title))."
            ),
            "messages": [{"role": "user", "content": f"News section: {section}\nHeadline: {title}\nSnippet: {summary or '(no snippet available)'}"}],
        }
        res = requests.post(AI_ENDPOINT, json=body,
                            headers={"Content-Type": "application/json", "Origin": AI_ORIGIN},
                            timeout=60)
        if res.status_code != 200:
            print("AI analysis error:", res.status_code, res.text[:200])
            return None
        text = "".join(b.get("text", "") for b in res.json().get("content", []) if b.get("type") == "text").strip()
        a, b = text.find("{"), text.rfind("}")
        if a < 0 or b <= a:
            return None
        return _normalise_analysis(json.loads(text[a:b + 1]))
    except Exception as ex:
        print("AI analysis exception:", ex)
        return None


def _as_dict(value):
    return dict(value) if isinstance(value, dict) else {}


def _as_list(value):
    if isinstance(value, list):
        return value
    return [value] if isinstance(value, str) and value.strip() else []


def _normalise_analysis(data):
    """Force the model's JSON into the shapes the page and post builders expect.

    A string where an object or list belongs used to crash the builders, so the
    same article was skipped on every run. Returns None if nothing is usable.
    """
    if not isinstance(data, dict):
        return None
    a = dict(data)
    for key in ("lens", "ratings", "brief", "breakdown", "certainty", "interview", "learn_more", "video"):
        a[key] = _as_dict(a.get(key))
    a["areas"] = [str(x) for x in _as_list(a.get("areas"))]
    a["lens"]["label"] = str(a["lens"].get("label") or "")
    a["interview"]["followups"] = _as_list(a["interview"].get("followups"))
    video = a["video"]
    for key in ("hooks", "hashtags", "broll"):
        video[key] = [str(x) for x in _as_list(video.get(key))]
    video["beats"] = [beat for beat in _as_list(video.get("beats")) if isinstance(beat, dict)]
    if not isinstance(video.get("script"), str):
        video["script"] = ""
    if "worth_posting" in a:
        a["worth_posting"] = bool(a.get("worth_posting"))
    a["skip_reason"] = str(a.get("skip_reason") or "").strip()
    a["category"] = str(a.get("category") or "").strip()
    if a.get("worth_posting") is False:
        return a
    if not (a["brief"] or a["lens"]["label"] or video["script"]):
        return None
    return a


def ai_law_prep(topic):
    """On-demand law-student & interview prep brief for the dedicated /prep topic."""
    try:
        body = {
            "model": "claude-sonnet-4-6",
            "max_tokens": 2400,
            "system": (
                "You are a Malaysian law lecturer and pupillage/interview coach. Turn the user's topic or news headline "
                "into a TIGHT, exam- and interview-ready legal brief a law student can master in 2–3 minutes. "
                "ACCURACY IS PARAMOUNT: ground everything in real, well-established law (Malaysian law where applicable, "
                "otherwise clearly name the jurisdiction). Name the actual statute or constitutional Article only if you are "
                "sure it applies; NEVER invent case citations, fake section numbers, or fake doctrines. If unsure of a case "
                "name, state the legal principle plainly instead. Use the full 1–5 rating range.\n"
                "Output ONLY valid JSON (no markdown fences) with EXACTLY these keys: "
                "title (string, concise topic title <= 100 chars), "
                "jurisdiction (string, e.g. 'Malaysia'), "
                "lens (object with 'label' and 'why' (1–2 sentences)), "
                "statute (string, governing statute/Article or 'Common law / general principle'), "
                "principle (string, 2–3 sentences explaining the core law clearly), "
                "interests (string, competing interests or policy tension in 1 sentence), "
                "impact (string, practical impact in 1 sentence), "
                "certainty (object with 'known' (established law/fact), 'grey_area' (debatable point), 'watch' (future development)), "
                "interview (object with 'why_topic' (1 sentence), 'insight' (1 sharp non-obvious point), "
                "'followups' (array of 3 likely follow-up questions), 'model_answer' (~70-word strong spoken answer)), "
                "think_deeper (string, 1 analytical essay/interview question), "
                "learn_more (object with 'act', 'case', 'issue'), "
                "ratings (object with integer keys legal_impact, interview_value, exam_relevance — each 1–5)."
            ),
            "messages": [{"role": "user", "content": f"Prepare a law-student & interview brief on: {topic}"}],
        }
        res = requests.post(AI_ENDPOINT, json=body,
                            headers={"Content-Type": "application/json", "Origin": AI_ORIGIN}, timeout=60)
        if res.status_code != 200:
            print("ai_law_prep error:", res.status_code, res.text[:200])
            return None
        text = "".join(b.get("text", "") for b in res.json().get("content", []) if b.get("type") == "text").strip()
        a, b = text.find("{"), text.rfind("}")
        if a < 0 or b <= a:
            return None
        data = json.loads(text[a:b + 1])
        if not isinstance(data, dict):
            return None
        for key in ("lens", "certainty", "interview", "learn_more", "ratings"):
            data[key] = _as_dict(data.get(key))
        data["interview"]["followups"] = [str(x) for x in _as_list(data["interview"].get("followups"))]
        return data
    except Exception as ex:
        print("ai_law_prep exception:", ex)
        return None


def format_prep_message(topic, data):
    """Format an on-demand law-student & interview prep brief safely within Telegram's 4096-char limit."""
    lens = data.get("lens") or {}
    cert = data.get("certainty") or {}
    iv = data.get("interview") or {}
    lm = data.get("learn_more") or {}
    r = data.get("ratings") or {}
    lens_emoji, lens_label = _lens_badge(lens)
    title = data.get("title") or topic
    lines = [
        f"🎓 <b>{_esc(_clip(title, 180))}</b>",
        f"{lens_emoji} <b>Legal Lens:</b> {_esc(_clip(lens_label, 80))} · 🌍 {_esc(_clip(data.get('jurisdiction') or 'Malaysia', 40))}",
    ]
    if data.get("statute"):
        lines.append(f"📜 <b>Law / Statute:</b> {_esc(_clip(data.get('statute'), 260))}")
    if data.get("principle"):
        lines.extend(["", f"⚖️ <b>Core Principle:</b> {_esc(_clip(data.get('principle'), 450))}"])
    if data.get("interests") or data.get("impact"):
        if data.get("interests"):
            lines.append(f"⚔️ <b>Tension:</b> {_esc(_clip(data.get('interests'), 220))}")
        if data.get("impact"):
            lines.append(f"🌍 <b>Impact:</b> {_esc(_clip(data.get('impact'), 220))}")
    if cert.get("known") or cert.get("grey_area"):
        lines.append("")
        if cert.get("known"):
            lines.append(f"✅ <b>Established:</b> {_esc(_clip(cert.get('known'), 220))}")
        if cert.get("grey_area"):
            lines.append(f"🧩 <b>Debatable / Grey Area:</b> {_esc(_clip(cert.get('grey_area'), 220))}")
    if iv.get("insight") or iv.get("model_answer"):
        lines.extend(["", "🎤 <b>Interview Corner</b>"])
        if iv.get("insight"):
            lines.append(f"💡 <b>Sharp insight:</b> {_esc(_clip(iv.get('insight'), 260))}")
        for q in (iv.get("followups") or [])[:3]:
            lines.append(f"  • {_esc(_clip(q, 160))}")
        if iv.get("model_answer"):
            lines.append(f"🗣 <b>30s Model Answer:</b> {_esc(_clip(iv.get('model_answer'), 450))}")
    if data.get("think_deeper"):
        lines.extend(["", f"🧠 <b>Think Deeper:</b> {_esc(_clip(data.get('think_deeper'), 260))}"])
    refs = [x for x in (lm.get("act"), lm.get("case")) if x]
    if refs:
        lines.append(f"📚 <b>Read next:</b> {_esc(_clip(' · '.join(str(x) for x in refs), 260))}")
    if r:
        lines.append(
            f"⭐ Legal {_stars(r.get('legal_impact'))} · "
            f"Interview {_stars(r.get('interview_value'))} · "
            f"Exam {_stars(r.get('exam_relevance'))}"
        )
    return "\n".join(lines)


def run_prep(chat_id, topic, thread=None, mid=None):
    """Generate and deliver an on-demand law-student & interview prep brief."""
    data = ai_law_prep(topic)
    if not data:
        msg = f"⚠️ Couldn't build a law prep brief for “{_esc(_clip(topic, 100))}” just now. Please try again."
        if mid:
            _edit(chat_id, mid, msg)
        else:
            _send(chat_id, msg, thread=thread)
        return False
    text = format_prep_message(topic, data)
    if mid:
        _edit(chat_id, mid, text)
    else:
        _send(chat_id, text, thread=thread)
    return True


def ai_explainer(topic):
    """Generate an ACCURATE, grounded ~130-150 word explainer video script + a
    per-sentence b-roll term list for a Malaysian-law topic. Returns
    {title, script, broll} or None. Accuracy is enforced hard in the prompt."""
    try:
        body = {
            "model": "claude-sonnet-4-6",
            "max_tokens": 1600,
            "system": (
                "You are a Malaysian law lecturer scripting a punchy 55-60 second vertical short that TEACHES one legal topic. "
                "ACCURACY IS PARAMOUNT — a wrong statement ruins credibility. Rules: ground everything in REAL, well-established "
                "law; name the ACTUAL statute or constitutional Article that governs it in Malaysia when one applies (e.g. Penal "
                "Code, Contracts Act 1950, Federal Constitution Art X) and name it precisely; if the point is a common-law "
                "doctrine (e.g. the thin-skull rule, caveat emptor) say so plainly. NEVER invent case names, fake section "
                "numbers, or doctrines that may not exist — if you are not sure of a citation, state the principle in plain terms "
                "WITHOUT a fake citation. Do not overstate certainty. Keep it engaging and correct.\n"
                "Output ONLY valid JSON (no markdown fences) with EXACTLY these keys: "
                "title (string, <=60 chars, catchy), "
                "script (string, WORD-FOR-WORD spoken narration ~130-150 words that reads naturally out loud in a punchy creator "
                "voice, opens with a strong hook, teaches the topic as a clear mini-story or step-by-step explanation, and ends "
                "with exactly: 'Follow for more Malaysian law, made simple.'), "
                "broll (array of 10-16 SHORT, LITERAL stock-footage search phrases, 2-4 plain words each, ONE per sentence of the "
                "script in order, each a concrete filmable noun a free stock site would have, e.g. 'courtroom gavel','handcuffs "
                "closeup','person signing document','hospital hallway','kuala lumpur skyline'; universal nouns only, no proper names)."
            ),
            "messages": [{"role": "user", "content": f"Teach this Malaysian-law topic accurately in the short: {topic}"}],
        }
        res = requests.post(AI_ENDPOINT, json=body,
                            headers={"Content-Type": "application/json", "Origin": AI_ORIGIN}, timeout=60)
        if res.status_code != 200:
            print("ai_explainer error:", res.status_code, res.text[:200])
            return None
        text = "".join(b.get("text", "") for b in res.json().get("content", []) if b.get("type") == "text").strip()
        a, b = text.find("{"), text.rfind("}")
        if a < 0 or b <= a:
            return None
        data = json.loads(text[a:b + 1])
        if not isinstance(data, dict) or not isinstance(data.get("script"), str):
            return None
        data["title"] = str(data.get("title") or "")
        data["broll"] = [str(x) for x in _as_list(data.get("broll"))]
        return data
    except Exception as ex:
        print("ai_explainer exception:", ex)
        return None


# ---- tiny Notion block builders ----
def _rt(t):
    return {"rich_text": [{"type": "text", "text": {"content": str(t)[:1900]}}]}


def _h1(t): return {"object": "block", "type": "heading_1", "heading_1": _rt(t)}
def _h2(t): return {"object": "block", "type": "heading_2", "heading_2": _rt(t)}
def _p(t): return {"object": "block", "type": "paragraph", "paragraph": _rt(t)}
def _b(t): return {"object": "block", "type": "bulleted_list_item", "bulleted_list_item": _rt(t)}
def _q(t): return {"object": "block", "type": "quote", "quote": _rt(t)}
def _divider(): return {"object": "block", "type": "divider", "divider": {}}
def _code(t):
    return {"object": "block", "type": "code",
            "code": {"language": "plain text",
                     "rich_text": [{"type": "text", "text": {"content": str(t)[:1990]}}]}}


def _stars(n):
    """Turn an int 1–5 into a ⭐ / ☆ bar (defensive against bad AI output)."""
    try:
        n = max(0, min(5, int(n)))
    except Exception:
        n = 0
    return "⭐" * n + "☆" * (5 - n)


def _lens_badge(lens):
    """Return an emoji + label for the article's primary legal lens."""
    palette = {
        "Constitutional Rights": "🟦", "Criminal Liability": "🟩",
        "Administrative Power": "🟨", "Judicial Review": "🟥",
        "Contractual Obligations": "🟪", "Corporate Governance": "🟫",
        "Statutory Regulation": "🟧", "Islamic/Syariah Law": "🟩",
        "Human Rights": "🟦", "Family Law": "🟪",
    }
    label = (lens or {}).get("label", "") or "Legal Theme"
    return palette.get(label, "🧭"), label


def build_blocks(title_en, title_bm, link, date_str, importance_stars, a):
    """Lean, article-specific Notion blocks from the AI analysis `a` — a 2-3 minute
    read (Snapshot -> 60-Second Read -> Legal Lens -> Legal Breakdown -> Certainty
    -> Interview -> Think Deeper -> Learn More), with the video kit last."""
    v = a.get("video", {}) or {}
    r = a.get("ratings", {}) or {}
    brief = a.get("brief", {}) or {}
    bd = a.get("breakdown", {}) or {}
    cert = a.get("certainty", {}) or {}
    interview = a.get("interview", {}) or {}
    lm = a.get("learn_more", {}) or {}
    lens = a.get("lens", {}) or {}
    lens_emoji, lens_label = _lens_badge(lens)
    areas = ", ".join(a.get("areas") or []) or "—"

    blocks = [
        _h1(f"📰 {title_en[:190]}"),
        _p(f"🇲🇾 {title_bm[:190]}"),
        _p(f"📅 {date_str}   |   🌍 {a.get('jurisdiction', 'Malaysia')}   |   📚 {areas}"),
        _p(f"{lens_emoji} Legal Lens: {lens_label}"),
        _p(f"🔗 Article URL: {link}"),
        _divider(),

        _h2("⭐ Ratings"),
        _b(f"⚖️ Legal Impact:      {_stars(r.get('legal_impact'))}"),
        _b(f"🎓 Interview Value:   {_stars(r.get('interview_value'))}"),
        _b(f"📝 Exam Relevance:    {_stars(r.get('exam_relevance'))}"),
        _b(f"🌍 Public Importance: {_stars(r.get('public_importance'))}"),
        _b(f"🔮 Long-term Signif.: {_stars(r.get('longterm'))}"),
        _divider(),

        _h2("⚡ 60-Second Read"),
        _b(f"📋 Facts: {brief.get('facts', '')}"),
        _b(f"📜 Statute: {brief.get('statute', '')}"),
        _b(f"⭐ Importance: {brief.get('importance', '')}"),

        _h2(f"{lens_emoji} Legal Lens — {lens_label}"),
        _p(lens.get("why", "")),

        _h2("⚖️ Legal Breakdown"),
        _b(f"📖 Legal principle: {bd.get('principle', '')}"),
        _b(f"⚔️ Competing interests: {bd.get('interests', '')}"),
        _b(f"🌍 Practical impact: {bd.get('impact', '')}"),

        _h2("🧪 Fact vs Inference vs Forecast"),
        _b(f"✅ Reported: {cert.get('reported', '')}"),
        _b(f"⚖️ Legal implication: {cert.get('implication', '')}"),
        _b(f"💭 Could develop: {cert.get('forecast', '')}"),

        _h2("🎓 Interview Corner"),
        _b(f"Why interviewers like this: {interview.get('why_topic', '')}"),
        _b(f"One impressive insight: {interview.get('insight', '')}"),
        _b("Likely follow-up questions:"),
    ]
    for fu in (interview.get("followups") or [])[:3]:
        blocks.append(_b(f"    • {fu}"))
    blocks.append(_p(f"🎤 30-second model answer: {interview.get('model_answer', '')}"))

    blocks += [
        _h2("🧠 Think Deeper"),
        _q(a.get("think_deeper", "")),

        _h2("🔗 Learn More"),
        _b(f"📜 Act: {lm.get('act', '')}"),
        _b(f"📕 Case / principle: {lm.get('case', '')}"),
        _b(f"🧩 Related issue: {lm.get('issue', '')}"),
    ]
    return blocks


def build_video_blocks(title_en, title_bm, link, date_str, a):
    """The short-form VIDEO kit on its OWN Notion page — split out from the analysis
    so the two Telegram buttons open different pages."""
    v = a.get("video", {}) or {}
    blocks = [
        _h1(f"🎬 {title_en[:180]}"),
        _p(f"🇲🇾 {title_bm[:180]}"),
        _p(f"📅 {date_str}   |   🔗 {link}"),
        _divider(),
        _h2("🎬 Short-Form Video (record & post ready · ~55–60s)"),
    ]
    hooks = v.get("hooks")
    if not hooks and v.get("hook"):
        hooks = [v.get("hook")]
    if hooks:
        blocks.append(_b("🪝 Hook options (test both):"))
        for h in hooks[:2]:
            blocks.append(_b(f"    • {h}"))
    if v.get("title"):
        blocks.append(_b(f"🏷 Title: {v.get('title')}"))

    blocks.append(_h2("🎤 Word-for-Word Script"))
    blocks.append(_p(v.get("script", "")))

    beats = v.get("beats") or []
    if beats:
        blocks.append(_h2("🎬 Shot List (say / caption / visual)"))
        for i, bt in enumerate(beats[:5]):
            blocks.append(_b(f"{i + 1}. 🗣 {bt.get('say', '')}"))
            blocks.append(_b(f"    💬 {bt.get('caption', '')}   |   🎥 {bt.get('visual', '')}"))
    if v.get("takeaway"):
        blocks.append(_b(f"📌 Pinned-comment takeaway: {v.get('takeaway')}"))

    blocks.append(_h2("📱 Post Kit"))
    blocks.append(_p(f"Caption: {v.get('post_caption', '')}"))
    tags = " ".join(v.get("hashtags") or [])
    if tags:
        blocks.append(_p(f"Hashtags: {tags}"))

    # One-click render block: copy the whole code box, then run LawVideoMaker's
    # make.bat. Backgrounds are the AI's per-sentence b-roll terms (fallback: beat
    # visuals), so each video's footage suits its own topic.
    script_txt = (v.get("script") or "").strip()
    if script_txt:
        broll = v.get("broll") or [bt.get("visual", "") for bt in beats]
        broll = [re.sub(r"\s+", " ", str(x)).strip(" -•|") for x in broll]
        broll = [x for x in broll if x]
        payload = (
            "===LAWVID===\n"
            f"TITLE: {(v.get('title') or title_en)[:70]}\n"
            "SCRIPT:\n"
            f"{script_txt[:1500]}\n"
            "BROLL:\n"
            f"{' | '.join(broll)[:350]}\n"
            "===END==="
        )
        blocks.append(_divider())
        blocks.append(_h2("⚡ One-Click Render Block"))
        blocks.append(_p("Copy this whole box → double-click make.bat in LawVideoMaker → the finished video opens."))
        blocks.append(_code(payload))
    return blocks


def push_to_notion(title_en, title_bm, link, date_str, date_iso, importance_stars, analysis=None):
    # Returns the created page URL on success, or None on failure (so the caller
    # can skip Telegram and retry next run — never posting a duplicate or a
    # broken link).
    if not NOTION_TOKEN:
        print("Error: NOTIONTOKEN environment variable is missing.")
        return None

    if analysis:
        children_blocks = build_blocks(title_en, title_bm, link, date_str, importance_stars, analysis)
    else:
        # No filler here: a generic template would claim things the article never said
        # (and called every story, foreign ones included, a Malaysian issue).
        children_blocks = [
            _h1(f"📰 {title_en[:190]}"),
            _p(f"🇲🇾 {title_bm[:190]}"),
            _p(f"📅 {date_str}   |   {importance_stars}"),
            _p(f"🔗 Article URL: {link}"),
            _divider(),
            _p("The AI analysis was unavailable when this story was posted, so there is no "
               "LENS brief or video script for it. Please read the original article."),
        ]

    return _create_page(title_en, link, date_iso, children_blocks)


def push_video_to_notion(title_en, title_bm, link, date_str, date_iso, analysis):
    """Create a SEPARATE Notion page holding only the video script, so the
    Telegram 'Video Script' button opens the video page (not the analysis)."""
    if not NOTION_TOKEN or not analysis:
        return None
    children_blocks = build_video_blocks(title_en, title_bm, link, date_str, analysis)
    return _create_page(f"🎬 {title_en[:190]}", link, date_iso, children_blocks)


def _create_page(name, link, date_iso, children_blocks):
    """Create one Notion page in the database; returns its URL or None.
    Retries without the Date property if the DB has no Date column."""
    url = "https://api.notion.com/v1/pages"
    properties = {
        "Name": {"title": [{"text": {"content": name[:200]}}]},
        "Source Link": {"url": link},
    }
    if date_iso:
        properties["Date"] = {"date": {"start": date_iso}}

    payload = {"parent": {"database_id": NOTION_DATABASE_ID}, "properties": properties, "children": children_blocks}
    try:
        res = requests.post(url, json=payload, headers=NOTION_HEADERS, timeout=30)
        if res.status_code == 200:
            return res.json().get("url")
        # If the DB has no "Date" column yet, retry without it so posting still works.
        if res.status_code == 400 and date_iso:
            properties.pop("Date", None)
            payload["properties"] = properties
            res = requests.post(url, json=payload, headers=NOTION_HEADERS, timeout=30)
            if res.status_code == 200:
                print("Posted without Date property — add a 'Date' (Date type) column to enable date search.")
                return res.json().get("url")
        print("Notion Error Response:", res.status_code, res.text[:400])
    except Exception as e:
        print("Notion Exception:", e)
    return None


def _esc(t):
    """Escape for Telegram HTML parse mode."""
    return str(t or "").replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def _clip(value, limit):
    """Shorten raw text BEFORE escaping. Cutting the finished HTML could split a tag
    or entity, which makes Telegram reject the whole message."""
    text = str(value or "")
    return text if len(text) <= limit else text[:limit - 1].rstrip() + "…"


def _deliver(payload, label="Telegram Send Status:"):
    """Send one news post. False means it did not go out and should be retried later.

    True also covers a rejection of this particular message (bad link or markup),
    where retrying could never succeed.
    """
    for attempt in range(3):
        res = tg("sendMessage", payload)
        if res is None:
            return False
        print(label, res.status_code)
        if res.status_code == 200:
            return True
        try:
            body = res.json()
            description = str(body.get("description", ""))
            retry_after = int((body.get("parameters") or {}).get("retry_after", 5))
        except Exception:
            description, retry_after = "", 5
        if res.status_code == 429 and attempt < 2:
            time.sleep(min(retry_after, 60) + 1)
            continue
        print("Telegram rejected the message:", description[:200])
        return res.status_code == 400 and bool(
            re.search(r"can't parse|button_|url|too long", description, re.I))
    return False


def _archive_page(page_url):
    """Archive the Notion record of a post that never reached Telegram, so the next
    run treats the story as new instead of silently losing it."""
    page_id = _page_id(page_url)
    if not page_id:
        return
    try:
        res = requests.patch(f"https://api.notion.com/v1/pages/{page_id}", json={"archived": True},
                             headers=NOTION_HEADERS, timeout=30)
        if res.status_code != 200:
            print("Notion archive error:", res.status_code, res.text[:200])
    except Exception as e:
        print("Notion archive exception:", e)


def push_parliament_to_notion(source_title, excerpt, link, published_str, date_iso, section):
    """Archive the original RTM source for deduplication, without generated claims."""
    if not NOTION_TOKEN or not is_official_rtm_url(link):
        return None
    blocks = [
        _h1(source_title),
        _p(f"{parliament_sources()[section]['name']} | Sumber: Berita RTM"),
        _p(f"Tarikh penerbitan: {published_str}"),
        _p(f"Artikel asal: {link}"),
    ]
    if excerpt:
        blocks.extend([_h2("Petikan sumber asal"), _q(parliament_excerpt(excerpt))])
    return _create_page(source_title, link, date_iso, blocks)


def send_parliament_message(source_title, excerpt, published_str, link, section):
    """Post only original official wording and direct official reference links."""
    thread_id = news_thread_id(section)
    if not thread_id or not source_title or not is_official_rtm_url(link):
        print(f"Parliament source/topic not verified — not sending: {section}")
        return False
    source = parliament_sources()[section]
    lines = [
        f"🏛 <b>{_esc(source['name'])}</b>",
        f"<b>{_esc(source_title[:600])}</b>",
        "📡 <b>Sumber:</b> Berita RTM",
        f"📅 {_esc(published_str)}",
    ]
    if excerpt:
        lines.extend(["", "<b>Petikan sumber asal:</b>", _esc(parliament_excerpt(excerpt))])
    buttons = [
        [{"text": "📰 Artikel asal • Berita RTM", "url": link}],
        [{"text": "📺 Tonton di RTMKlik", "url": source["live_url"]}],
        [{"text": "🗓 Aturan Urusan Mesyuarat", "url": source["agenda_url"]},
         {"text": "📄 Hansard rasmi", "url": source["hansard_url"]}],
    ]
    payload = {"chat_id": TELEGRAM_CHAT_ID, "text": "\n".join(lines), "parse_mode": "HTML",
               "reply_markup": {"inline_keyboard": buttons}, "disable_web_page_preview": False}
    # Saved General topic id 1 is addressed by omitting message_thread_id.
    if thread_id != 1:
        payload["message_thread_id"] = thread_id
    return _deliver(payload, "Telegram Parliament Send Status:")


def send_news_message(title_en, title_bm, published_str, importance_stars, notion_url, link,
                      analysis=None, video_url=None, section="local", source_title=None,
                      source_excerpt=None):
    if section in PARLIAMENT_SECTIONS:
        return send_parliament_message(source_title, source_excerpt, published_str, link, section)
    thread_id = news_thread_id(section)
    # Progressive disclosure: the concise 2-3 min read lives in the Telegram
    if not thread_id:
        print(f'News destination missing; not sending to another topic: {section}')
        return False
    # message itself (snapshot + lens + 60-second read + ratings); the buttons
    # deep-link to the full Notion page for interview prep / video / deep analysis.
    a = analysis or {}
    brief = a.get("brief", {}) or {}
    lens = a.get("lens", {}) or {}
    r = a.get("ratings", {}) or {}
    lens_emoji, lens_label = _lens_badge(lens)

    lines = []
    if title_en:
        lines.append(f"🇬🇧 <b>{_esc(_clip(title_en, 400))}</b>")
        if title_bm:
            lines.append(f"🇲🇾 <i>{_esc(_clip(title_bm, 400))}</i>")
    elif title_bm:
        lines.append(f"🇲🇾 <b>{_esc(_clip(title_bm, 400))}</b>")
    else:
        lines.append(f"📰 <b>{_esc(_clip(source_title, 400))}</b>")
    category = a.get("category") or ""
    if category:
        lines.append(f"{_esc(_clip(category, 60))} · 📅 {_esc(published_str)}")
    else:
        if lens.get("label"):
            lines.append(f"{lens_emoji} <b>{_esc(_clip(lens_label, 60))}</b>")
        lines.append(f"📅 {_esc(published_str)}")

    facts = brief.get("facts")
    affects_you = brief.get("affects_you") or brief.get("importance")
    real_angle = brief.get("real_angle")
    statute = str(brief.get("statute") or "").strip()
    if statute.lower() in ("not identified in the supplied source", "none", "n/a", "-"):
        statute = ""

    if facts or affects_you or real_angle or statute:
        lines.append("")
        if facts:
            lines.append(f"📌 <b>What happened:</b> {_esc(_clip(facts, 800))}")
        if affects_you:
            lines.append(f"💡 <b>Why it affects you:</b> {_esc(_clip(affects_you, 800))}")
        if real_angle:
            lines.append(f"🔍 <b>The real angle:</b> {_esc(_clip(real_angle, 800))}")
        if statute:
            lines.append(f"📜 <b>Law / Statute:</b> {_esc(_clip(statute, 400))}")

    message = "\n".join(lines)
    # Clean buttons; reply /prep on any post for on-demand law-student & interview prep.
    kb = [[{"text": "🗂 Saved in Notion", "url": notion_url}]]
    if video_url:
        kb[0].append({"text": "🎬 Video Script", "url": video_url})
    vid_id = _page_id(video_url)
    if vid_id and (a.get("video") or {}).get("script"):
        kb.append([{"text": "🎥 Make AI Video (tap & wait)", "callback_data": f"v:{vid_id}"}])
    kb.append([{"text": "🔗 Baca Artikel / Read Article", "url": link}])
    reply_markup = {"inline_keyboard": kb}
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "reply_markup": reply_markup,
        "disable_web_page_preview": False,
    }
    # Telegram's General topic is represented by saved topic id 1, but the
    # sendMessage API addresses it by omitting message_thread_id. This also
    # applies when General has been renamed to Dewan Rakyat.
    if thread_id and thread_id != 1:
        payload["message_thread_id"] = thread_id
    return _deliver(payload)


# ---------------------------------------------------------------------------
# Main news pipeline
# ---------------------------------------------------------------------------
def fetch_and_post_news(minutes_window=1440, max_posts=20, local_max_posts=8,
                        international_max_posts=4, dewan_negara_max_posts=4,
                        dewan_rakyat_max_posts=4):
    now = datetime.now(timezone.utc)
    try:
        if not NOTION_TOKEN:
            raise RuntimeError('News history credentials unavailable')
        history = load_recent_news_history(requests.post, NOTION_DATABASE_ID, NOTION_HEADERS)
    except Exception as exc:
        print(f'Posting paused to avoid repeats: {exc}')
        return 0
    posted_count = 0
    seen_this_run = set()  # guards against duplicates WITHIN a single run
    seen_links = set()
    configured_sections = {section for section in PARLIAMENT_SECTIONS if news_thread_id(section)}
    # Do not fetch dedicated Parliament feeds until their own topics exist;
    # missing setup must never dump the new feeds into General.
    sources = parliament_sources()
    feed_specs = [("local", url, False) for url in LOCAL_FEED_URLS]
    for url in INTERNATIONAL_FEED_URLS:
        feed_specs.append(("international", url, False))
    for section in PARLIAMENT_SECTIONS:
        if section in configured_sections:
            url = sources[section]["feed_url"]
            if is_official_rtm_url(url):
                feed_specs.append((section, url, True))
            else:
                print(f"Unofficial Parliament feed rejected: {section}")
    feeds = []
    for section, url, authoritative in feed_specs:
        try:
            feed = fetch_news_feed(url)
            feed_entries = list(feed.entries)
            if authoritative:
                feed_entries = [entry for entry in feed_entries
                                if is_official_rtm_url(getattr(entry, "link", None))]
            feeds.append((section, feed_entries, authoritative))
        except Exception as exc:
            print(f"News feed unavailable ({section}): {exc}")
    print("Entries fetched: " + ", ".join(f"{section}={len(entries)}" for section, entries, _ in feeds))
    section_limits = {
        "local": local_max_posts,
        "international": international_max_posts,
        "dewan_negara": dewan_negara_max_posts,
        "dewan_rakyat": dewan_rakyat_max_posts,
    }
    section_counts = {section: 0 for section in section_limits}
    queues = {section: [] for section in section_limits}
    tagged_chambers = {}
    tagged_entries = {}
    for section, feed_entries, authoritative in feeds:
        if not authoritative:
            continue
        for entry in feed_entries:
            key = normalize_title(article_plain_text(getattr(entry, "title", "")))
            if key:
                tagged_chambers.setdefault(("title", key), set()).add(section)
                tagged_entries[(section, "title", key)] = entry
            link = getattr(entry, "link", "")
            if link:
                tagged_chambers.setdefault(("url", link), set()).add(section)
                tagged_entries[(section, "url", link)] = entry
    # First interleave publishers, then interleave the final destinations.
    # Multiple local feeds cannot starve the other three topics of their quota.
    for batch in zip_longest(*(entries for _, entries, _ in feeds)):
        for (source_section, _, authoritative), entry in zip(feeds, batch):
            if entry is None:
                continue
            title = article_plain_text(getattr(entry, "title", ""))
            summary = article_plain_text(getattr(entry, "summary", ""))
            section = route_news_section(source_section, title, summary, configured_sections,
                                         authoritative_chamber=authoritative)
            # The same RTM story can also surface in Google News without its
            # chamber name. Its verified tag should decide its destination even
            # when the local-feed copy is encountered first.
            tagged = (tagged_chambers.get(("title", normalize_title(title)), set()) |
                      tagged_chambers.get(("url", getattr(entry, "link", "")), set()))
            if tagged:
                section = next(iter(tagged)) if len(tagged) == 1 else "local"
                if section in PARLIAMENT_SECTIONS:
                    # A local-news match is only a lookup hint. Every factual
                    # field and the article URL must come from the RTM record.
                    entry = (tagged_entries.get((section, "url", getattr(entry, "link", ""))) or
                             tagged_entries[(section, "title", normalize_title(title))])
                    title = article_plain_text(getattr(entry, "title", ""))
                    summary = article_plain_text(getattr(entry, "summary", ""))
            if section not in PARLIAMENT_SECTIONS and not tagged:
                section = classify_geography(title, summary, getattr(entry, 'link', ''))
                if section is None:
                    print(f'Geography unclear; held back: {title}')
                    continue
            queues[section].append((entry, title, summary))
    entries = [(section, candidate)
               for batch in zip_longest(*queues.values())
               for section, candidate in zip(queues, batch) if candidate is not None]

    failed_sections = set()  # destinations that refused a post during this run

    for section, (entry, source_title, summary) in entries:
        try:
            if posted_count >= max_posts:
                break
            if section_counts[section] >= section_limits[section] or section in failed_sections:
                continue
            # Check the destination first: no AI call or Notion page for a post
            # that has nowhere to go.
            if not news_thread_id(section):
                continue
            link = entry.link

            if section not in PARLIAMENT_SECTIONS and not is_genuinely_legal_or_political(source_title, summary):
                continue

            key = normalize_title(source_title)
            if not key or key in seen_this_run or canonical_url(link) in seen_links or is_duplicate(source_title, link, history):
                continue

            # Time window + date. Dates are Malaysian: in UTC, a story published
            # before 8am would be shown and saved as the previous day.
            is_parliament = section in PARLIAMENT_SECTIONS
            date_iso = None if is_parliament else now.astimezone(MYT).strftime("%Y-%m-%d")
            published_str = "Tarikh penerbitan tidak dinyatakan" if is_parliament else "Today"
            if getattr(entry, 'published_parsed', None):
                pub = datetime.fromtimestamp(calendar.timegm(entry.published_parsed), tz=timezone.utc)
                if now - pub > timedelta(minutes=minutes_window):
                    continue
                pub_myt = pub.astimezone(MYT)
                published_str = pub_myt.strftime("%d %B %Y, %H:%M MYT" if is_parliament else "%d %B %Y")
                date_iso = pub_myt.strftime("%Y-%m-%d")

            # One big story brings a dozen headlines from a dozen outlets: post only the first.
            if not is_parliament and story_is_full(source_title, history, now):
                continue

            # Persistent de-dupe against Notion (fixes the repeats)
            if already_in_notion(source_title, link):
                seen_this_run.add(key)
                seen_links.add(canonical_url(link))
                continue

            title_en = title_bm = importance_stars = ""
            analysis = video_url = None
            if is_parliament:
                # Official-source posts never pass through AI, translation,
                # ratings, invented statute templates, or the video pipeline.
                notion_url = push_parliament_to_notion(source_title, summary, link,
                                                      published_str, date_iso, section)
            else:
                importance_stars = get_importance_rating(source_title, summary)
                title_en, title_bm = bilingual_titles(source_title)
                saved_title = title_en or source_title
                # Checked again in English, so Malay coverage of the same story counts too.
                if saved_title != source_title and (is_duplicate(saved_title, link, history)
                                                    or story_is_full(saved_title, history, now)
                                                    or already_in_notion(saved_title, link)):
                    seen_this_run.add(key)
                    seen_links.add(canonical_url(link))
                    continue
                analysis = ai_lens(saved_title, summary, section=section)
                if analysis and analysis.get("worth_posting") is False:
                    print(f"Skipped low-impact story ({analysis.get('skip_reason') or 'not relevant'}): {source_title}")
                    seen_this_run.add(key)
                    seen_links.add(canonical_url(link))
                    continue
                notion_url = push_to_notion(saved_title, title_bm or "Terjemahan tidak tersedia.", link,
                                            published_str, date_iso, importance_stars, analysis)
            if not notion_url:
                print(f"Notion save failed — not posting (will retry next run): {source_title}")
                continue

            # Separate page for the video script so its Telegram button opens the
            # video (not the analysis). Best-effort: if it fails, there is simply
            # no video button.
            if not is_parliament:
                try:
                    video_url = push_video_to_notion(saved_title, title_bm or "Terjemahan tidak tersedia.",
                                                     link, published_str, date_iso, analysis)
                except Exception as exc:
                    print(f"Video page failed: {exc}")

            delivered = send_news_message(title_en, title_bm, published_str, importance_stars, notion_url, link,
                                          analysis, video_url, section=section, source_title=source_title,
                                          source_excerpt=summary)
            if delivered is False:
                print(f"Telegram delivery failed — will retry next run: {source_title}")
                _archive_page(notion_url)
                _archive_page(video_url)
                failed_sections.add(section)
                continue

            seen_this_run.add(key)
            seen_links.add(canonical_url(link))
            history.append({'title': source_title, 'link': link})
            if not is_parliament and saved_title != source_title:
                history.append({'title': saved_title, 'link': link})
            posted_count += 1
            section_counts[section] += 1
            time.sleep(1)  # be gentle with Telegram rate limits
            if posted_count >= max_posts:
                break  # cap per run so a backlog trickles in over runs, not a flood

        except Exception as _e:
            print(f"Skipping one article due to error: {_e}")
            continue
    print(f"Posted {posted_count} new article(s): " + ", ".join(
        f"{section}={count}" for section, count in section_counts.items()) + ".")
    return posted_count


# ---------------------------------------------------------------------------
# /search-by-date  ── the "search old news" button/command.
# Works on the stateless GitHub-Actions cron: each run it reads pending
# messages, answers any date searches, then acknowledges them so they are
# not handled twice. (So replies arrive within one cron cycle, up to ~30 min —
# not instant. For instant replies you'd need an always-on host / webhook.)
# ---------------------------------------------------------------------------
DATE_FORMATS = ["%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%d.%m.%Y",
                "%d %B %Y", "%d %b %Y", "%B %d %Y", "%B %d, %Y"]


def parse_date_query(text):
    t = re.sub(r'^/search(@\w+)?', '', (text or '').strip(), flags=re.I).strip()
    if not t:
        return None
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(t, fmt).strftime("%Y-%m-%d")
        except ValueError:
            continue
    return None


def query_notion_by_date(date_iso):
    """Articles saved under a date, each with its analysis and video-script pages.

    Returns None if Notion could not be read, which is not the same as "no news".
    """
    if not NOTION_TOKEN:
        return None
    url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
    payload = {"page_size": 100, "filter": {"property": "Date", "date": {"equals": date_iso}}}
    pages = []
    try:
        for _ in range(3):
            res = requests.post(url, json=payload, headers=NOTION_HEADERS, timeout=30)
            if res.status_code != 200:
                print("Notion date query error:", res.status_code, res.text[:300])
                return None
            data = res.json()
            for pg in data.get("results", []):
                props = pg.get("properties", {})
                name = "".join(rt.get("plain_text", "") for rt in props.get("Name", {}).get("title", []))
                pages.append((name or "(untitled)", props.get("Source Link", {}).get("url"), pg.get("url")))
            if not data.get("has_more") or not data.get("next_cursor"):
                break
            payload["start_cursor"] = data["next_cursor"]
    except Exception as e:
        print("Date query exception:", e)
        return None
    # Each article has a second "🎬" page for its script: attach it, don't list it twice.
    videos = {link: page for name, link, page in pages if name.startswith("🎬") and link}
    return [{"title": name, "link": link, "page": page, "video": videos.get(link)}
            for name, link, page in pages if not name.startswith("🎬")]


def _send(chat_id, text, buttons=None, thread=None):
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if buttons:
        payload["reply_markup"] = {"inline_keyboard": buttons}
    # Saved General topic id 1 is addressed by omitting message_thread_id.
    if thread and int(thread) != 1:
        payload["message_thread_id"] = int(thread)
    tg("sendMessage", payload)


def _link(url, label):
    return f'<a href="{_esc(url).replace(chr(34), "&quot;")}">{_esc(label)}</a>'


def run_search(chat_id, query, thread=None):
    """Answer /search <date> with the articles saved under that date."""
    date_iso = parse_date_query(query)
    if not date_iso:
        _send(chat_id, "Send a date like <code>/search 2026-07-15</code> or <code>/search 15 July 2026</code>.",
              thread=thread)
        return
    pretty = datetime.strptime(date_iso, "%Y-%m-%d").strftime("%d %B %Y")
    results = query_notion_by_date(date_iso)
    if results is None:
        _send(chat_id, "⚠️ I couldn't reach the news archive just now. Please try again in a few minutes.",
              thread=thread)
        return
    if not results:
        _send(chat_id, f"📭 No saved articles found for <b>{pretty}</b>.", thread=thread)
        return
    entries = []
    for number, item in enumerate(results[:30], 1):
        title = _clip(item["title"], 250)
        links = []
        if item["page"]:
            links.append(_link(item["page"], "Analysis"))
        if item["video"]:
            links.append(_link(item["video"], "Video script"))
        headline = _link(item["link"], title) if item["link"] else _esc(title)
        entries.append(f"{number}. {headline}" + (f"\n     {' · '.join(links)}" if links else ""))
    shown = f" (showing the first {len(entries)})" if len(results) > len(entries) else ""
    header = f"🗂 <b>{len(results)} article(s) on {pretty}</b>{shown}"
    # A few combined messages, so a busy day does not hit Telegram's rate limit.
    for start in range(0, len(entries), 10):
        block = entries[start:start + 10]
        _send(chat_id, "\n\n".join(([header] if start == 0 else []) + block), thread=thread)
        time.sleep(1)


# ---------------------------------------------------------------------------
# AI video maker — tap "🎥 Make AI Video" and the bot renders + sends the short.
# Heavy deps are installed lazily (only when a video is actually requested), so
# normal news runs stay fast. Backgrounds come from the bundled lib/ clips.
# ---------------------------------------------------------------------------
def _page_id(notion_url):
    """Extract the 32-char Notion page id from a page URL (or None)."""
    if not notion_url:
        return None
    m = re.search(r"([0-9a-fA-F]{32})", notion_url.replace("-", ""))
    return m.group(1) if m else None


def _fetch_render_block(page_id):
    """Read the ===LAWVID=== render payload from a video page's code block."""
    if not NOTION_TOKEN or not page_id:
        return None
    url = f"https://api.notion.com/v1/blocks/{page_id}/children?page_size=100"
    try:
        res = requests.get(url, headers=NOTION_HEADERS, timeout=30)
        if res.status_code != 200:
            print("Notion fetch blocks error:", res.status_code, res.text[:200])
            return None
        for blk in res.json().get("results", []):
            if blk.get("type") == "code":
                rt = blk["code"].get("rich_text", [])
                txt = "".join(x.get("plain_text", "") for x in rt)
                if "===LAWVID===" in txt or "SCRIPT:" in txt.upper():
                    return txt
    except Exception as e:
        print("Notion fetch exception:", e)
    return None


def _parse_render_block(txt):
    """Parse TITLE / SCRIPT / BROLL out of the render payload."""
    title, script, broll = "", txt, []
    if "SCRIPT:" in txt.upper():
        mt = re.search(r"TITLE:\s*(.+)", txt, re.I)
        if mt:
            title = mt.group(1).strip()
        ms = re.search(r"SCRIPT:\s*(.*?)(?:\n\s*BROLL:|\Z)", txt, re.I | re.S)
        if ms:
            script = ms.group(1).strip()
        mb = re.search(r"BROLL:\s*(.*?)(?:\n\s*={2,}|\Z)", txt, re.I | re.S)
        if mb:
            broll = [b.strip(" -•|\t") for b in mb.group(1).replace("\n", "|").split("|") if b.strip(" -•|\t")]
    script = re.sub(r"={3,}[A-Z]*={0,}", "", script).strip()
    return title, script, broll


def _ensure_video_deps():
    """Install the render deps on the runner the first time a video is requested."""
    import importlib
    for mod, pkg in [("numpy", "numpy"), ("PIL", "pillow"),
                     ("edge_tts", "edge-tts"), ("imageio_ffmpeg", "imageio-ffmpeg")]:
        try:
            importlib.import_module(mod)
        except ImportError:
            print(f"Installing {pkg} …")
            subprocess.run([sys.executable, "-m", "pip", "install", "-q", pkg], check=True)


def _send_get_id(chat_id, text, reply_to=None):
    """Send a message and return its message_id (so we can live-edit it)."""
    payload = {"chat_id": chat_id, "text": text, "parse_mode": "HTML", "disable_web_page_preview": True}
    if reply_to:
        payload["reply_to_message_id"] = reply_to
    res = tg("sendMessage", payload)
    try:
        return res.json()["result"]["message_id"]
    except Exception:
        return None


def _edit(chat_id, message_id, text, controls=None):
    if message_id is None:
        return
    payload = {"chat_id": chat_id, "message_id": message_id, "text": text,
               "parse_mode": "HTML", "disable_web_page_preview": True}
    # Telegram removes a message's buttons on edit unless they are sent again.
    if controls:
        payload["reply_markup"] = controls
    tg("editMessageText", payload)


def _controls(cancel_id, paused=False):
    """The ⏸/▶️ and ✖ buttons under a progress message (same as the webhook's)."""
    if not cancel_id:
        return None
    toggle = ({"text": "▶️ Resume", "callback_data": f"r:{cancel_id}"} if paused
              else {"text": "⏸ Pause", "callback_data": f"p:{cancel_id}"})
    return {"inline_keyboard": [[toggle, {"text": "✖ Cancel", "callback_data": f"x:{cancel_id}"}]]}


def _send_video(chat_id, path, caption="", reply_to=None, message_thread_id=None):
    if not TELEGRAM_BOT_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendVideo"
    data = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML", "supports_streaming": "true"}
    if message_thread_id and int(message_thread_id) != 1:
        data["message_thread_id"] = int(message_thread_id)
    elif reply_to:
        data["reply_to_message_id"] = reply_to
    try:
        with open(path, "rb") as f:
            res = requests.post(url, data=data, files={"video": f}, timeout=600)
        if res.status_code == 400 and ("thread not found" in res.text.lower() or "reply" in res.text.lower()):
            print("sendVideo retrying in main chat after 400:", res.text[:200])
            fallback = {"chat_id": chat_id, "caption": caption, "parse_mode": "HTML", "supports_streaming": "true"}
            with open(path, "rb") as f:
                res = requests.post(url, data=fallback, files={"video": f}, timeout=600)
        if res.status_code != 200:
            print("sendVideo error:", res.status_code, res.text[:300])
        return res
    except Exception as e:
        print("sendVideo error:", e)
        return None


class _Cancelled(BaseException):
    """Not an Exception on purpose: the renderer ignores errors from its progress
    callback, which also swallowed this and made ✖ Cancel do nothing."""


_GH_TOK = None
_GH_TOK_READ = False
def _gh_token():
    """The workflow's token (or the one actions/checkout persisted in git config), so
    GitHub calls are AUTHENTICATED (5000/hr) rather than unauthenticated (60/hr)."""
    global _GH_TOK, _GH_TOK_READ
    if BOT_GH_TOKEN or os.getenv("GITHUB_TOKEN"):
        return BOT_GH_TOKEN or os.getenv("GITHUB_TOKEN")
    if not _GH_TOK_READ:
        _GH_TOK_READ = True
        try:
            import base64
            out = subprocess.run(["git", "config", "--get", "http.https://github.com/.extraheader"],
                                 capture_output=True, text=True).stdout.strip()
            if "basic " in out.lower():
                dec = base64.b64decode(out.split()[-1]).decode("utf-8", "ignore")
                if ":" in dec:
                    _GH_TOK = dec.split(":", 1)[1].strip()
        except Exception:
            pass
    return _GH_TOK


def _record_background_usage(video_sequence, sources):
    """Persist the completed video's source plates for the next queued job.

    The webhook copies this list into the following job as an exclusion set, so
    consecutive Telegram videos never use the same source illustration. Updates
    use GitHub's blob SHA for optimistic concurrency and preserve newer sequence
    reservations if a webhook writes the file while rendering is in progress.
    """
    if not video_sequence or not sources:
        return False
    token = _gh_token()
    if not token:
        print("background history: no GitHub token; sequence transform still active")
        return False
    import base64
    url = f"https://api.github.com/repos/{BOT_REPO}/contents/background_state.json"
    headers = {
        "Accept": "application/vnd.github+json",
        "Authorization": f"Bearer {token}",
        "Content-Type": "application/json",
        "User-Agent": "lawbot",
    }
    try:
        sequence = int(video_sequence)
    except (TypeError, ValueError):
        return False
    for _ in range(4):
        sha = None; state = {}
        try:
            got = requests.get(url + "?ref=main", headers=headers, timeout=12)
            if got.status_code == 200:
                item = got.json(); sha = item.get("sha")
                state = json.loads(base64.b64decode(item.get("content", "")).decode("utf-8"))
        except Exception:
            state = {}
        if int(state.get("last_completed_sequence") or 0) > sequence:
            return True
        state.update({
            "next_sequence": max(int(state.get("next_sequence") or 1), sequence + 1),
            "last_completed_sequence": sequence,
            "last_sources": sorted({str(x).replace("\\", "/") for x in sources if x}),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        })
        body = {
            "message": "record video backgrounds",
            "content": base64.b64encode(json.dumps(state, separators=(",", ":")).encode("utf-8")).decode("ascii"),
            "branch": "main",
        }
        if sha:
            body["sha"] = sha
        try:
            put = requests.put(url, headers=headers, json=body, timeout=15)
            if put.status_code in (200, 201):
                return True
        except Exception:
            pass
    print("background history: GitHub update failed after retries")
    return False


def _gh_headers():
    headers = {"Accept": "application/vnd.github+json", "User-Agent": "lawbot"}
    token = _gh_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    return headers


def _flag_exists(name):
    try:
        r = requests.get(f"https://api.github.com/repos/{BOT_REPO}/contents/{name}?ref=main",
                         headers=_gh_headers(), timeout=8)
        return r.status_code == 200
    except Exception:
        return False


def _is_cancelled(cancel_id):
    """cancel_<id>.flag is written by the ✖ Cancel button."""
    return bool(cancel_id) and _flag_exists(f"cancel_{cancel_id}.flag")


def _is_paused(cancel_id):
    """pause_<id>.flag exists while ⏸ Pause is active (removed by ▶️ Resume)."""
    return bool(cancel_id) and _flag_exists(f"pause_{cancel_id}.flag")


def _toon_on():
    """Cartoon-style toggle: True if toon.json in the repo says {"on": true}.
    Default False (real stock footage). Set via the /toon command in the webhook."""
    try:
        if os.path.exists("toon.json"):
            return bool(json.load(open("toon.json", encoding="utf-8")).get("on"))
    except Exception:
        pass
    return False


def _voice_choice():
    """Video voiceover preset from voicecfg.json (sg, sg_f, bm, bm_f, us). Defaults to sg."""
    try:
        if os.path.exists("voicecfg.json"):
            val = str(json.load(open("voicecfg.json", encoding="utf-8")).get("voice") or "").strip().lower()
            if val:
                return val
    except Exception:
        pass
    return "sg"


def render_and_send(chat_id, title, script, broll, reply_to=None, mid=None,
                    cancel_id=None, thread=None, toon=None, video_sequence=None,
                    avoid_backgrounds=None):
    """Render the video and send it, editing a live % progress message. If `mid`
    is given (a status message the webhook already posted) we edit that one so it
    updates instantly; otherwise we create it. If `cancel_id` is given we abort
    when its cancel flag appears. Blocks a few minutes."""
    label = (title or "your video").strip()
    lab = _esc(label[:80])

    def bar(p):
        f = max(0, min(10, int(round(p / 10))))
        return "▓" * f + "░" * (10 - f)

    if mid is None:
        mid = _send_get_id(chat_id,
                           f"🎬 <b>Making AI video</b> for:\n“{lab}”\n\n{bar(0)}  0%\n<i>Starting…</i>",
                           reply_to)
    controls = _controls(cancel_id)
    state = {"pct": -100, "t": 0.0}

    def on_progress(pct, lbl):
        if _is_cancelled(cancel_id):
            raise _Cancelled()
        # Pause: block here while pause_<id>.flag exists, until Resume or a safety
        # timeout (so the runner never hangs). Cancel still works while paused.
        waited = 0
        while _is_paused(cancel_id):
            if _is_cancelled(cancel_id):
                raise _Cancelled()
            if waited == 0:
                _edit(chat_id, mid, f"⏸ <b>Paused</b> — “{lab}” at {int(pct)}%.\nTap ▶️ Resume to continue.",
                      _controls(cancel_id, paused=True))
            time.sleep(4)
            waited += 4
            if waited >= 600:   # auto-resume after 10 min
                _delete_repo_file(f"pause_{cancel_id}.flag")   # or it would pause again at once
                break
        if waited > 0:
            state["pct"] = -100   # force a fresh progress edit now that we've resumed
        # Throttle edits to avoid Telegram rate limits: only when the bar jumps
        # ≥4% AND ≥1.6s since the last edit (always send 100%).
        now = time.time()
        if pct >= 100 or (pct - state["pct"] >= 4 and now - state["t"] >= 1.6):
            state["pct"] = pct
            state["t"] = now
            _edit(chat_id, mid, f"🎬 <b>Making AI video</b> for:\n“{lab}”\n\n{bar(pct)}  {pct}%\n<i>{_esc(lbl or 'Rendering')}…</i>",
                  controls)

    try:
        _edit(chat_id, mid, f"🎬 <b>Making AI video</b> for:\n“{lab}”\n\n{bar(0)}  0%\n<i>Warming up the render engine…</i>",
              controls)
        _ensure_video_deps()
        import video_maker
        out = os.path.join(os.getcwd(), "ai_short.mp4")
        if os.path.exists(out):   # never send the previous job's video if this one fails
            os.remove(out)
        use_toon = _toon_on() if toon is None else toon
        used_backgrounds = []
        video_maker.render(title or "Malaysian Law", script, broll, out,
                           progress=on_progress, toon=use_toon,
                           video_sequence=video_sequence,
                           avoid_backgrounds=avoid_backgrounds,
                           scene_usage=used_backgrounds,
                           voice=_voice_choice())
        if use_toon:
            _record_background_usage(video_sequence, used_backgrounds)
        _edit(chat_id, mid, f"✅ <b>Video ready</b> for “{lab}” — uploading… 📤")
        res = _send_video(chat_id, out,
                          caption=f"🎬 <b>{lab}</b>\nYour AI law short — ready to post! 😄",
                          reply_to=reply_to, message_thread_id=thread)
        if res is None or res.status_code != 200:
            detail = ""
            try:
                detail = str((res.json() or {}).get("description") or "")[:120] if res is not None else ""
            except Exception:
                pass
            suffix = f" ({detail})" if detail else " File may be too large."
            _edit(chat_id, mid, f"⚠️ Rendered “{lab}” but upload failed (status {getattr(res, 'status_code', '?')}).{_esc(suffix)}")
    except _Cancelled:
        _edit(chat_id, mid, f"❌ <b>Cancelled.</b> No video made.")
    except Exception as e:
        import traceback
        traceback.print_exc()
        _edit(chat_id, mid, f"⚠️ Sorry, the video render failed for “{lab}”: {_esc(str(e)[:150])}")
    finally:
        if cancel_id:   # clear this job's button flags from the repo
            for name in (f"cancel_{cancel_id}.flag", f"pause_{cancel_id}.flag"):
                if _flag_exists(name):
                    _delete_repo_file(name)


# ---- webhook job queue: the Vercel webhook writes jobs/*.json + triggers a run ----
def _put_repo_json(path, obj, message):
    """Write a JSON config file to main via the GitHub Contents API."""
    import base64
    url = f"https://api.github.com/repos/{BOT_REPO}/contents/{path}"
    content = base64.b64encode(json.dumps(obj).encode("utf-8")).decode("ascii")
    for attempt in range(4):
        try:
            got = requests.get(url + "?ref=main", headers=_gh_headers(), timeout=15)
            body = {"message": message, "content": content, "branch": "main"}
            if got.status_code == 200:
                body["sha"] = got.json().get("sha")
            res = requests.put(url, headers=_gh_headers(), timeout=15, json=body)
            if res.status_code in (200, 201):
                return True
        except Exception as e:
            print("put repo file error:", path, e)
        time.sleep(1 + attempt)
    return False


def _archive_all_notion_pages():
    """Archive all active pages in the Notion news database so the feed starts fresh."""
    if not NOTION_TOKEN:
        return 0
    url = f"https://api.notion.com/v1/databases/{NOTION_DATABASE_ID}/query"
    archived = 0
    for _ in range(30):
        res = requests.post(url, json={"page_size": 100}, headers=NOTION_HEADERS, timeout=30)
        if res.status_code != 200:
            print("Reset Notion query error:", res.status_code, res.text[:200])
            break
        results = res.json().get("results") or []
        if not results:
            break
        for pg in results:
            pid = pg.get("id")
            if not pid:
                continue
            r = requests.patch(f"https://api.notion.com/v1/pages/{pid}", json={"archived": True},
                               headers=NOTION_HEADERS, timeout=30)
            if r.status_code == 200:
                archived += 1
        if len(results) < 100:
            break
    return archived


def run_reset_news(chat_id, thread=None):
    """Wipe old Local & International topics (delete + recreate) and archive old Notion news."""
    cfg = load_news_topics()
    target_chat = cfg.get("chat_id") or chat_id or TELEGRAM_CHAT_ID
    recreated = []
    for key, label in (("local_thread_id", "🇲🇾 Local News"),
                       ("international_thread_id", "🌍 International News")):
        old_id = cfg.get(key)
        if old_id and int(old_id) != 1:
            tg("deleteForumTopic", {"chat_id": target_chat, "message_thread_id": int(old_id)})
        created = tg("createForumTopic", {"chat_id": target_chat, "name": label})
        new_id = None
        try:
            new_id = created.json().get("result", {}).get("message_thread_id") if created else None
        except Exception:
            new_id = None
        if new_id:
            cfg["chat_id"] = target_chat
            cfg[key] = new_id
            recreated.append((label, new_id))
    if recreated:
        try:
            with open(NEWS_CONFIG_FILE, "w", encoding="utf-8") as fh:
                json.dump(cfg, fh)
        except OSError:
            pass
        _put_repo_json("newscfg.json", cfg, "news-bot: recreate clean news topics")
        for label, new_id in recreated:
            _send(target_chat, f"✅ Fresh {label} topic ready! Only high-impact, relatable news will be posted here.",
                  thread=new_id)
    archived = _archive_all_notion_pages()
    summary_thread = cfg.get("local_thread_id") or thread
    _send(target_chat,
          f"🧹 <b>Reset complete!</b>\n• Recreated {len(recreated)} clean news topic(s)\n"
          f"• Archived {archived} old Notion page(s)\n\n"
          "Send <code>/news</code> when you want the first fresh batch, or wait for the next scheduled run.",
          thread=summary_thread)
    return {"recreated": len(recreated), "archived": archived}


def _delete_repo_file(path):
    """Delete a job or flag file on main through the GitHub API. Unlike `git push`,
    this cannot silently fail because the webhook committed something meanwhile."""
    url = f"https://api.github.com/repos/{BOT_REPO}/contents/{path}"
    for attempt in range(4):
        try:
            got = requests.get(url + "?ref=main", headers=_gh_headers(), timeout=15)
            if got.status_code == 404:
                return True
            res = requests.delete(url, headers=_gh_headers(), timeout=15, json={
                "message": f"news-bot: clear {path}", "sha": got.json()["sha"], "branch": "main"})
            if res.status_code == 200:
                return True
            print("delete repo file:", path, res.status_code)
        except Exception as e:
            print("delete repo file error:", path, e)
        time.sleep(1 + attempt)
    return False


def pending_job_files():
    """Every queued job, oldest first. Each has its own file, so two requests made
    close together no longer overwrite each other."""
    files = sorted(glob.glob("jobs/*.json"))
    if os.path.exists("job.json"):   # queued by the previous webhook version
        files.insert(0, "job.json")
    return [name.replace(os.sep, "/") for name in files]


def run_pending_jobs():
    """Run everything the webhook queued. Returns True if one of the jobs already
    checked for news, so the caller need not do it again."""
    checked_news = False
    for path in pending_job_files():
        checked_news = run_job(path) or checked_news
    return checked_news


def run_job(path):
    """Run one queued job and clear it. Returns True if it was a news check."""
    try:
        with open(path, encoding="utf-8") as fh:
            job = json.load(fh)
    except Exception:
        job = {}
    _delete_repo_file(path)   # clear first so it can never double-run
    if not isinstance(job, dict):
        return False
    t = job.get("type"); chat = job.get("chat_id")
    pmid = job.get("progress_msg_id"); reply = job.get("reply_to")
    thread = job.get("message_thread_id")
    video_sequence = job.get("background_sequence")
    avoid_backgrounds = job.get("avoid_backgrounds") or []
    # Only abandoned jobs are dropped (>40 min, longer than the runner's cadence).
    if job.get("ts") and time.time() - job["ts"] > 2400:
        _edit(chat, pmid, "⌛ This request expired before it could run. Please try again.")
        return False
    try:
        if t in ("render", "vtest", "explain") and _is_cancelled(pmid):
            _edit(chat, pmid, "❌ <b>Cancelled.</b> No video made.")
            _delete_repo_file(f"cancel_{pmid}.flag")
        elif t == "render":
            payload = _fetch_render_block(job.get("page_id"))
            if not payload:
                _edit(chat, pmid, "⚠️ Couldn't find the render data on that page."); return False
            title, script, broll = _parse_render_block(payload)
            if not script:
                _edit(chat, pmid, "⚠️ No script found to render."); return False
            render_and_send(chat, title, script, broll, reply_to=reply, mid=pmid,
                            cancel_id=pmid, thread=thread, video_sequence=video_sequence,
                            avoid_backgrounds=avoid_backgrounds)
        elif t == "vtest":
            render_and_send(chat, "Test video",
                            "Here's a quick test of the AI video maker. It builds the voice, the captions, "
                            "and the cartoon host on real backgrounds. If you can see this, everything works. "
                            "Follow for more Malaysian law, made simple.",
                            ["courtroom gavel", "parliament building", "law book pages", "kuala lumpur skyline"],
                            reply_to=reply, mid=pmid, cancel_id=pmid, thread=thread,
                            video_sequence=video_sequence, avoid_backgrounds=avoid_backgrounds)
        elif t == "explain":
            topic = job.get("topic") or "Malaysian law"
            _edit(chat, pmid, f"📚 <b>Making explainer:</b> {_esc(topic[:60])}\n\n░░░░░░░░░░  0%\n<i>Writing an accurate, grounded script…</i>",
                  _controls(pmid))
            data = ai_explainer(topic)
            if not data or not data.get("script"):
                _edit(chat, pmid, f"⚠️ Couldn't write an accurate script for “{_esc(topic[:60])}”. Try rephrasing the topic.")
                return False
            render_and_send(chat, data.get("title") or topic, data["script"], data.get("broll") or [],
                            reply_to=reply, mid=pmid, cancel_id=pmid, thread=thread,
                            video_sequence=video_sequence, avoid_backgrounds=avoid_backgrounds)
        elif t == "search":
            run_search(chat, job.get("query"), thread=thread)
        elif t == "prep":
            run_prep(chat, job.get("topic") or "Malaysian law", thread=thread, mid=pmid)
        elif t == "resetnews":
            run_reset_news(chat, thread=thread)
        elif t == "news":
            posted = fetch_and_post_news(minutes_window=1440)
            if chat and not posted:
                _send(chat, "📭 <b>No news yet!</b> Nothing new since the last update — I'll keep watching. ⚖️",
                      thread=thread)
            return True
    except Exception as e:
        print("run_job error:", e)
        if chat and pmid:
            _edit(chat, pmid, f"⚠️ Job failed: {_esc(str(e)[:150])}")
    return False


def handle_update(u):
    """Handle ONE Telegram update (used by both the cron poller and the always-on bot)."""
    # Button taps (callback queries) — e.g. "🎥 Make AI Video".
    cq = u.get("callback_query")
    if cq:
        data = cq.get("data") or ""
        cq_msg = cq.get("message") or {}
        cq_chat = cq_msg.get("chat", {}).get("id")
        cq_mid = cq_msg.get("message_id")   # the news post — reply under it
        tg("answerCallbackQuery", {"callback_query_id": cq["id"], "text": "🎬 Starting your video…"})
        if data.startswith("v:") and cq_chat is not None:
            payload = _fetch_render_block(data[2:])
            if not payload:
                _send(cq_chat, "⚠️ Couldn't find the render data on that page (older posts don't have it yet). Try a fresh news post.")
                return
            title, script, broll = _parse_render_block(payload)
            if script:
                render_and_send(cq_chat, title, script, broll, reply_to=cq_mid)
            else:
                _send(cq_chat, "⚠️ No script found to render on that page.")
        return
    msg = u.get("message") or u.get("channel_post")
    if not msg:
        return
    text = (msg.get("text") or "").strip()
    chat_id = msg.get("chat", {}).get("id")
    if not text or chat_id is None:
        return

    # Diagnostic: log the chat id of every update so we can find the correct
    # TELEGRAM_CHAT_ID after a group migration (supergroup ids change).
    chat_type = msg.get("chat", {}).get("type")
    print(f"Received update from chat_id={chat_id} (type={chat_type}) text={text[:40]!r}")

    low = text.lower()
    if low.startswith("/vtest"):
        # Render a canned short end-to-end — tests the whole video pipeline.
        render_and_send(
            chat_id, "Test video",
            "Here's a quick test of the AI video maker. It builds the voice, the captions, "
            "and the cartoon host on real backgrounds. If you can see this, everything works. "
            "Follow for more Malaysian law, made simple.",
            ["courtroom gavel", "parliament building", "law book pages", "kuala lumpur skyline"],
            reply_to=msg.get("message_id"))
        return

    if low.startswith("/id"):
        _send(chat_id, f"🆔 This chat's ID is:\n<code>{chat_id}</code>\n\nSet this as the bot's TELEGRAM_CHAT_ID secret so news posts here.")
        return

    if low.startswith("/start") or low.startswith("/help"):
        _send(chat_id,
              "⚖️ <b>Malaysian Legal News Bot</b>\n\n"
              "📰 <code>/news</code> — check for the latest news right now\n"
              "🗂 <code>/setupnews</code> — create separate Local and International news topics\n"
              "🏛 <code>/setupparliament</code> — create Dewan Negara and Dewan Rakyat topics with RTM links\n"
              "🔎 <code>/search YYYY-MM-DD</code> — find past news by date "
              "(e.g. <code>/search 2026-07-15</code>, also accepts <code>15/07/2026</code> or <code>15 July 2026</code>)\n\n"
              "I also post fresh legal news automatically as it breaks.")
        return

    if low.startswith("/news"):
        # Check for fresh news on demand. Posts any new articles to the group
        # (deduped, so never a repeat); if nothing new, say so.
        _send(chat_id, "🔍 Checking for the latest legal news…")
        try:
            posted = fetch_and_post_news(minutes_window=1440)
        except Exception as e:
            print("/news fetch error:", e)
            posted = 0
        if not posted:
            _send(chat_id, "📭 <b>No news yet!</b>\nNothing new since the last update — I'll keep watching and post the moment something breaks. ⚖️")
        return

    if low.startswith("/search") or parse_date_query(text):
        run_search(chat_id, text, thread=msg.get("message_thread_id"))


def handle_commands():
    """Cron mode: drain pending updates, answer them, then acknowledge."""
    res = tg("getUpdates", params={"timeout": 0})
    if res is None or res.status_code != 200:
        return
    updates = res.json().get("result", [])
    if not updates:
        return
    last_id = None
    for u in updates:
        last_id = u["update_id"]
        try:
            handle_update(u)
        except Exception as e:
            print("handle_update error:", e)
    # Acknowledge processed updates so they aren't handled again next run.
    if last_id is not None:
        tg("getUpdates", params={"offset": last_id + 1, "timeout": 0})


def set_commands():
    tg("setMyCommands", {"commands": [
        {"command": "news", "description": "Check for the latest high-impact news now"},
        {"command": "prep", "description": "On-demand law & interview prep brief (/prep <topic>)"},
        {"command": "setupprep", "description": "Create the Law & Interview Prep topic"},
        {"command": "setupnews", "description": "Split local and international news into topics"},
        {"command": "setupparliament", "description": "Create Dewan Negara and Dewan Rakyat topics"},
        {"command": "search", "description": "Search past news by date (e.g. /search 2026-07-15)"},
        {"command": "help", "description": "How to use this bot"},
    ]})


if __name__ == "__main__":
    set_commands()        # register the /search command menu (idempotent)
    if not run_pending_jobs():   # videos/searches queued by the webhook never skip the news
        handle_commands()     # pre-webhook fallback (harmless 409 once the webhook is live)
        fetch_and_post_news(minutes_window=1440)   # post fresh news (no repeats)
