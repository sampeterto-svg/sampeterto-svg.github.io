"""Add verified California CDFA licensed produce dealers/processors to shipper data.

- Fetches the current CDFA Market Enforcement licensee list (official state list).
- Cleans PDF extraction junk ("Page N of M ..." rows, empty names) from existing files.
- Adds a `verified` field to all shipper records.
- Merges new companies (deduped by name+state and phone) into shippers3.json / shippers4.json.

Usage:
    python3 add_ca_shippers.py
"""

import csv
import io
import json
import re
from collections import defaultdict
from datetime import date
from pathlib import Path

import requests

CDFA_URL = "https://apps4.cdfa.ca.gov/MarketEnforcementLicenseRenewalPublic/licenseelist.aspx"
LICENSE_TYPES = {
    "cbBroker": "Broker",
    "cbDealer": "Dealer",
    "cbCommissionMerchant": "Commission Merchant",
    "cbProcessor": "Processor",
    "cbCashBuyer": "Cash Buyer",
    "cbProcessorCashBuyer": "Processor Cash Buyer",
}
SOURCE = f"California CDFA Market Enforcement licensee list (retrieved {date.today().isoformat()})"
ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "site" / "data" if (ROOT / "site" / "data").is_dir() else ROOT / "data"


def norm(name: str) -> str:
    return re.sub(r"[^A-Z0-9]", "", (name or "").upper())


def digits(phone: str) -> str:
    return re.sub(r"\D", "", phone or "")


def fetch_cdfa() -> list[dict]:
    s = requests.Session()
    s.headers.update({"User-Agent": "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/120 Safari/537.36"})
    rows: list[dict] = []
    for field, label in LICENSE_TYPES.items():
        page = s.get(CDFA_URL, timeout=40)
        html = page.text

        def hidden(name: str) -> str:
            m = re.search(r'name="%s"[^>]*value="([^"]*)"' % name, html)
            return m.group(1) if m else ""

        data = {
            "__EVENTTARGET": "",
            "__EVENTARGUMENT": "",
            "__VIEWSTATE": hidden("__VIEWSTATE"),
            "__VIEWSTATEGENERATOR": hidden("__VIEWSTATEGENERATOR"),
            "__EVENTVALIDATION": hidden("__EVENTVALIDATION"),
            field: "on",
            "ddlCommodityType": "0",
            "btnGenerateList": "Generate List",
        }
        resp = s.post(CDFA_URL, data=data, timeout=60)
        resp.raise_for_status()
        parsed = list(csv.reader(io.StringIO(resp.text)))
        if not parsed or not parsed[0] or not parsed[0][0].startswith("LicenseNum"):
            print(f"No list for {label}")
            continue
        for row in parsed[1:]:
            if len(row) >= 8 and row[1].strip():
                rows.append({
                    "type": label, "license": row[0].strip(), "name": row[1].strip(),
                    "street": row[2].strip(), "city": row[3].strip(), "state": row[4].strip().upper(),
                    "zip": row[5].strip(), "phone": row[6].strip(), "exp": row[7].strip(),
                })
        print(f"{label}: {len(parsed) - 1} rows")
    return rows


def verify_existing(row: dict) -> dict:
    source = row.get("source", "")
    if "NY Ag" in source:
        row["verified"] = "NY Ag license"
    elif "PACA" in source:
        row["verified"] = "PACA license" if row.get("paca_number") else "USDA PACA list"
    else:
        row.setdefault("verified", "")
    return row


def is_junk(row: dict) -> bool:
    name = (row.get("shipper_name") or "").strip()
    if not norm(name):
        return True
    return bool(re.match(r"^Page\s+\d+\s+of\s+\d+", name, re.I))


def main() -> None:
    cdfa = fetch_cdfa()
    print(f"CDFA rows: {len(cdfa)}")
    if not cdfa:
        print("No CDFA rows returned. Keeping existing shipper data unchanged.")
        return

    existing: list[dict] = []
    for i in (1, 2):
        path = DATA_DIR / f"shippers{i}.json"
        rows = json.load(open(path, encoding="utf-8"))
        before = len(rows)
        rows = [verify_existing(r) for r in rows if not is_junk(r)]
        print(f"shippers{i}.json: {before} -> {len(rows)} (removed {before - len(rows)} junk rows)")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(rows, f, separators=(",", ":"), ensure_ascii=False)
        existing.extend(rows)

    ex_names = {(norm(r.get("shipper_name")), (r.get("state") or "").upper()) for r in existing}
    ex_phones = {digits(r.get("phone")) for r in existing if len(digits(r.get("phone"))) >= 10}

    groups: dict[tuple, list[dict]] = defaultdict(list)
    for r in cdfa:
        groups[(norm(r["name"]), r["state"], norm(r["city"]))].append(r)

    new_rows: list[dict] = []
    skipped = 0
    for (_, state, _), grp in sorted(groups.items()):
        r0 = grp[0]
        if (norm(r0["name"]), state) in ex_names or digits(r0["phone"]) in ex_phones:
            skipped += 1
            continue
        types = list(dict.fromkeys(g["type"] for g in grp))
        licenses = list(dict.fromkeys(g["license"] for g in grp))
        expires = max((g["exp"] for g in grp if g["exp"]), default="")
        exp_fmt = expires
        m = re.match(r"^(\d{2})/(\d{2})/(\d{4})$", expires)
        if m:
            exp_fmt = f"{m.group(3)}-{m.group(1)}-{m.group(2)}"
        new_rows.append({
            "shipper_name": r0["name"].upper(),
            "street_address": r0["street"],
            "city": r0["city"].upper(),
            "state": state,
            "zip": r0["zip"],
            "country": "US",
            "phone": r0["phone"],
            "email": "",
            "fax": "",
            "paca_number": "",
            "commodity": "Farm products / produce (" + ", ".join(types) + ")",
            "equipment": "Reefer",
            "note": "CA licensed " + ", ".join(types) + "; license expires " + exp_fmt
                    + ". Produce -> reefer inferred; dedicated loads: not public.",
            "source": SOURCE,
            "verified": "CA CDFA license",
            "license_types": ", ".join(types),
            "license_number": ", ".join(licenses),
            "license_expires": exp_fmt,
        })

    print(f"New CA companies after dedupe: {len(new_rows)} (skipped {skipped} duplicates)")

    half = (len(new_rows) + 1) // 2
    parts = {"shippers3.json": new_rows[:half], "shippers4.json": new_rows[half:]}
    for fname, rows in parts.items():
        with open(DATA_DIR / fname, "w", encoding="utf-8") as f:
            json.dump(rows, f, separators=(",", ":"), ensure_ascii=False)
        print(f"Wrote {fname}: {len(rows)} rows")

    total = len(existing) + len(new_rows)
    print(f"Total shippers: {total}")


if __name__ == "__main__":
    main()
