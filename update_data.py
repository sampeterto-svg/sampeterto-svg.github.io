"""Update dashboard JSON data files with new FMCSA records.

Fetches recent records from the FMCSA Company Census (Socrata az4n-8mr2) by
add_date and merges them into site/data/carriers.json and brokers.json.

Usage:
    python3 update_data.py --days 2
"""

import argparse
import csv
import io
import json
import os
import sys
import time
from datetime import date, timedelta
from pathlib import Path

import requests

CENSUS_EXPORT_URL = "https://data.transportation.gov/api/v3/views/az4n-8mr2/export.csv"
HEADERS = {"User-Agent": "fmcsa-dashboard-updater/1.0", "Accept": "text/csv"}
if os.environ.get("SOCRATA_APP_TOKEN"):
    HEADERS["X-App-Token"] = os.environ["SOCRATA_APP_TOKEN"]
AUTH = None
if os.environ.get("SOCRATA_API_KEY_ID") and os.environ.get("SOCRATA_API_KEY_SECRET"):
    AUTH = (os.environ["SOCRATA_API_KEY_ID"], os.environ["SOCRATA_API_KEY_SECRET"])
RETRY_STATUSES = {429, 500, 502, 503, 504}
ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "site" / "data" if (ROOT / "site" / "data").is_dir() else ROOT / "data"
import time


def census_csv(query: str, tries: int = 3, timeout: int = 240) -> list[dict]:
    """Run a SoQL query on the census export endpoint and return rows (lowercase keys)."""
    last_err: Exception | None = None
    for attempt in range(1, tries + 1):
        try:
            resp = requests.get(CENSUS_EXPORT_URL, params={"query": query}, headers=HEADERS, auth=AUTH, timeout=timeout)
            if resp.status_code in RETRY_STATUSES:
                wait = int(resp.headers.get("Retry-After") or 0) or min(20, 5 * 2 ** (attempt - 1))
                print(f"Census API returned {resp.status_code}; retry {attempt}/{tries} in {wait}s", file=sys.stderr)
                time.sleep(wait)
                continue
            resp.raise_for_status()
            reader = csv.DictReader(io.StringIO(resp.text))
            return [{(k or "").strip().lower(): v for k, v in row.items()} for row in reader]
        except requests.RequestException as e:
            last_err = e
            wait = min(20, 5 * 2 ** (attempt - 1))
            print(f"Census API error ({e}); retry {attempt}/{tries} in {wait}s", file=sys.stderr)
            time.sleep(wait)
    raise last_err if last_err else RuntimeError("Census API request failed")


def fetch_recent(cutoff: str, extra_where: str = "") -> list[dict]:
    where = f"add_date >= '{cutoff}'"
    if extra_where:
        where += f" AND {extra_where}"
    query = f"SELECT * WHERE {where}"
    return census_csv(query, tries=3, timeout=240)


def cargo_list(d: dict) -> list[str]:
    out = []
    for k, v in d.items():
        if k.startswith("crgo_") and v:
            out.append(k[5:].lower())
    return out


def mc_number(d: dict) -> str:
    docket = d.get("docket1") or ""
    if not docket:
        return ""
    return f"{d.get('docket1prefix') or 'MC'} {docket}"


def format_us_date(s: str) -> str:
    if not s or len(s) != 8 or not s.isdigit():
        return s or ""
    return f"{s[4:6]}/{s[6:8]}/{s[0:4]}"


def map_carrier(d: dict, today_str: str) -> dict:
    return {
        "usdot": str(d.get("dot_number") or ""),
        "list_date": today_str,
        "legal_name": d.get("legal_name") or "",
        "dba_name": d.get("dba_name") or "",
        "address": d.get("phy_street") or "",
        "city": d.get("phy_city") or "",
        "state": d.get("phy_state") or "",
        "zip": d.get("phy_zip") or "",
        "country": d.get("phy_country") or "",
        "phone": d.get("phone") or "",
        "fax": "",
        "email": d.get("email_address") or "",
        "mc_number": mc_number(d),
        "mc_status": d.get("docket1_status_code") or "",
        "power_units": d.get("power_units") or "",
        "truck_units": d.get("truck_units") or "",
        "bus_units": d.get("bus_units") or "",
        "status": d.get("status_code") or "",
        "carrier_operation": d.get("carrier_operation") or "",
        "class": d.get("classdef") or "",
        "hm": d.get("hm_ind") or "",
        "mcs150_date": d.get("mcs150_date") or "",
        "add_date": d.get("add_date") or "",
        "cargo": cargo_list(d),
    }


def map_broker(d: dict, today_str: str) -> dict:
    street = d.get("carrier_mailing_street") or d.get("phy_street") or ""
    city = d.get("carrier_mailing_city") or d.get("phy_city") or ""
    state = d.get("carrier_mailing_state") or d.get("phy_state") or ""
    zip_code = d.get("carrier_mailing_zip") or d.get("phy_zip") or ""
    country = d.get("carrier_mailing_country") or d.get("phy_country") or ""
    address = ", ".join(x for x in [street, city, state, zip_code, country] if x)
    add_date = d.get("add_date") or ""
    carship = d.get("carship") or ""
    list_type = "BROKER" if "B" in carship else "FREIGHT FORWARDER"
    return {
        "usdot": str(d.get("dot_number") or ""),
        "list_type": list_type,
        "list_date": today_str,
        "legal_name": d.get("legal_name") or "",
        "dba_name": d.get("dba_name") or "",
        "address": address,
        "city": city,
        "state": state,
        "zip": zip_code,
        "country": country,
        "phone": d.get("phone") or "",
        "email": d.get("email_address") or "",
        "officer": d.get("company_officer_1") or "",
        "filing_date": format_us_date(add_date),
        "in_census": True,
        "mc_number": mc_number(d),
        "mc_status": d.get("docket1_status_code") or "",
        "power_units": d.get("power_units") or "",
        "truck_units": d.get("truck_units") or "",
        "status": d.get("status_code") or "",
        "class": d.get("classdef") or "",
        "mcs150_date": d.get("mcs150_date") or "",
        "add_date": add_date,
        "cargo": cargo_list(d),
    }


def merge_rows(existing: list[dict], new_rows: list[dict], key: str = "usdot") -> tuple[int, int]:
    by_key = {str(r.get(key)): r for r in existing if r.get(key)}
    added = updated = 0
    for row in new_rows:
        k = str(row.get(key) or "")
        if not k:
            continue
        cur = by_key.get(k)
        if cur is None:
            existing.append(row)
            by_key[k] = row
            added += 1
            continue
        for field, value in row.items():
            if field in ("list_date", "list_type"):
                continue
            if value in (None, "", []):
                continue
            cur[field] = value
        updated += 1
    return added, updated


def load_json(path: Path) -> list[dict]:
    if not path.exists():
        return []
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def save_json(path: Path, data: list[dict]) -> None:
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f, separators=(",", ":"), ensure_ascii=False)


def main() -> None:
    parser = argparse.ArgumentParser(description="Update dashboard data from FMCSA census.")
    parser.add_argument("--days", type=int, default=7, help="How many days back to fetch (default 7).")
    args = parser.parse_args()

    today = date.today()
    today_str = today.isoformat()
    cutoff = (today - timedelta(days=args.days)).strftime("%Y%m%d")

    print(f"Fetching FMCSA census records with add_date >= {cutoff}", file=sys.stderr)
    census = fetch_recent(cutoff)
    print(f"Got {len(census)} census records", file=sys.stderr)
    if not census:
        print("No census records returned. Keeping existing data unchanged.", file=sys.stderr)
        return

    carriers_new = [map_carrier(d, today_str) for d in census if d.get("dot_number")]
    brokers_new = [map_broker(d, today_str) for d in census if d.get("dot_number") and "B" in (d.get("carship") or "")]

    carriers_path = DATA_DIR / "carriers.json"
    brokers_path = DATA_DIR / "brokers.json"

    carriers = load_json(carriers_path)
    added, updated = merge_rows(carriers, carriers_new)
    save_json(carriers_path, carriers)
    print(f"Carriers: {len(carriers)} total (+{added} new, {updated} updated)", file=sys.stderr)

    brokers = load_json(brokers_path)
    added, updated = merge_rows(brokers, brokers_new)
    save_json(brokers_path, brokers)
    print(f"Brokers: {len(brokers)} total (+{added} new, {updated} updated)", file=sys.stderr)


if __name__ == "__main__":
    main()
