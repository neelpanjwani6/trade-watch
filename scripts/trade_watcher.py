"""
House stock-trade watcher, v4: reads PDFs by column, runs on a schedule.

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

# ---- Reading the PDFs ----------------------------------------------------------
# The PDF text comes out jumbled, so trades are read by column position instead:
# each row has its asset, type (P/S/E), dates and amount at fixed x positions.

DATE = re.compile(r"^\d{2}/\d{2}/\d{4}$")
TICKER = re.compile(r"\(([A-Z][A-Z0-9.\-]{0,9})\)")
KIND = re.compile(r"\[([A-Z]{2})\]")
OWNERS = {"SP": "Spouse", "JT": "Joint", "DC": "Child"}
TX_NAMES = {"P": "buy", "S": "sell", "E": "exchange"}


def clean(word):
    return {**word, "text": word["text"].replace("\x00", "").strip()}


def lines_of(words):
    """Group words into lines by their vertical position."""
    lines = []
    for w in sorted(words, key=lambda w: (round(w["top"]), w["x0"])):
        if lines and abs(lines[-1][0]["top"] - w["top"]) < 2.5:
            lines[-1].append(w)
        else:
            lines.append([w])
    return [sorted(line, key=lambda w: w["x0"]) for line in lines]


def is_detail_line(line):
    """The 'F S: New', 'S O: account' and 'D: comment' lines under each trade."""
    t = [w["text"] for w in line[:2]]
    return (t[:2] == ["F", "S:"] or t[:2] == ["S", "O:"]
            or (t and t[0] in ("D:", "C:", "L:")) or (t and t[0].startswith("*")))


def find_columns(words):
    """Read the x position of each column from the table header."""
    for anchor in (w for w in words if w["text"] == "Asset"):
        row = [w for w in words if abs(w["top"] - anchor["top"]) < 3]
        by = {w["text"]: w for w in row}
        if all(k in by for k in ("Transaction", "Notification", "Amount")):
            break
    else:
        return None
    return {
        "owner": by["Owner"]["x0"] if "Owner" in by else by["Asset"]["x0"] - 40,
        "asset": by["Asset"]["x0"],
        "tx": by["Transaction"]["x0"],
        "date": by["Notification"]["x0"] - (by["Notification"]["x0"] - by["Transaction"]["x0"]) / 2,
        "notif": by["Notification"]["x0"],
        "amount": by["Amount"]["x0"],
        "cap": by["Cap."]["x0"] if "Cap." in by else by["Amount"]["x0"] + 80,
        "header_top": by["Asset"]["top"],
    }


def col(w, cols, start, end):
    return cols[start] - 4 <= w["x0"] < cols[end] - 4


def parse_pdf(path_or_file):
    trades, cols = [], None
    with pdfplumber.open(path_or_file) as pdf:
        for page in pdf.pages:
            words = [clean(w) for w in page.extract_words()]
            words = [w for w in words if w["text"]]
            found = find_columns(words)
            if found:
                cols = found
            if not cols:
                continue
            top_limit = found["header_top"] + 25 if found else 0
            body = [w for w in words if w["top"] > top_limit]
            lines = lines_of(body)

            # A trade starts on a line with a type (P/S/E) and two dates.
            starts = []
            for i, line in enumerate(lines):
                tx = [w for w in line if col(w, cols, "tx", "date")]
                dates = [w for w in line if DATE.match(w["text"])]
                if tx and tx[0]["text"] in TX_NAMES and len(dates) >= 2:
                    starts.append(i)

            for n, i in enumerate(starts):
                end = starts[n + 1] if n + 1 < len(starts) else len(lines)
                block = []
                for line in lines[i:end]:
                    if line is not lines[i] and is_detail_line(line):
                        break
                    block.append(line)
                first = lines[i]
                tx_words = [w["text"] for w in first if col(w, cols, "tx", "date")]
                dates = [w["text"] for w in first if DATE.match(w["text"])]
                owner = next((w["text"] for w in first if col(w, cols, "owner", "asset")
                              and w["text"] in OWNERS), "")
                asset = " ".join(w["text"] for line in block for w in line
                                 if col(w, cols, "asset", "tx"))
                amount = " ".join(w["text"] for line in block for w in line
                                  if col(w, cols, "amount", "cap"))
                ticker = TICKER.search(asset)
                kind = KIND.search(asset)
                company = KIND.sub("", TICKER.sub("", asset)).strip(" -")
                trades.append({
                    "ticker": ticker.group(1) if ticker else "",
                    "kind": kind.group(1) if kind else "",
                    "company": re.sub(r"\s+", " ", company),
                    "type": TX_NAMES[tx_words[0]],
                    "partial": "(partial)" in tx_words,
                    "owner": OWNERS.get(owner, "Self"),
                    "traded": dates[0],
                    "notified": dates[1],
                    "amount": re.sub(r"\s*-\s*", " - ", amount).strip(),
                })
    return trades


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
    trades = []
    for row in parse_pdf(io.BytesIO(response.content)):
        traded = to_iso(row["traded"])
        lag = (datetime.date.fromisoformat(filing["reported"])
               - datetime.date.fromisoformat(traded)).days
        trades.append({
            "name": filing["name"],
            "chamber": "House",
            "state": filing["state"],
            "ticker": row["ticker"],          # empty for bonds and private funds
            "company": row["company"] + (" (option)" if row["kind"] == "OP" else ""),
            "type": row["type"],
            "owner": row["owner"],
            "amount": row["amount"],
            "traded": traded,
            "reported": filing["reported"],
            "lag_days": lag,
            "source": filing["pdf"],
        })
    return trades


def alert(trade):
    message = (f"{trade['name']} {trade['type']} {trade['ticker'] or trade['company']} "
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
