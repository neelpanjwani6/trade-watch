"""House of Representatives: trade reports (PTRs) from the House Clerk.

The House posts a ZIP index of filings; each trade report is a PDF.
The PDF text comes out jumbled, so trades are read by column position:
each row has its asset, type (P/S/E), dates and amount at fixed x positions.
"""
import io
import re
import xml.etree.ElementTree as ET
import zipfile

import pdfplumber

from common import days_between, get, us_to_iso

ZIP_URL = "https://disclosures-clerk.house.gov/public_disc/financial-pdfs/{year}FD.zip"
PDF_URL = "https://disclosures-clerk.house.gov/public_disc/ptr-pdfs/{year}/{doc_id}.pdf"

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



def list_filings(year):
    """Every trade report (PTR) in one year's index, newest first."""
    try:
        content = get(ZIP_URL.format(year=year)).content
    except Exception as error:
        if "404" in str(error):   # early January: next year's file may not exist yet
            return []
        raise
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        root = ET.fromstring(z.read(next(n for n in z.namelist() if n.endswith(".xml"))))
    filings = []
    for m in root.findall("Member"):
        if m.findtext("FilingType") != "P":   # "P" = trade report
            continue
        district = m.findtext("StateDst") or ""
        filings.append({
            "id": "house-" + m.findtext("DocID"),
            "first": m.findtext("First") or "",
            "last": m.findtext("Last") or "",
            "state": district[:2],
            "district": int(district[2:]) if district[2:].isdigit() else None,
            "reported": us_to_iso(m.findtext("FilingDate")),
            "pdf": PDF_URL.format(year=year, doc_id=m.findtext("DocID")),
        })
    return sorted(filings, key=lambda f: f["reported"], reverse=True)


_tickers = None


def read_scanned(pdf, filing, base):
    """Paper filings: read with OCR, then look up tickers from company names."""
    global _tickers
    import ocr
    from tickers import Tickers
    _tickers = _tickers or Tickers()
    trades = []
    for row in ocr.parse_scanned(pdf):
        match = _tickers.find(row["company"])
        lag = days_between(row["traded"], filing["reported"])
        if not match or not 0 <= lag <= 3 * 365:
            continue   # not a listed stock, or a date that can't be right
        trades.append({**base, "ticker": match[0], "company": match[1], "type": row["type"],
                       "owner": row["owner"], "amount": row["amount"], "traded": row["traded"],
                       "reported": filing["reported"], "lag_days": lag,
                       "source": filing["pdf"], "ocr": True})
    return trades


def read_filing(filing, parties):
    """Download one PTR PDF and return its trades."""
    person = parties.find("House", filing["last"], filing["first"], filing["state"], filing["district"])
    pdf = get(filing["pdf"]).content
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        has_text = sum(len(p.extract_text() or "") for p in doc.pages[:2]) > 50
    if not has_text:
        base = {"name": person.get("full") or f"{filing['first']} {filing['last']}",
                "party": person.get("party", ""), "state": filing["state"], "group": "House"}
        return read_scanned(pdf, filing, base)
    trades = []
    for row in parse_pdf(io.BytesIO(pdf)):
        if not row["ticker"]:
            continue   # bonds, private funds, property: no stock ticker
        traded = us_to_iso(row["traded"])
        trades.append({
            "name": person.get("full") or f"{filing['first']} {filing['last']}",
            "party": person.get("party", ""),
            "state": filing["state"],
            "group": "House",
            "ticker": row["ticker"],
            "company": row["company"] + (" (option)" if row["kind"] == "OP" else ""),
            "type": row["type"],
            "owner": row["owner"],
            "amount": row["amount"],
            "traded": traded,
            "reported": filing["reported"],
            "lag_days": days_between(traded, filing["reported"]),
            "source": filing["pdf"],
        })
    return trades
