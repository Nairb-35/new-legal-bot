"""Pure, conservative geography and duplicate rules for the news pipeline.

The article's own words decide its geography. The publisher counts only when they
name no country at all: a Malaysian outlet's story is then taken as Malaysian,
and anyone else's stays unclassified instead of going to whichever feed found it.
"""

import functools
import html
import re
import unicodedata
from collections import Counter
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit


_MALAYSIAN_OUTLETS = (
    "Free Malaysia Today", "Free Malaysia Today (FMT)", "FMT", "Malay Mail",
    "The Star", "TheStar", "The Star Online", "Bernama", "Berita RTM", "RTM",
    "New Straits Times", "NST Online", "NST", "The Edge Malaysia",
    "The Edge", "The Sun Daily", "TheSun", "The Sun", "The Sun Malaysia", "Malaysiakini",
    "Sinar Harian", "Harian Metro", "Astro Awani", "Malaysia Gazette",
    "MalaysiaGazette", "Berita Harian", "The Vibes", "The Malaysian Reserve",
    "Focus Malaysia", "CodeBlue", "The Rakyat Post", "TRP | The Rakyat Post",
)
_PUBLISHERS = _MALAYSIAN_OUTLETS + (
    "Reuters", "AP", "Associated Press", "The Associated Press", "AP News",
    "BBC", "BBC News", "The Guardian", "CNN", "Al Jazeera", "The Straits Times",
    "Channel NewsAsia", "Channel News Asia", "CNA", "SCMP", "South China Morning Post",
    "Financial Times",
)
_MALAYSIAN_DOMAINS = (
    "bernama.com", "freemalaysiatoday.com", "thestar.com.my", "malaymail.com",
    "rtm.gov.my",
)
_PUBLISHER_DOMAINS = _MALAYSIAN_DOMAINS + (
    "reuters.com", "apnews.com", "bbc.com", "bbc.co.uk",
    "theguardian.com", "cnn.com", "aljazeera.com", "straitstimes.com",
    "channelnewsasia.com", "scmp.com", "ft.com",
)


def _publisher_pattern(names, domains):
    return ("(?:" + "|".join(re.escape(p) for p in sorted(names, key=len, reverse=True))
            + "|(?:[a-z0-9-]+\\.)*(?:" + "|".join(re.escape(p) for p in domains) + "))")


_PUBLISHER_PATTERN = _publisher_pattern(_PUBLISHERS, _PUBLISHER_DOMAINS)
_SEPARATOR = r"\s+[\-|\u2013\u2014]\s*"
_PUBLISHER_SUFFIX = re.compile(_SEPARATOR + _PUBLISHER_PATTERN + r"\s*$", re.I)
_MALAYSIAN_OUTLET_SUFFIX = re.compile(
    _SEPARATOR + _publisher_pattern(_MALAYSIAN_OUTLETS, _MALAYSIAN_DOMAINS) + r"\s*$", re.I)
_PUBLISHER_WORDS = re.compile(r"(?<!\w)" + _PUBLISHER_PATTERN + r"(?!\w)", re.I)
_DOMAIN_TEXT = re.compile(r"\b(?:https?://)?(?:[a-z0-9-]+\.)+(?:com|org|net|edu|gov|my|sg|uk|au|id|io|news|co)(?:/[^\s]*)?\b", re.I)


def _plain(value):
    return unicodedata.normalize("NFKC", html.unescape(re.sub(r"<[^>]*>", " ", str(value or ""))))


def _without_publisher(title):
    text = _plain(title).strip()
    while True:
        clean = _PUBLISHER_SUFFIX.sub("", text).strip()
        if clean == text:
            return clean
        text = clean


def strip_publishers(text):
    """Remove outlet names so e.g. 'Malaysia Gazette' is not read as article wording."""
    return _PUBLISHER_WORDS.sub(" ", _without_publisher(text))


def normalize_headline(title):
    """Return a case/punctuation-normalized comparison key, removing known publishers only."""
    text = _without_publisher(title).casefold()
    # A re-issue tagged "[UPDATED]" or "[WATCH]" is still the same story.
    text = re.sub(r"\[\s*(?:updated?|watch|video)\s*\]", " ", text)
    # Treat formatting of thousands identically without erasing decimal values.
    text = re.sub(r"(?<=\d),(?=\d{3}(?:\D|$))", "", text)
    return " ".join(re.findall(r"[^\W_]+", text, flags=re.UNICODE))


def _terms(values):
    return re.compile(r"(?<!\w)(?:" + "|".join(re.escape(v) for v in sorted(values, key=len, reverse=True)) + r")(?!\w)", re.I)


_MALAYSIAN_PLACES = _terms((
    "Malaysia", "Malaysian", "Malaysians", "Malaysian-owned",
    "Johor", "Kedah", "Kelantan", "Melaka", "Malacca", "Negeri Sembilan",
    "Pahang", "Penang", "Pulau Pinang", "Perak", "Perlis", "Sabah", "Sarawak",
    "Selangor", "Terengganu", "Kuala Lumpur", "Putrajaya", "Labuan",
    "Petaling Jaya", "Shah Alam", "Johor Bahru", "Alor Setar", "Kota Bharu",
    "Kota Kinabalu", "Kuala Terengganu", "Kuching", "Miri", "Bintulu", "Sibu",
    "Sandakan", "Tawau", "Seremban", "Kuantan", "Ipoh", "Batu Pahat", "Klang",
    "Kajang", "Sepang", "Sungai Petani", "Kulim", "Taiping", "Temerloh",
    "Lahad Datu", "Cheras", "Ampang", "Bentong", "Port Dickson", "Langkawi",
    "Cyberjaya", "Kemaman", "Setapak", "Selayang", "Gombak", "Kota Tinggi",
    "Bukit Mertajam", "Kuala Selangor", "Kuala Kangsar", "Pasir Gudang",
    "Kepong", "Sentul", "Brickfields", "Bangsar", "Wangsa Maju", "Puchong",
    "Subang Jaya", "Rawang", "Sungai Buloh", "Seri Kembangan", "Dengkil",
    "Muar", "Segamat", "Kluang", "Pontian", "Mersing", "Kulai", "Iskandar Puteri",
    "Seberang Perai", "Butterworth", "Nibong Tebal", "Jitra", "Pasir Mas",
    "Gua Musang", "Kuala Krai", "Besut", "Dungun", "Raub", "Jerantut",
    "Cameron Highlands", "Genting Highlands", "Teluk Intan", "Manjung",
    "Batu Gajah", "Sungei Ujong", "Marudi", "Mukah", "Sarikei", "Kanowit",
    "Pendang", "Baling", "Bachok", "Machang", "Pasir Puteh", "Kuala Nerus", "Marang",
    "Setiu", "Kuala Lipis", "Rompin", "Parit Buntar", "Bagan Serai", "Tapah",
    "Seri Iskandar", "Kuala Langat", "Sabak Bernam", "Hulu Selangor", "Tampin",
    "Rembau", "Jempol", "Alor Gajah", "Jasin", "Tangkak", "Kota Marudu", "Ranau",
    "Tuaran", "Sri Aman", "Serian", "Samarahan", "Sunway", "Bukit Jalil", "Damansara",
    "Senawang", "Skudai", "Bayan Lepas", "Batu Caves",
    "Lundu", "Limbang", "Semporna", "Keningau", "Penampang", "Kudat",
))
_MALAYSIAN_INSTITUTIONS = _terms((
    "PDRM", "SPRM", "MACC", "Royal Malaysia Police", "Royal Malaysian Police",
    "Malaysian Anti-Corruption Commission", "Bank Negara Malaysia", "Bank Negara",
    "BNM", "KWSP", "PERKESO", "SOCSO", "KPKT", "JPJ", "LHDN", "KKM", "KPDN",
    "Jabatan Peguam Negara", "Mahkamah Persekutuan", "UMNO", "Bersatu",
    "Perikatan Nasional", "Pakatan Harapan", "Barisan Nasional",
    "Parti Amanah Negara", "Malaysian Chinese Association",
    "Tabung Haji", "TH RCI", "Felda", "Petronas", "Khazanah", "Pakatan",
    "Agong", "Yang di-Pertuan Agong",
    "Bukit Aman", "SOSMA", "AUKU", "MPOB", "Bursa Securities", "ECRL", "Jana Wibawa",
))
# Matched case-sensitively: in lower case several of these are ordinary words.
_MALAYSIAN_ACRONYMS = re.compile(
    r"(?<![\w-])(?:SPM|STPM|USM|UKM|UPM|UiTM|KDN|RELA|RMAF|Rmaf|NADMA|MARDI|MCMC|KLIA|1MDB|MA63|PKR|DAP|PAS|MyKad|Undang)(?![\w-])")
# Money, short forms and honorifics that Malaysian headlines use.
_MALAYSIAN_MARKS = re.compile(
    r"(?<![A-Za-z])RM\s?\d|(?<!\w)(?:(?i:ringgit|datuk|tan sri)|[MS]['’](?:sia|sians?|wak))(?!\w)")
_MALAYSIAN_PEOPLE = _terms((
    "Anwar Ibrahim", "PM Anwar", "Najib Razak", "Muhyiddin Yassin",
    "Mahathir Mohamad", "Ismail Sabri", "Zahid Hamidi", "Ahmad Zahid",
    "Rafizi Ramli", "Nik Nazmi", "Tengku Zafrul", "Saifuddin Nasution",
    "Fahmi Fadzil", "Anthony Loke", "Nga Kor Ming", "Amir Hamzah Azizan",
    "Gobind Singh Deo", "Hannah Yeoh", "Dzulkefly Ahmad", "Azalina Othman",
    "Abdul Hadi Awang", "Syed Saddiq", "Lim Guan Eng", "Sultan Ibrahim",
    "DPM Zahid", "Mahathir", "Azam Baki", "Baru Bian", "Mohamad Sabu", "Wan Azizah",
    "Shamsul Iskandar",
))
# Names and Malay civic words that are common in Malaysian headlines but not unique
# to Malaysia: they count only when no other country is mentioned.
_MALAYSIAN_HINTS = _terms((
    "Anwar", "Zahid", "Rafizi", "Azalina", "Gobind", "Takiyuddin", "Hadi", "Fahmi",
    "Dzulkefly", "Saifuddin", "Fadhlina", "Ramanan", "Najib", "Muhyiddin", "Johari",
    "mahkamah", "polis", "parlimen", "rasuah", "jenayah", "siasatan", "kerajaan",
    "rakyat", "pilihan raya", "parang", "Dewan", "Exco",
    "bunuh", "dibunuh", "pembunuhan", "direman", "dipenjara", "ditembak", "ditikam",
    "sebatan", "suspek", "mangsa", "investigation papers",
))
# Malaysia inherited English law, so a local Bill replacing it is not a British story.
_INHERITED_LAW = re.compile(r"\b(?:reliance on|replac(?:e|es|ed|ing))\s+(?:British|English|UK)\s+laws?\b", re.I)
# RTM sometimes translates Indonesia's DPR as Dewan Rakyat, so an Indonesian
# subject (and only that) overrides these two chamber names.
_MALAYSIAN_CHAMBERS = _terms(("Dewan Rakyat", "Dewan Negara"))
_INDONESIAN = _terms(("Indonesia", "Indonesian", "Jakarta", "Prabowo", "DPR"))
_FOREIGN = _terms((
    "United States", "United States of America", "Amerika Syarikat", "American",
    "Americans", "United Kingdom", "Britain", "British", "England", "English court",
    "Scotland", "Scottish", "Wales", "Welsh", "Northern Ireland", "Ireland", "Irish",
    "Singapore", "Singaporean", "Indonesia", "Indonesian", "Thailand", "Thai",
    "Philippines", "Filipino", "Filipinos", "Vietnam", "Vietnamese", "Cambodia",
    "Cambodian", "Laos", "Laotian", "Myanmar", "Burmese", "Brunei", "Timor-Leste",
    "China", "Chinese government", "Chinese court", "Beijing", "Hong Kong", "Taiwan",
    "Taiwanese", "Japan", "Japanese", "South Korea", "North Korea", "Korean",
    "India", "Indian government", "Indian court", "Pakistan", "Pakistani",
    "Bangladesh", "Bangladeshi", "Nepal", "Nepalese", "Sri Lanka", "Sri Lankan",
    "Afghanistan", "Afghan", "Maldives", "Bhutan", "Australia", "Australian",
    "New Zealand", "Canada", "Canadian", "Mexico", "Mexican", "Brazil", "Brazilian",
    "Argentina", "Argentine", "Chile", "Colombia", "Peru", "Venezuela", "Ecuador",
    "Cuba", "Haiti", "Jamaica", "France", "French", "Germany", "German", "Italy",
    "Italian", "Spain", "Spanish", "Portugal", "Portuguese", "Netherlands", "Dutch",
    "Belgium", "Belgian", "Switzerland", "Swiss", "Austria", "Sweden", "Swedish",
    "Norway", "Norwegian", "Denmark", "Danish", "Finland", "Finnish", "Iceland",
    "Poland", "Polish", "Czech", "Slovakia", "Hungary", "Romania", "Bulgaria",
    "Greece", "Greek", "Serbia", "Croatia", "Russia", "Russian", "Ukraine",
    "Ukrainian", "Belarus", "Georgia", "Turkey", "Turkiye", "Turkish", "Israel",
    "Israeli", "Palestine", "Palestinian", "Gaza", "West Bank", "Iran", "Iranian",
    "Iraq", "Iraqi", "Syria", "Syrian", "Lebanon", "Lebanese", "Jordan", "Saudi",
    "Saudi Arabia", "Yemen", "Yemeni", "Qatar", "Qatari", "Kuwait", "Bahrain",
    "Oman", "United Arab Emirates", "Egypt", "Egyptian", "Libya", "Libyan",
    "Tunisia", "Algeria", "Morocco", "Sudan", "South Sudan", "Ethiopia", "Kenya",
    "Uganda", "Tanzania", "Somalia", "Nigeria", "Nigerian", "Ghana", "South Africa",
    "Zimbabwe", "Zambia", "Mozambique", "Congo", "DR Congo", "Rwanda", "Mali",
    "Jakarta", "Bangkok", "London", "Washington", "Tokyo", "Moscow", "Kyiv", "Kiev",
    "Dhaka", "Kathmandu", "Manila", "Islamabad", "Karachi", "New Delhi", "Mumbai",
    "Chennai", "Seoul", "Paris", "Berlin", "Rome", "Madrid", "Brussels", "Geneva",
    "Stockholm", "Copenhagen", "Oslo", "Canberra", "Sydney", "Melbourne", "Ottawa",
    "Toronto", "Los Angeles", "New York", "San Francisco", "Riyadh", "Doha",
    "Abu Dhabi", "Dubai", "Tel Aviv", "Tehran", "Kabul", "Hanoi", "Phnom Penh",
    "Vientiane", "Naypyidaw", "Yangon", "Wellington", "Dublin", "Edinburgh",
    "Taipei", "Pyongyang", "Jerusalem", "Ramallah", "White House", "Downing Street",
    "Kremlin", "European Parliament", "European Union", "United Nations",
    "UN Security Council", "International Criminal Court", "International Court of Justice",
    "NATO", "World Health Organization", "Donald Trump", "Joe Biden", "Keir Starmer",
    "Vladimir Putin", "Volodymyr Zelensky", "Xi Jinping", "Narendra Modi",
    "Prabowo Subianto", "Benjamin Netanyahu", "Emmanuel Macron",
    "Trump", "Biden", "Vance", "Starmer", "Putin", "Zelensky", "Zelenskiy",
    "Netanyahu", "Macron", "Le Pen", "King Charles", "S'pore", "S’pore",
    "S'porean", "S’porean", "S'poreans", "S’poreans", "America", "Korea",
    "S.Korea", "N.Korea", "Supreme Court", "Justice Department", "District Attorney",
    "Pentagon", "Wall Street", "Obamacare", "sheriff", "Nobel",
    "Azerbaijan", "Azerbaijani", "Armenia", "Armenian", "Kazakhstan", "Kazakh",
    "Uzbekistan", "Kyrgyzstan", "Tajikistan", "Mongolia", "Mongolian", "Kenyan",
    "Panama", "Costa Rica", "Guatemala", "Honduras", "El Salvador", "Nicaragua",
    "Bolivia", "Paraguay", "Uruguay", "Estonia", "Latvia", "Lithuania", "Slovenia",
    "Albania", "Bosnia", "Kosovo", "Moldova", "Cyprus", "Malta", "Luxembourg",
    "Senegal", "Cameroon", "Ivory Coast", "Angola", "Namibia", "Botswana", "Malawi",
    "Burkina Faso", "Papua New Guinea", "Fiji", "Hungarian", "Romanian", "Serbian",
    "Georgian", "Austrian", "Colombian", "Venezuelan", "Cuban", "Sudanese",
    "Ethiopian", "Ghanaian", "Zimbabwean", "Congolese", "Emirati", "Jordanian",
    "Houthi", "Hamas", "Hezbollah", "Taliban",
    "Philippine", "Duterte", "Marcos", "Aussie", "Bondi", "Pattaya", "Phuket", "Bali",
    "Batam", "Bethlehem", "Anutin", "Thaksin", "Abby Choi",
    "Alabama", "Alaska", "Arizona", "Arkansas", "California", "Colorado",
    "Connecticut", "Delaware", "Florida", "Hawaii", "Idaho", "Illinois", "Indiana",
    "Iowa", "Kansas", "Kentucky", "Louisiana", "Maryland", "Massachusetts",
    "Michigan", "Minnesota", "Mississippi", "Missouri", "Montana", "Nebraska",
    "Nevada", "New Hampshire", "New Jersey", "New Mexico", "North Carolina",
    "Ohio", "Oklahoma", "Oregon", "Pennsylvania", "South Carolina", "Tennessee",
    "Texas", "Utah", "Vermont", "Virginia", "Wisconsin", "Wyoming", "Chicago",
    "Boston", "Houston", "Seattle", "Miami", "Atlanta", "Detroit", "Philadelphia",
))
_FOREIGN_ABBREVIATIONS = re.compile(
    r"(?<!\w)(?:US|USA|U\.S\.|U\.S\.A\.|UK|U\.K\.|UAE|EU|UN|DOJ|ICC|ICJ|FBI|CIA|NY|NYC|NYPD|HK|RNC|DNC|ICE)(?!\w)")


def _geography_signals(text):
    text = _PUBLISHER_WORDS.sub(" ", _DOMAIN_TEXT.sub(" ", _without_publisher(text)))
    if any(pattern.search(text) for pattern in (
            _MALAYSIAN_PLACES, _MALAYSIAN_INSTITUTIONS, _MALAYSIAN_PEOPLE,
            _MALAYSIAN_ACRONYMS, _MALAYSIAN_MARKS)):
        return "local"
    if _MALAYSIAN_CHAMBERS.search(text) and not _INDONESIAN.search(text):
        return "local"
    if _FOREIGN.search(text) or _FOREIGN_ABBREVIATIONS.search(text):
        return "international"
    if _MALAYSIAN_HINTS.search(text):
        return "local"
    return None


def _malaysian_subject_in_summary(summary):
    """Find concrete Malaysian involvement, not a publisher or newsroom dateline."""
    text = _PUBLISHER_WORDS.sub(" ", _DOMAIN_TEXT.sub(" ", _without_publisher(summary)))
    if _MALAYSIAN_INSTITUTIONS.search(text) or _MALAYSIAN_PEOPLE.search(text):
        return True
    if re.search(r"\b(?:Malaysian(?:\s+|[-])(?:citizens?|nationals?|students?|tourists?|workers?|victims?|suspects?|companies|firms?|government|authorities|residents?)|warga\s+Malaysia|rakyat\s+Malaysia)\b", text, re.I):
        return True
    if re.search(r"\bMalaysia\s+(?:said|says|urges?|called|condemns?|announced|warns?|requested|seeks?|signed)\b", text, re.I):
        return True
    # A place introduced as the scene of events is stronger than a generic
    # nationality in the headline; a leading "KUALA LUMPUR:" dateline is not.
    return any(re.search(r"\b(?:in|at|near|outside|across|di)\s+$", text[max(0, match.start() - 15):match.start()], re.I)
               for match in _MALAYSIAN_PLACES.finditer(text))


def classify_geography(title, summary="", link=""):
    """Classify the subject, prioritizing the title and failing closed when unclear.

    A Malaysian subject with foreign connections is local. A foreign headline
    stays international despite an incidental Malaysian mention in its summary,
    but concrete Malaysian involvement (citizens or a local event) is local.
    URL section labels, then a Malaysian outlet's name, are only consulted when
    both texts are unclear.
    """
    malaysian_outlet = bool(_MALAYSIAN_OUTLET_SUFFIX.search(_plain(title).strip()))
    if malaysian_outlet:
        title, summary = (_INHERITED_LAW.sub(" ", _plain(text)) for text in (title, summary))
    title_result = _geography_signals(title)
    if title_result == "international" and _malaysian_subject_in_summary(summary):
        return "local"
    for text in (title, summary):
        result = _geography_signals(text)
        if result:
            return result
    try:
        path = urlsplit(str(link or "")).path.casefold()
    except ValueError:
        path = ""
    if re.search(r"/(?:world|international|global|dunia|luar-negara)(?:/|$)", path):
        return "international"
    if re.search(r"/(?:malaysia|malaysian-news|nasional|berita-tempatan)(?:/|$)", path):
        return "local"
    # Malaysian outlets name the country when a story is foreign.
    return "local" if malaysian_outlet else None


_TRACKING_KEYS = frozenset((
    "fbclid", "gclid", "dclid", "msclkid", "mc_cid", "mc_eid", "igshid", "yclid",
    "_hsenc", "_hsmi", "vero_id", "mkt_tok", "spm", "cmpid", "ocid",
))
_UNRESERVED = frozenset("ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789-._~")


def canonical_url(url):
    """Normalize a public article URL without dropping article IDs or search parameters."""
    value = html.unescape(str(url or "")).strip()
    try:
        parts = urlsplit(value)
        if parts.scheme.casefold() not in ("http", "https") or not parts.hostname or parts.username or parts.password:
            return ""
        host = parts.hostname.casefold()
        if any(c.isspace() for c in host):
            return ""
        if host.startswith("www."):
            host = host[4:]
        port = parts.port
        if ":" in host:
            host = f"[{host}]"
        if port is not None and not ((parts.scheme.casefold() == "https" and port == 443) or (parts.scheme.casefold() == "http" and port == 80)):
            host += f":{port}"
        path = re.sub(r"%[0-9a-fA-F]{2}", lambda m: chr(int(m[0][1:], 16)) if chr(int(m[0][1:], 16)) in _UNRESERVED else m[0].upper(), parts.path)
        path = path.rstrip("/") or "/"
        query = sorted((key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
                       if not key.casefold().startswith("utm_") and key.casefold() not in _TRACKING_KEYS)
        return urlunsplit(("https", host, path, urlencode(query), ""))
    except (TypeError, ValueError):
        return ""


_NUMBER_WORDS = {
    "zero": "0", "one": "1", "two": "2", "three": "3", "four": "4", "five": "5",
    "six": "6", "seven": "7", "eight": "8", "nine": "9", "ten": "10",
    "eleven": "11", "twelve": "12", "thirteen": "13", "fourteen": "14",
    "fifteen": "15", "sixteen": "16", "seventeen": "17", "eighteen": "18",
    "nineteen": "19", "twenty": "20", "satu": "1", "dua": "2", "tiga": "3",
    "empat": "4", "lima": "5", "enam": "6", "tujuh": "7", "lapan": "8",
    "sembilan": "9", "sepuluh": "10", "hundred": "hundred", "thousand": "thousand",
    "million": "million", "billion": "billion", "juta": "million", "bilion": "billion",
    "ribu": "thousand", "ratus": "hundred",
}
_FILLER = frozenset("a an the and of to in on at for from by with as is are was were be been says said say".split())
_ALIASES = {"govt": "government", "cops": "police"}


def _number_details(title):
    text = _without_publisher(title).casefold()
    numbers = [n.replace(",", "") for n in re.findall(r"\d+(?:[,.]\d+)*", text)]
    numbers.extend(_NUMBER_WORDS[word] for word in re.findall(r"[^\W_]+", text) if word in _NUMBER_WORDS)
    return Counter(numbers)


def _content_words(headline):
    return Counter(_ALIASES.get(word, word) for word in headline.split() if word not in _FILLER)


def is_duplicate(title, link, records):
    """Match URLs/headlines and only very conservative wording variants.

    Fuzzy matches must retain every meaningful word and all numeric details. This
    deliberately favors an occasional repeat over suppressing a distinct case or
    a changed charge, verdict, location, victim count, date, or amount.
    """
    url = canonical_url(link)
    headline = normalize_headline(title)
    numbers = _number_details(title)
    words = _content_words(headline)
    for record in records or ():
        if not isinstance(record, dict):
            continue
        if url and url == canonical_url(record.get("link", "")):
            return True
        other_title = record.get("title", "")
        other = normalize_headline(other_title)
        if not headline or not other:
            continue
        if headline == other:
            return True
        if len(headline.split()) < 7 or len(other.split()) < 7 or sum(words.values()) < 5:
            continue
        if numbers != _number_details(other_title) or words != _content_words(other):
            continue
        if SequenceMatcher(None, headline, other, autojunk=False).ratio() >= 0.9:
            return True
    return False


STORY_LIMIT = 1                      # posts about the same event
STORY_WINDOW = timedelta(hours=36)   # how long after a post the event counts as covered

# Words that say nothing about WHICH story it is. Honorifics, two-word place names
# and "Anwar Ibrahim" are here because each would otherwise count as two matches.
_COMMON_STORY_WORDS = frozenset("""
the and for from with that this these those have has had was were are been will would could should may
might must can not but into over under after before amid about against between during since until than
then them they their his her its our your you who what which when where why how all any some more most
other such only also just new say said tell told want call urge ask seek set get see mull make take give
back out off down via per today yesterday tomorrow year month week day one two three four five six seven
eight nine ten first second third next last watch video live update explainer focus breaking
monday tuesday wednesday thursday friday saturday sunday january february april june july august
september october november december

dan atau yang untuk dengan oleh akan telah sudah belum tidak bukan ini itu mereka dia kita kami ada
adalah dalam selepas sebelum kerana jika bagi serta antara lain tahun bulan hari minggu

police polis cop court mahkamah high supreme federal appeal judge justice case kes man men woman boy
girl teen suspect suspek accused victim mangsa charge charged guilty plead pleaded claim trial sentence
sentenced jail jailed prison fine fined arrest arrested held detained remand bail murder murdered
killing killed kill dead death die died shot stabbed rape abuse probe investigate investigation
siasatan report action minister ministry government govt kerajaan parliament parlimen dewan rakyat
negara bill law act pass passed table tabled public national state country lawsuit ruling ruled rule
order ordered ban banned officer official lawyer attorney general chief prime royal assent social media
human right home million billion mil mln bln amend amended amendment reading sitting session wrap mps

malaysia malaysian kuala lumpur selangor johor bahru penang pulau pinang perak sabah sarawak kedah
kelantan melaka pahang terengganu perlis negeri sembilan putrajaya labuan petaling jaya shah alam kota
bharu kinabalu alor setar sungai petani port dickson bukit datuk dato datin seri tan sri tun anwar
ibrahim pakatan harapan barisan nasional perikatan

united states american british china chinese india indian thai thailand singapore singaporean indonesia
indonesian hong kong york south north korea saudi arabia european union white house sri lanka los angeles
san francisco nation kingdom west bank trump administration
""".split())


_STORY_ALIASES = {"perkeso": "socso", "kwsp": "epf"}   # one body, two names
_OUTLET_TAIL = re.compile(r"\s+[-|–—]\s+([^-|–—]{2,40})$")
_SHORT_HYPHENATED = re.compile(r"\b[^\W\d_]{1,3}(?:-[^\W\d_]{1,3})+\b")   # AG-PP and A-G-PP are one word


def _stem(word):
    """Crude on purpose: escape/escaped/escaping and bill/bills must meet."""
    if word.endswith("sses"):
        word = word[:-2]
    else:
        for ending in ("ing", "ed", "es", "s"):
            if word.endswith(ending) and not word.endswith("ss") and len(word) - len(ending) >= 3:
                word = word[:-len(ending)]
                break
    return word[:-1] if len(word) > 4 and word.endswith("e") else word


_COMMON_STORY_STEMS = frozenset(_stem(word) for word in _COMMON_STORY_WORDS)


def _without_outlet(title):
    """Drop a trailing " - Outlet" whichever outlet it is, so one wire story under two mastheads matches."""
    text = _without_publisher(title)
    tail = _OUTLET_TAIL.search(text)
    if tail and len(tail.group(1).split()) <= 4 and not tail.group(1)[0].islower():
        text = text[:tail.start()]
    return _SHORT_HYPHENATED.sub(lambda hyphenated: hyphenated.group().replace("-", ""), text)


@functools.lru_cache(maxsize=4096)
def _story_key(title):
    """(the headline as plain words, its distinctive words) for one headline."""
    key = normalize_headline(_without_outlet(title))
    words = set()
    for word in key.split():
        word = _STORY_ALIASES.get(word, word)
        stem = _stem(word)
        if (len(stem) > 2 and not stem.isdigit()
                and word not in _COMMON_STORY_WORDS and stem not in _COMMON_STORY_STEMS):
            words.add(stem)
    return key, frozenset(words)


def _same_story(title, other):
    key, words = _story_key(title)
    other_key, other_words = _story_key(other)
    if key == other_key and len(key.split()) >= 4:
        return True   # the same headline under another outlet's name
    shared = len(words & other_words)
    union = len(words | other_words)
    return (shared >= 2 and 10 * shared >= 3 * union) or (shared >= 3 and 4 * shared >= union)


def story_is_full(title, records, now):
    """True once STORY_LIMIT posts from the last STORY_WINDOW cover the same event as `title`.

    Two headlines are the same story when they differ only by outlet, or when their
    distinctive words (names, places, the thing that happened) overlap: two shared words
    making up 30% of all the distinctive words in both headlines, or three making up 25%.
    Sharing a name alone is not enough, and a follow-up that adds its own new facts has
    words the first one lacks. A record without a timestamp was posted during this run.
    """
    since = now - STORY_WINDOW
    links = {record.get("link") for record in records or ()
             if (not record.get("created") or datetime.fromisoformat(record["created"]) >= since)
             and _same_story(title, record.get("title", ""))}
    return len(links) >= STORY_LIMIT
