"""Senate: trade reports (PTRs) from the Senate's eFD search site.

The site asks you to accept its terms once per session, then offers a search
that returns JSON. Each electronic report is a web page with a clean table.
Paper reports are scanned images and are skipped.
"""
import html
import re
import time

import requests

from common import HEADERS, days_between, us_to_iso

BASE = "https://efdsearch.senate.gov"
TYPES = {"Purchase": "buy", "Sale (Full)": "sell", "Sale (Partial)": "sell", "Exchange": "exchange"}


def text(cell):
    """Strip tags and extra spaces from a table cell."""
    cell = re.sub(r"<div.*?</div>", " ", cell, flags=re.S)   # coupon / maturity notes
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", cell))).strip()


class Senate:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers.update(HEADERS)
        for attempt in range(3):   # the site sometimes refuses a visit; wait and retry
            home = self.s.get(BASE + "/search/home/", timeout=60)
            token = re.search(r'name="csrfmiddlewaretoken" value="([^"]+)"', home.text)
            if token:
                break
            time.sleep(20 * (attempt + 1))
        else:
            raise RuntimeError("Senate site did not show its search form")
        token = token.group(1)
        self.s.post(BASE + "/search/home/", timeout=60,
                    data={"prohibition_agreement": "1", "csrfmiddlewaretoken": token},
                    headers={"Referer": BASE + "/search/home/"})

    def list_filings(self, since_iso):
        """Every electronic trade report filed since a date, newest first."""
        since = since_iso[5:7] + "/" + since_iso[8:10] + "/" + since_iso[:4] + " 00:00:00"
        csrf = self.s.cookies.get("csrftoken")
        filings, start = [], 0
        while True:
            page = self.s.post(BASE + "/search/report/data/", timeout=60, data={
                "start": str(start), "length": "100", "report_types": "[11]",
                "filer_types": "[]", "submitted_start_date": since, "submitted_end_date": "",
                "candidate_state": "", "senator_state": "", "office_id": "",
                "first_name": "", "last_name": "", "csrfmiddlewaretoken": csrf,
            }, headers={"Referer": BASE + "/search/", "X-CSRFToken": csrf}).json()
            for first, last, _full, link, filed in page["data"]:
                path = re.search(r'href="([^"]+)"', link).group(1)
                if "/ptr/" not in path:
                    continue   # paper (scanned) report
                filings.append({"id": "senate-" + path.strip("/").split("/")[-1],
                                "first": first, "last": last,
                                "reported": us_to_iso(filed), "url": BASE + path})
            start += 100
            if start >= page["recordsFiltered"]:
                return filings

    def read_filing(self, filing, parties):
        time.sleep(0.5)   # be polite to the Senate's server
        page = self.s.get(filing["url"], timeout=60).text
        body = page.split("<tbody>", 1)[1].split("</tbody>", 1)[0] if "<tbody>" in page else ""
        person = parties.find("Senate", filing["last"], filing["first"])
        name = person.get("full") or f"{filing['first']} {re.sub(r',.*', '', filing['last'])}"
        trades = []
        for row in re.findall(r"<tr>(.*?)</tr>", body, flags=re.S):
            cells = [text(c) for c in re.findall(r"<td[^>]*>(.*?)</td>", row, flags=re.S)]
            if len(cells) < 8 or cells[3] in ("--", "") or cells[6] not in TYPES:
                continue   # no ticker (bonds, funds) or an unusual row
            traded = us_to_iso(cells[1])
            trades.append({
                "name": name,
                "party": person.get("party", ""),
                "state": "",
                "group": "Senate",
                "ticker": cells[3],
                "company": cells[4] + (" (option)" if "Option" in cells[5] else ""),
                "type": TYPES[cells[6]],
                "owner": cells[2] if cells[2] != "Self" else "Self",
                "amount": cells[7],
                "traded": traded,
                "reported": filing["reported"],
                "lag_days": days_between(traded, filing["reported"]),
                "source": filing["url"],
            })
        return trades
