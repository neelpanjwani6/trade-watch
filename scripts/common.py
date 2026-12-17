"""Small helpers shared by every source."""
import datetime

import requests

# The SEC asks every script to say who it is in the User-Agent.
HEADERS = {"User-Agent": "TradeWatch personal project admin@example.org"}


def get(url, **kwargs):
    response = requests.get(url, headers=HEADERS, timeout=60, **kwargs)
    response.raise_for_status()
    return response


def us_to_iso(us_date):
    """'08/19/2025' -> '2025-08-19'"""
    return datetime.datetime.strptime(us_date.strip(), "%m/%d/%Y").date().isoformat()


def days_between(start_iso, end_iso):
    return (datetime.date.fromisoformat(end_iso) - datetime.date.fromisoformat(start_iso)).days
