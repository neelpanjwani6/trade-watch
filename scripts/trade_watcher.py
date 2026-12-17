"""
House stock-trade watcher, v3: built to run on a schedule (GitHub Actions).

Plain-English version of what it does:
1. Downloads the House Clerk's index of disclosure filings.
2. Picks out the trade reports (Periodic Transaction Reports, "PTRs").
3. For each NEW report, downloads the PDF and pulls out every trade:
   ticker, company, buy/sell, amount range, date traded.
4. Works out the reporting lag: date reported minus date traded.
5. Saves everything to site/trades.json (the website reads this file)
   and alerts you about anyone on your watchlist.

Run once and exit (what GitHub Actions does):   python scripts/trade_watcher.py --once
Run forever on your own computer:               python scripts/trade_watcher.py

Install:  pip install -r requirements.txt
Note: a few filings are scanned paper forms with no text in them.
Those are skipped and printed as "unreadable" so you can check by hand.
"""

import datetime
import io
import json
import os
import re
import sys
import time
import xml.etree.ElementTree as ET
import zipfile

import pdfplumber
import requests

# ---- Settings you can change -------------------------------------------------

# Last names to alert on (lowercase). Empty set = alert on everyone.
WATCHLIST = {"jeffries", "johnson", "pelosi", "mccaul", "khanna",
             "cisneros", "mcclain", "gottheimer", "shreve", "sessions"}

# Set as a secret in GitHub (Settings > Secrets > Actions) - never paste it here.
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "")

CHECK_EVERY_HOURS = 3         # only used when running forever
BACKFILL_DAYS = 60            # first run: load filings from the last 60 days
KEEP_LATEST = 5000            # how many trades to keep in trades.json

# Paths are relative to the repo root.
TRADES_FILE = "site/trades.json"   # Netlify serves this to the website
SEEN_FILE = "data/seen.json"       # remembers which filings were processed

# ---- The official House Clerk sources ----------------------------------------

ZIP_URL = "https://disclosures-clerk.house.gov/public_disc/financial-pdfs/{year}FD.zip"
PDF_URL = "https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/{year}/{doc_id}.pdf"
HEADERS = {"User-Agent": "trade-watch (personal project)"}

# One trade in the PDF's text looks like this (after joining lines):
#   SP Astrana Health Inc. - Common Stock (ASTH) [ST] P 08/19/2025 08/19/2025 $100,001 - $250,000
TRADE = re.compile(
    r"\((?P<ticker>[A-Z][A-Z0-9.\-]{0,9})\)\s*\[(?P<kind>[A-Z]{2})\]\s*"
    r"(?P<tx>S \(partial\)|P|S|E)\s+"
    r"(?P<traded>\d{2}/\d{2}/\d{4})\s+(?P<notified>\d{2}/\d{2}/\d{4})\s+"
    r"(?P<amount>\$[\d,]+\s*-\s*\$[\d,]+|Over \$[\d,]+)"
)
OWNERS = {"SP": "Spouse", "JT": "Joint", "DC": "Child"}
TX_NAMES = {"P": "buy", "S": "sell", "S (partial)": "sell", "E": "exchange"}


def to_iso(us_date):
    """'08/19/2025' -> '2025-08-19'"""
    return datetime.datetime.strptime(us_date, "%m/%d/%Y").date().isoformat()


def load_json(path, default):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return default


def save_json(path, data):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=1)


def fetch_filings(year):
    """Return every trade report (PTR) listed in one year's index."""
    response = requests.get(ZIP_URL.format(year=year), headers=HEADERS, timeout=60)
    if response.status_code == 404:   # early January: new year's file may not exist yet
        return []
    response.raise_for_status()
    with zipfile.ZipFile(io.BytesIO(response.content)) as z:
        xml_name = next(n for n in z.namelist() if n.endswith(".xml"))
        root = ET.fromstring(z.read(xml_name))

    filings = []
    for m in root.findall("Member"):
        if m.findtext("FilingType") != "P":   # "P" = trade report
            continue
        doc_id = m.findtext("DocID")
        district = m.findtext("StateDst") or ""
        filings.append({
            "doc_id": doc_id,
            "name": f"{m.findtext('First')} {m.findtext('Last')}",
            "last": (m.findtext("Last") or "").lower(),
            "state": district[:2],
            "reported": to_iso(m.findtext("FilingDate")),
            "pdf": PDF_URL.format(year=year, doc_id=doc_id),
        })
    return filings


def read_trades(filing):
    """Download one PTR PDF and turn it into a list of trades."""
    response = requests.get(filing["pdf"], headers=HEADERS, timeout=60)
    response.raise_for_status()
    with pdfplumber.open(io.BytesIO(response.content)) as pdf:
        text = " ".join((page.extract_text() or "") for page in pdf.pages)
    text = re.sub(r"\s+", " ", text)   # rows are split over lines; join them

    trades, last_end = [], 0
    for match in TRADE.finditer(text):
        # The company name is the text just before "(TICKER)".
        before = text[last_end:match.start()]
        before = re.sub(r".*(?:F S: \w+|D: [^.]*\.|\$200\?)", "", before)
        owner = "Self"
        parts = re.split(r"\b(SP|JT|DC)\s", before)
        if len(parts) > 1:
            owner = OWNERS[parts[-2]]
            before = parts[-1]
        traded = to_iso(match["traded"])
        lag = (datetime.date.fromisoformat(filing["reported"])
               - datetime.date.fromisoformat(traded)).days
        trades.append({
            "name": filing["name"],
            "chamber": "House",
            "state": filing["state"],
            "ticker": match["ticker"],
            "company": before.strip(" -"),
            "type": TX_NAMES[match["tx"]],
            "owner": owner,
            "amount": re.sub(r"\s+", " ", match["amount"]),
            "traded": traded,
            "reported": filing["reported"],
            "lag_days": lag,
            "source": filing["pdf"],
        })
        last_end = match.end()
    return trades


def alert(trade):
    message = (f"{trade['name']} {trade['type']} {trade['ticker']} "
               f"({trade['amount']}) - traded {trade['traded']}, "
               f"reported {trade['reported']} ({trade['lag_days']} days later)\n"
               f"{trade['source']}")
    print(message)
    if DISCORD_WEBHOOK:
        requests.post(DISCORD_WEBHOOK, json={"content": message}, timeout=30)


def check_once():
    seen = load_json(SEEN_FILE, [])
    stored = load_json(TRADES_FILE, {})
    all_trades = stored.get("trades", []) if isinstance(stored, dict) else stored
    first_run = not seen

    today = datetime.date.today()
    years = [today.year - 1, today.year] if today.month == 1 else [today.year]
    cutoff = (today - datetime.timedelta(days=BACKFILL_DAYS)).isoformat()

    new_count = 0
    for year in years:
        for filing in fetch_filings(year):
            if filing["doc_id"] in seen:
                continue
            seen.append(filing["doc_id"])
            # First run: only load recent filings, and don't alert on them.
            if first_run and filing["reported"] < cutoff:
                continue
            try:
                trades = read_trades(filing)
            except Exception as error:
                print(f"Could not read {filing['pdf']}: {error}")
                continue
            if not trades:
                print(f"Unreadable (probably a scanned form): {filing['pdf']}")
            on_watchlist = not WATCHLIST or filing["last"] in WATCHLIST
            for trade in trades:
                all_trades.append(trade)
                new_count += 1
                if on_watchlist and not first_run:
                    alert(trade)

    all_trades.sort(key=lambda t: t["reported"], reverse=True)
    del all_trades[KEEP_LATEST:]
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="minutes")
    save_json(TRADES_FILE, {"updated": now, "trades": all_trades})
    save_json(SEEN_FILE, seen)
    print(f"Checked at {now}: {new_count} new trades, {len(all_trades)} stored.")


def main():
    if "--once" in sys.argv:
        check_once()
        return
    while True:
        try:
            check_once()
        except Exception as error:
            print(f"Check failed, will retry next round: {error}")
        time.sleep(CHECK_EVERY_HOURS * 3600)


if __name__ == "__main__":
    main()
