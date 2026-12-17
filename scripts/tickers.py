"""Turn a company name from a paper filing into its stock ticker.

Uses the SEC's official list of every listed company's name and ticker.
Matching is deliberately strict: names are cleaned up ("AMAZON COM INC CMN"
-> "AMAZON COM"), then they must match exactly or almost exactly. Funds,
bonds, private partnerships and anything unclear get no ticker and are skipped.
"""
import difflib
import re

from common import get

SEC_LIST = "https://www.sec.gov/files/company_tickers.json"
FILLER = {"INC", "INCORPORATED", "CORP", "CORPORATION", "CO", "COMPANY", "CMN", "CL", "CLASS",
          "LTD", "LIMITED", "PLC", "NV", "SA", "AG", "SE", "HLDGS", "HOLDINGS", "HOLDING", "GROUP",
          "THE", "SPON", "SPONSORED", "ADS", "ADR", "ORD", "SHS", "SHARES", "COMMON", "STOCK",
          "NEW", "DEL", "A", "B", "C", "LLC", "LP"}
NOT_STOCKS = re.compile(r"\b(LINKED|FUND|FD|NOTE|NOTES|BOND|BONDS|TRUST|CALL|PUT|EXP|MUN|REV|"
                        r"MTG|AGY|ETF|INDEX|PARTNERS|ALLOCATE|CAPITAL|DUE|SER|SERIES)\b")


def clean(name):
    words = re.sub(r"[^A-Z0-9 ]", " ", name.upper().replace("&", " AND ")).split()
    return " ".join(w for w in words if w not in FILLER)


class Tickers:
    def __init__(self):
        self.by_name = {}
        for row in get(SEC_LIST).json().values():   # listed roughly by size, biggest first
            self.by_name.setdefault(clean(row["title"]), (row["ticker"], row["title"]))
        self.names = list(self.by_name)

    def find(self, name):
        """Return (ticker, official company name), or None if not sure."""
        if NOT_STOCKS.search(name.upper()):
            return None
        key = clean(name)
        if key in self.by_name and len(key) >= 3:
            return self.by_name[key]   # exact match, e.g. "SAP ADR" -> SAP
        if len(key) < 6:
            return None                # too short to match loosely
        close = difflib.get_close_matches(key, self.names, n=1, cutoff=0.93)
        return self.by_name[close[0]] if close else None
