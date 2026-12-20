"""Trump's Truth Social posts that mention companies or the stock market.

Sources:
- CNN's public archive of every post (a big JSON file), used once to fill the history
- trumpstruth.org's live feed of the latest posts, checked every run

Each post is tagged with the tickers of companies it names ("Nvidia" -> NVDA,
cashtags like $TSLA) and with "market" if it talks about the stock market.
Only tagged posts are kept. Names are matched with capital letters and whole
words, so "apple pie" or "a big target" don't count; ambiguous names are left out.
"""
import html
import json
import os
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from common import get

CNN_ARCHIVE = "https://ix.cnn.io/data/truth-social/truth_archive.json"
LIVE_FEED = "https://www.trumpstruth.org/feed"
POSTS_FILE = "site/posts.json"

# Company names as Trump writes them -> ticker. Only names that rarely mean anything else.
COMPANIES = {
    "Apple": "AAPL", "Nvidia": "NVDA", "NVIDIA": "NVDA", "Intel": "INTC", "Tesla": "TSLA",
    "Amazon": "AMZN", "Boeing": "BA", "Microsoft": "MSFT", "Google": "GOOGL", "Alphabet": "GOOGL",
    "Facebook": "META", "Meta": "META", "Exxon": "XOM", "ExxonMobil": "XOM", "Chevron": "CVX",
    "Lockheed": "LMT", "Lockheed Martin": "LMT", "Raytheon": "RTX", "Northrop": "NOC",
    "Oracle": "ORCL", "Walmart": "WMT", "Ford Motor": "F", "General Motors": "GM", "GM": "GM",
    "Disney": "DIS", "Comcast": "CMCSA", "Netflix": "NFLX", "Harley-Davidson": "HOG",
    "Harley Davidson": "HOG", "Coca-Cola": "KO", "Coke": "KO", "Pfizer": "PFE", "Eli Lilly": "LLY",
    "Moderna": "MRNA", "Johnson & Johnson": "JNJ", "JPMorgan": "JPM", "JP Morgan": "JPM",
    "Bank of America": "BAC", "Goldman Sachs": "GS", "Wells Fargo": "WFC", "Citigroup": "C",
    "Palantir": "PLTR", "AMD": "AMD", "Micron": "MU", "Qualcomm": "QCOM", "Broadcom": "AVGO",
    "TSMC": "TSM", "Toyota": "TM", "Honda": "HMC", "Caterpillar": "CAT", "John Deere": "DE",
    "UnitedHealth": "UNH", "Mastercard": "MA", "Starbucks": "SBUX", "McDonald's": "MCD",
    "Nike": "NKE", "Home Depot": "HD", "Costco": "COST", "Bud Light": "BUD", "Anheuser-Busch": "BUD",
    "Mattel": "MAT", "Cleveland-Cliffs": "CLF", "Alcoa": "AA", "Coinbase": "COIN",
    "Trump Media": "DJT", "Warner Bros": "WBD", "Paramount": "PSKY", "Comcast/NBC": "CMCSA",
    "Merck": "MRK", "AbbVie": "ABBV", "Salesforce": "CRM", "IBM": "IBM", "Cisco": "CSCO",
    "Exxon Mobil": "XOM", "U.S. Steel": "X", "US Steel": "X", "United States Steel": "X",
}
NAMES = re.compile(r"(?<![\w$])(" + "|".join(sorted(map(re.escape, COMPANIES), key=len, reverse=True)) + r")(?!\w)")
CASHTAG = re.compile(r"\$([A-Z]{1,5})\b")
MARKET = re.compile(r"\b(stock market|stock markets|Dow|DOW|S&P|Nasdaq|NASDAQ|stocks? (?:are|is|went|hit|soared|surged|fell|dropped|up|down))\b")


def plain(content):
    """HTML post -> readable text."""
    text = re.sub(r"<br\s*/?>|</p>", "\n", content or "")
    text = html.unescape(re.sub(r"<[^>]+>", " ", text))
    return re.sub(r"[ \t]+", " ", re.sub(r"\n\s*\n+", "\n", text)).strip()


def tag(text):
    tickers = sorted({COMPANIES[m.group(1)] for m in NAMES.finditer(text)}
                     | {m.group(1) for m in CASHTAG.finditer(text)})
    return tickers, bool(MARKET.search(text))


def make(post_id, created, text, url):
    if not text or text.startswith("RT:") or len(text) < 15:
        return None   # reposts with no words of his own
    tickers, market = tag(text)
    if not tickers and not market:
        return None
    return {"id": str(post_id), "time": created[:16].replace("T", " "), "text": text[:700],
            "url": url, "tickers": tickers, "market": market,
            "author": "Donald Trump", "platform": "Truth Social"}


def from_archive():
    for p in get(CNN_ARCHIVE).json():
        post = make(p["id"], p["created_at"], plain(p["content"]), p.get("url") or
                    f"https://truthsocial.com/@realDonaldTrump/{p['id']}")
        if post:
            yield post


def from_feed():
    ns = {"truth": "https://truthsocial.com/ns"}
    root = ET.fromstring(get(LIVE_FEED).content)
    for item in root.iter("item"):
        original = item.findtext("truth:originalUrl", default="", namespaces=ns)
        post_id = original.rstrip("/").split("/")[-1] or item.findtext("guid", "")
        created = parsedate_to_datetime(item.findtext("pubDate")).astimezone().strftime("%Y-%m-%dT%H:%M")
        text = plain(item.findtext("description", ""))
        text = re.split(r"\n(View image|View video|Quoted )", text)[0].strip()
        post = make(post_id, created, text, original or item.findtext("link", ""))
        if post:
            yield post


def update(since_iso):
    """Add new tagged posts to site/posts.json; the first run also loads the archive."""
    stored = []
    if os.path.exists(POSTS_FILE):
        with open(POSTS_FILE) as f:
            stored = json.load(f).get("posts", [])
    posts = {p["id"]: p for p in stored}
    before = len(posts)
    sources = [from_feed] if stored else [from_archive, from_feed]
    for source in sources:
        try:
            for p in source():
                posts.setdefault(p["id"], p)
        except Exception as error:
            print(f"Posts: {source.__name__} skipped this run ({error})")
    kept = sorted((p for p in posts.values() if p["time"][:10] >= since_iso),
                  key=lambda p: p["time"], reverse=True)
    with open(POSTS_FILE, "w") as f:
        json.dump({"posts": kept}, f, separators=(",", ":"))
    print(f"Posts: {len(posts) - before} new, {len(kept)} kept")
