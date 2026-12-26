"""Daily FMCSA publications scraper.

Fetches the Daily FMCSA Publications page data from MOTUS, extracts carrier
records, and appends them to a Google Sheet.

Usage (automation):
    python3 main.py --type REGISTER --from-date 2026-12-12 --to-date 2026-12-18 --sheet-id <ID> --creds <json>
    python3 main.py --no-sheet --json > output.json

Backward compatible (summarize file):
    python3 main.py [file]
    python3 main.py --json
"""

import argparse
import csv
import json
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import requests
from pypdf import PdfReader

MOTUS_API = "https://motus.dot.gov/api/report/getSignedUrlByTypeAndDateRange"
CENSUS_API = "https://data.transportation.gov/resource/az4n-8mr2.json"
HEADERS = {"User-Agent": "fmcsa-dashboard-updater/1.0"}
RETRY_STATUSES = {429, 500, 502, 503, 504}
import time


def get_with_retry(params: dict, tries: int = 5) -> requests.Response:
    """GET the census API, retrying on rate limits and server errors."""
    last: requests.Response | None = None
    for attempt in range(1, tries + 1):
        last = requests.get(CENSUS_API, params=params, headers=HEADERS, timeout=90)
        if last.status_code not in RETRY_STATUSES:
            last.raise_for_status()
            return last
        wait = int(last.headers.get("Retry-After") or 0) or min(20, 5 * 2 ** (attempt - 1))
        print(f"Census API returned {last.status_code}; retry {attempt}/{tries} in {wait}s", file=sys.stderr)
        time.sleep(wait)
    last.raise_for_status()
    return last


def summarize(text: str) -> dict[str, int]:
    return {
        "lines": len(text.splitlines()),
        "words": len(text.split()),
        "characters": len(text),
    }


def fetch_signed_urls(doc_type: str, from_date: str, to_date: str) -> list[dict]:
    url = f"{MOTUS_API}/{doc_type}/{from_date}/{to_date}"
    resp = requests.get(url, timeout=30)
    resp.raise_for_status()
    data = resp.json()
    key = "Register" if doc_type.upper() == "REGISTER" else "Bff"
    return data.get(key, [])


def download_pdf(url: str, dest: Path) -> None:
    resp = requests.get(url, timeout=60)
    resp.raise_for_status()
    dest.write_bytes(resp.content)


def extract_carriers(pdf_path: Path, publish_date: str) -> list[dict]:
    reader = PdfReader(str(pdf_path))
    text = ""
    for page in reader.pages:
        text += page.extract_text() or ""
    matches = re.findall(r"(\d{6,})\s+([A-Z][A-Z0-9 &'.\-]+?)\s+\d{2}/\d{2}/\d{4}", text)
    seen = set()
    rows = []
    for usdot, name in matches:
        if usdot in seen:
            continue
        seen.add(usdot)
        rows.append({"date": publish_date, "usdot": usdot, "legal_name": name.strip()})
    return rows


def enrich_emails(usdots: list[str], batch_size: int = 100) -> dict[str, str]:
    """Fetch emails for many USDOTs in batched census queries."""
    result: dict[str, str] = {u: "" for u in usdots}
    unique = list(dict.fromkeys(u for u in usdots if u))
    for i in range(0, len(unique), batch_size):
        chunk = unique[i:i + batch_size]
        ids = ",".join(f"'{u}'" for u in chunk)
        try:
            resp = get_with_retry({"$where": f"dot_number IN ({ids})", "$select": "dot_number,email_address", "$limit": len(chunk)}, tries=3)
            for d in (resp.json() or []):
                result[str(d.get("dot_number"))] = d.get("email_address") or ""
        except Exception as e:
            print(f"Batch email lookup failed ({e}); falling back per USDOT", file=sys.stderr)
            for u in chunk:
                try:
                    r = requests.get(f"{CENSUS_API}?$where=dot_number=%27{u}%27", headers=HEADERS, timeout=20)
                    if r.status_code == 200:
                        data = r.json()
                        if data:
                            result[u] = data[0].get("email_address") or ""
                except Exception:
                    pass
    return result


def get_sheet_client(creds_path: str):
    try:
        import gspread
        from google.oauth2.service_account import Credentials
    except ImportError:
        print("Install gspread and google-auth: pip install gspread google-auth", file=sys.stderr)
        raise
    scopes = ["https://www.googleapis.com/auth/spreadsheets"]
    creds = Credentials.from_service_account_file(creds_path, scopes=scopes)
    return gspread.authorize(creds)


def append_to_sheet(sheet_id: str, creds_path: str, rows: list[dict]) -> None:
    client = get_sheet_client(creds_path)
    sh = client.open_by_key(sheet_id)
    ws = sh.sheet1
    values = [[r["date"], r["usdot"], r["legal_name"], r.get("email", "")] for r in rows]
    if values:
        ws.append_rows(values, value_input_option="USER_ENTERED")


def main() -> None:
    parser = argparse.ArgumentParser(description="Summarize a UTF-8 text file or scrape FMCSA publications.")
    parser.add_argument("file", nargs="?", type=Path, default=None,
                        help="Optional text file to summarize (default: sample.txt).")
    parser.add_argument("--json", action="store_true", help="Print machine-readable JSON.")
    # Automation options
    parser.add_argument("--type", default="REGISTER", choices=["REGISTER", "BFF"],
                        help="Publication type (default: REGISTER)")
    parser.add_argument("--from-date", dest="from_date", default=None,
                        help="Start date YYYY-MM-DD (default: 7 days ago)")
    parser.add_argument("--to-date", dest="to_date", default=None,
                        help="End date YYYY-MM-DD (default: today)")
    parser.add_argument("--sheet-id", dest="sheet_id", default=None,
                        help="Google Sheet ID to append to")
    parser.add_argument("--creds", default=None,
                        help="Path to Google service account JSON")
    parser.add_argument("--enrich-email", action="store_true",
                        help="Look up email via DOT Census API")
    parser.add_argument("--no-sheet", action="store_true",
                        help="Skip Google Sheet update")
    parser.add_argument("--csv", dest="csv_path", default=None,
                        help="Write results to CSV file")

    args = parser.parse_args()

    # Decide mode: automation if any automation-specific flag is provided,
    # otherwise backward-compatible summarize mode.
    automation_requested = any([
        args.from_date is not None,
        args.to_date is not None,
        args.sheet_id is not None,
        args.creds is not None,
        args.csv_path is not None,
        args.enrich_email,
        args.type != "REGISTER",
        "--no-sheet" in sys.argv,
    ])

    if not automation_requested:
        file_path = args.file if args.file is not None else Path(__file__).with_name("sample.txt")
        try:
            result = summarize(file_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError) as error:
            parser.exit(1, f"Could not read {file_path.name}: {error}\n")
        if args.json:
            print(json.dumps(result))
        else:
            print(f"File: {file_path.name}")
            print(f"Lines: {result['lines']}")
            print(f"Words: {result['words']}")
            print(f"Characters: {result['characters']}")
        return

    # Automation mode
    today = date.today()
    from_date = args.from_date or (today - timedelta(days=7)).isoformat()
    to_date = args.to_date or today.isoformat()

    urls = fetch_signed_urls(args.type, from_date, to_date)
    all_rows = []
    work_dir = Path("/tmp/fmcsa_work")
    work_dir.mkdir(parents=True, exist_ok=True)

    for item in urls:
        pub_date = item["date"]
        url = item["url"]
        pdf_path = work_dir / f"{args.type}_{pub_date}.pdf"
        print(f"Downloading {pub_date}...", file=sys.stderr)
        download_pdf(url, pdf_path)
        rows = extract_carriers(pdf_path, pub_date)
        for r in rows:
            r["email"] = ""
        all_rows.extend(rows)
        print(f"  extracted {len(rows)} carriers", file=sys.stderr)

    if args.enrich_email and all_rows:
        print(f"Enriching emails for {len(all_rows)} carriers...", file=sys.stderr)
        email_map = enrich_emails([r["usdot"] for r in all_rows])
        for r in all_rows:
            r["email"] = email_map.get(r["usdot"], "")
        print(f"Enriched {sum(1 for r in all_rows if r.get('email'))} emails", file=sys.stderr)

    if args.csv_path:
        with open(args.csv_path, "w", newline="", encoding="utf-8") as f:
            w = csv.writer(f)
            w.writerow(["list_date", "usdot_number", "legal_name", "email"])
            for r in all_rows:
                w.writerow([r["date"], r["usdot"], r["legal_name"], r.get("email", "")])
        print(f"Wrote {len(all_rows)} rows to {args.csv_path}", file=sys.stderr)

    if args.json:
        print(json.dumps(all_rows, indent=2))

    if not args.no_sheet and args.sheet_id and args.creds:
        print("Appending to Google Sheet...", file=sys.stderr)
        append_to_sheet(args.sheet_id, args.creds, all_rows)
        print(f"Appended {len(all_rows)} rows", file=sys.stderr)
    elif not args.no_sheet and (not args.sheet_id or not args.creds):
        print("Sheet update skipped: provide --sheet-id and --creds", file=sys.stderr)


if __name__ == "__main__":
    main()
