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
import io
import json
import os
import re
import sys
from datetime import date, timedelta
from pathlib import Path

import requests
from pypdf import PdfReader

MOTUS_API = "https://motus.dot.gov/api/report/getSignedUrlByTypeAndDateRange"
CENSUS_EXPORT_URL = "https://data.transportation.gov/api/v3/views/az4n-8mr2/export.csv"
HEADERS = {"User-Agent": "fmcsa-dashboard-updater/1.0", "Accept": "text/csv"}
if os.environ.get("SOCRATA_APP_TOKEN"):
    HEADERS["X-App-Token"] = os.environ["SOCRATA_APP_TOKEN"]
AUTH = None
if os.environ.get("SOCRATA_API_KEY_ID") and os.environ.get("SOCRATA_API_KEY_SECRET"):
    AUTH = (os.environ["SOCRATA_API_KEY_ID"], os.environ["SOCRATA_API_KEY_SECRET"])
RETRY_STATUSES = {429, 500, 502, 503, 504}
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
    try:
        text = "\n".join((page.extract_text(extraction_mode="layout") or "") for page in reader.pages)
    except TypeError:  # older pypdf without layout mode
        text = "\n".join((page.extract_text() or "") for page in reader.pages)
    # Layout mode keeps one row per line: USDOT, name, filing date.
    matches = re.findall(r"(?m)^\s*(\d{1,8})\s+(.{2,60}?)\s{2,}\d{2}/\d{2}/\d{4}\b", text)
    if not matches:
        matches = re.findall(r"(\d{6,})\s+([A-Z][A-Z0-9 &'.\-]+?)\s+\d{2}/\d{2}/\d{4}", text)
    seen = set()
    rows = []
    for usdot, name in matches:
        if usdot in seen:
            continue
        seen.add(usdot)
        rows.append({"date": publish_date, "usdot": usdot, "legal_name": " ".join(name.split())})
    return rows


def load_previous_emails(csv_path: str | None) -> dict[str, str]:
    """USDOT -> email from the existing daily.csv, so old rows keep their emails."""
    out: dict[str, str] = {}
    if not csv_path or not Path(csv_path).exists():
        return out
    try:
        with open(csv_path, newline="", encoding="utf-8") as f:
            for r in csv.DictReader(f):
                usdot = (r.get("usdot_number") or "").strip()
                mail = (r.get("email") or "").strip()
                if usdot and mail:
                    out[usdot] = mail
    except OSError as e:
        print(f"Could not read previous daily.csv ({e}); starting fresh", file=sys.stderr)
    return out


def enrich_emails(usdots: list[str], batch_size: int = 100) -> dict[str, str]:
    """Fetch emails for the missing USDOTs in batched census queries."""
    result: dict[str, str] = {u: "" for u in usdots}
    unique = list(dict.fromkeys(u for u in usdots if u))

    def fetch(chunk: list[str]) -> list[dict]:
        ids = ",".join(f"'{u}'" for u in chunk)
        query = f"SELECT dot_number, email_address WHERE dot_number IN ({ids})"
        try:
            return census_csv(query, tries=2, timeout=200)
        except requests.HTTPError as e:
            if e.response is not None and e.response.status_code == 400 and len(chunk) > 10:
                # URL too long for the export endpoint: split the batch in half.
                mid = len(chunk) // 2
                return fetch(chunk[:mid]) + fetch(chunk[mid:])
            raise

    for i in range(0, len(unique), batch_size):
        chunk = unique[i:i + batch_size]
        try:
            rows = fetch(chunk)
            for d in rows:
                result[str(d.get("dot_number"))] = (d.get("email_address") or "").strip()
        except Exception as e:
            print(f"Batch email lookup failed ({e}); trying smaller batches", file=sys.stderr)
            for j in range(0, len(chunk), 25):
                sub = chunk[j:j + 25]
                try:
                    rows = fetch(sub)
                    for d in rows:
                        result[str(d.get("dot_number"))] = (d.get("email_address") or "").strip()
                except Exception as e2:
                    print(f"Sub-batch email lookup failed ({e2}); skipping", file=sys.stderr)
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
        previous = load_previous_emails(args.csv_path)
        for r in all_rows:
            r["email"] = previous.get(r["usdot"], "")
        known = {r["usdot"] for r in all_rows if r.get("email")}
        missing = [r["usdot"] for r in all_rows if not r.get("email")]
        print(f"Enriching emails for {len(missing)} of {len(all_rows)} carriers (rest already known)...", file=sys.stderr)
        if missing:
            email_map = enrich_emails(missing)
            for r in all_rows:
                if not r.get("email") and r["usdot"] not in known:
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
