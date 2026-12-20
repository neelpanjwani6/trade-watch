"""
Trade watcher: collects disclosed stock trades for the website.

Plain-English version of what it does, every run:
1. Asks three official sources for filings it hasn't seen yet:
   - House of Representatives (house.py): trade reports as PDFs
   - Senate (senate.py): trade reports as web pages
   - Billionaires (billionaires.py): SEC Form 4 insider filings
   Plus Trump's Truth Social posts that mention companies (posts.py).
2. Reads every trade out of each new filing: who, ticker, buy/sell, amount,
   date traded, date reported, and the gap between the two.
3. Labels members of Congress with their party (parties.py).
4. Saves everything to site/trades.json and site/posts.json, which the website reads,
   and alerts you about anyone on your watchlist.

Run once and exit (what GitHub Actions does):   python scripts/trade_watcher.py --once
Run forever on your own computer:               python scripts/trade_watcher.py
"""

import datetime
import json
import os
import sys
import time

import requests

import billionaires
import house
import posts
from parties import Parties
from senate import Senate

# ---- Settings you can change -------------------------------------------------

# Names to alert on (any part of the name, lowercase). Empty set = everyone.
WATCHLIST = {"pelosi", "jeffries", "johnson", "mccaul", "khanna", "cisneros",
             "mcclain", "gottheimer", "tuberville", "musk", "bezos", "thiel"}

# Set as a secret in GitHub (Settings > Secrets > Actions); never paste it here.
DISCORD_WEBHOOK = os.environ.get("DISCORD_WEBHOOK", "")

CHECK_EVERY_HOURS = 3   # only used when running forever
OCR_PER_RUN = 3         # scanned paper filings are slow (minutes each); the rest wait for the next run
TIME_BUDGET_MINUTES = 30   # stop reading new filings after this, so every run gets to save its data
HISTORY_DAYS = 365      # first run loads a year; older trades are dropped

TRADES_FILE = "site/trades.json"   # Netlify serves this to the website
SEEN_FILE = "data/seen.json"       # remembers which filings were already read


def load_json(path, default):
    if os.path.exists(path):
        with open(path) as f:
            return json.load(f)
    return default


def save_json(path, data, pretty=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=1 if pretty else None, separators=None if pretty else (",", ":"))


def is_paper(filing):
    """House paper filings have 7-digit ids starting with 8 or 9 (electronic ones start with 2)."""
    number = filing["id"].split("-", 1)[1]
    return filing["id"].startswith("house-") and len(number) == 7 and number[0] in "89"


def alert(trade):
    message = (f"{trade['name']} {trade['type']} {trade['ticker']} ({trade['amount']}) - "
               f"traded {trade['traded']}, reported {trade['reported']} "
               f"({trade['lag_days']} days later)\n{trade['source']}")
    print(message)
    if DISCORD_WEBHOOK:
        requests.post(DISCORD_WEBHOOK, json={"content": message}, timeout=30)


def check_once():
    seen = load_json(SEEN_FILE, {})
    if isinstance(seen, list):   # older versions saved a plain list of House ids
        seen = {}
    seen_ids = set(seen.get("ids", []))
    stored = load_json(TRADES_FILE, {})
    trades = stored.get("trades", []) if isinstance(stored, dict) else []
    trades = [t for t in trades if "group" in t]   # drop rows from older versions
    first_run = not seen_ids
    started = time.time()

    today = datetime.date.today()
    since = (today - datetime.timedelta(days=HISTORY_DAYS)).isoformat()
    parties = Parties()

    # Each source: label, a function that lists filings, a function that reads one.
    # If a whole source is down, the others still run and it's tried again next time.
    def senate_source():
        senate = Senate()
        return senate.list_filings(since), senate.read_filing

    sources = [
        ("House", lambda: ([f for y in range(int(since[:4]), today.year + 1)
                            for f in house.list_filings(y)], house.read_filing)),
        ("Senate", senate_source),
        ("Billionaires", lambda: (billionaires.list_filings(since), billionaires.read_filing)),
    ]

    for label, start in sources:
        try:
            filings, read = start()
        except Exception as error:
            print(f"{label}: skipped this run ({error})")
            continue
        new = [f for f in filings if f["id"] not in seen_ids and f["reported"] >= since]
        found, scanned = 0, 0
        for filing in new:
            if time.time() - started > TIME_BUDGET_MINUTES * 60:
                print(f"{label}: out of time this run; the rest are read next time")
                break
            if is_paper(filing):
                if scanned >= OCR_PER_RUN:
                    continue   # not marked as seen: read on a later run
                scanned += 1
            if is_paper(filing):
                print(f"OCR: reading {filing.get('pdf')}")
            try:
                rows = read(filing, parties)
            except Exception as error:
                print(f"Could not read {filing.get('pdf') or filing.get('url')}: {error}")
                continue   # not marked as seen, so it's retried next run
            seen_ids.add(filing["id"])
            for t in rows:
                trades.append(t)
                found += 1
                watched = not WATCHLIST or any(w in t["name"].lower() for w in WATCHLIST)
                if watched and not first_run:
                    alert(t)
        print(f"{label}: {len(new)} new filings, {found} trades")

    # Keep a year, newest first. (Each filing is read only once, so no duplicates;
    # two identical rows in one filing are two real trades.)
    trades = sorted((t for t in trades if t["reported"] >= since),
                    key=lambda t: (t["reported"], t["traded"]), reverse=True)
    now = datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="minutes")
    save_json(TRADES_FILE, {"updated": now, "trades": trades})
    save_json(SEEN_FILE, {"ids": sorted(seen_ids)}, pretty=True)
    print(f"Saved {len(trades)} trades at {now}.")

    # Trump's Truth Social posts that mention companies or the market.
    try:
        posts.update(since)
    except Exception as error:
        print(f"Posts: skipped this run ({error})")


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
