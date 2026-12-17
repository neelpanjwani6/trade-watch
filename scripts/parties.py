"""Look up a member of Congress (party, full name) in the public congress-legislators data."""
import re
import unicodedata

from common import get

BASE = "https://unitedstates.github.io/congress-legislators/"
FILES = ["legislators-current.json", "legislators-historical.json"]
SHORT = {"Republican": "R", "Democrat": "D", "Independent": "I"}


def plain(text):
    """Lowercase, no accents, no punctuation: 'Núñez, Jr.' -> 'nunez jr'."""
    text = unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z ]", "", text.lower()).strip()


class Parties:
    def __init__(self):
        self.people = []
        # Current members, plus anyone who served recently (people who left mid-year).
        everyone = [person for f in FILES for person in get(BASE + f).json()]
        for person in everyone:
            term = person["terms"][-1]
            if term.get("end", "") < "2025-01-01":
                continue
            name = person["name"]
            firsts = {plain(name.get("first")), plain(name.get("nickname"))} - {""}
            self.people.append({
                "chamber": "House" if term["type"] == "rep" else "Senate",
                "state": term["state"],
                "district": term.get("district"),
                "last": plain(name["last"]),
                "firsts": firsts,
                "party": SHORT.get(term.get("party"), ""),
                "full": name.get("official_full") or f"{name['first']} {name['last']}",
            })

    def find(self, chamber, last, first="", state="", district=None):
        last = plain(re.sub(r",?\s+(jr|sr|ii|iii|iv)\.?$", "", last, flags=re.I))
        first = plain(first).split(" ")[0] if first else ""
        named = [p for p in self.people if p["last"] == last or last in p["last"].split()]
        # Prefer the chamber they filed in, but people do move (House -> Senate).
        options = [p for p in named if p["chamber"] == chamber] or named
        if state:
            options = [p for p in options if p["state"] == state] or options
        if district is not None and len(options) > 1:
            options = [p for p in options if p["district"] == district] or options
        if first and len(options) > 1:
            options = [p for p in options if any(f.startswith(first) or first.startswith(f)
                                                 for f in p["firsts"])] or options
        return options[0] if len(options) == 1 else {}
