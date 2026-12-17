"""Billionaires: insider trades (SEC Form 4) from EDGAR.

Company insiders, such as founders, CEOs and big owners, must report trades in
their own company's stock within two business days. EDGAR lists each person's
filings as JSON, and each Form 4 is a small XML file with exact share counts
and prices. Only open-market buys (code P) and sales (code S) are kept; grants,
option exercises, tax withholding and gifts are left out.
"""
import time
import xml.etree.ElementTree as ET

from common import days_between, get

# name, SEC filer id (CIK)
PEOPLE = [
    ("Elon Musk", 1494730),
    ("Jeff Bezos", 1043298),
    ("Mark Zuckerberg", 1548760),
    ("Jensen Huang", 1197649),
    ("Larry Ellison", 901999),
    ("Michael Dell", 908724),
    ("Warren Buffett", 315090),
    ("Larry Page", 1279863),
    ("Marc Benioff", 1294693),
    ("Jamie Dimon", 1195345),
    ("Peter Thiel", 1211060),
    ("Alex Karp", 1823951),
    ("Bill Ackman", 1056513),
]
TYPES = {"P": "buy", "S": "sell"}


def list_filings(since_iso):
    filings = []
    for name, cik in PEOPLE:
        time.sleep(0.2)   # the SEC allows 10 requests a second; stay well under
        recent = get(f"https://data.sec.gov/submissions/CIK{cik:010d}.json").json()["filings"]["recent"]
        for form, acc, filed, doc in zip(recent["form"], recent["accessionNumber"],
                                         recent["filingDate"], recent["primaryDocument"]):
            if form == "4" and filed >= since_iso:
                folder = f"https://www.sec.gov/Archives/edgar/data/{cik}/{acc.replace('-', '')}/"
                filings.append({"id": "sec-" + acc, "name": name, "reported": filed,
                                "xml": folder + doc.split("/")[-1], "url": folder + doc})
    return sorted(filings, key=lambda f: f["reported"], reverse=True)


def value(node, path):
    found = node.find(path)
    return (found.text or "").strip() if found is not None else ""


def read_filing(filing, parties=None):
    time.sleep(0.2)
    root = ET.fromstring(get(filing["xml"]).content)
    ticker = value(root, "issuer/issuerTradingSymbol").upper()
    company = value(root, "issuer/issuerName")
    # One filing can hold dozens of small sales on the same day; add them up.
    days = {}
    for t in root.iter("nonDerivativeTransaction"):
        code = value(t, "transactionCoding/transactionCode")
        if code not in TYPES or ticker in ("", "N/A", "NONE"):
            continue
        date = value(t, "transactionDate/value")[:10]
        shares = float(value(t, "transactionAmounts/transactionShares/value") or 0)
        price = float(value(t, "transactionAmounts/transactionPricePerShare/value") or 0)
        day = days.setdefault((date, code), {"shares": 0.0, "dollars": 0.0})
        day["shares"] += shares
        day["dollars"] += shares * price
    trades = []
    for (date, code), d in days.items():
        if not d["shares"]:
            continue
        avg = d["dollars"] / d["shares"] if d["shares"] else 0
        trades.append({
            "name": filing["name"],
            "party": "",
            "state": "",
            "group": "Billionaire",
            "ticker": ticker,
            "company": company,
            "type": TYPES[code],
            "owner": "",
            "amount": f"${d['dollars']:,.0f} ({d['shares']:,.0f} shares at about ${avg:,.2f})",
            "traded": date,
            "reported": filing["reported"],
            "lag_days": days_between(date, filing["reported"]),
            "source": filing["url"],
        })
    return trades
