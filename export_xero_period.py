"""Export Xero ledger records for a date range to exports/xero_<from>_<to>/.

Read-only. Pulls bank transactions, bank transfers, invoices, credit notes
and payments (all statuses, so deleted/voided rows are visible too), plus the
bank-account and tax-rate lists needed to interpret them.

Usage:
    venv/bin/python export_xero_period.py --from 2026-04-01 --to 2026-11-30
"""

import argparse
import json
import os
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

from upload_receipts import refresh_xero_token  # noqa: E402

API = "https://api.xero.com/api.xro/2.0"


def xero_date(iso):
    y, m, d = iso.split("-")
    return f"DateTime({int(y)},{int(m)},{int(d)})"


def get(session, endpoint, params=None):
    """GET with backoff on Xero's 60-calls-per-minute limit."""
    for attempt in range(6):
        resp = session.get(f"{API}/{endpoint}", params=params, timeout=60)
        if resp.status_code == 429:
            wait = int(resp.headers.get("Retry-After", "10"))
            time.sleep(min(wait, 60) + attempt)
            continue
        resp.raise_for_status()
        return resp.json()
    resp.raise_for_status()


def paged(session, endpoint, key, where):
    """Fetch every page; paging also makes Xero return full line items."""
    rows, page = [], 1
    while True:
        batch = get(session, endpoint, {"where": where, "page": page}).get(key, [])
        rows.extend(batch)
        if len(batch) < 100:
            return rows
        page += 1


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--from", dest="start", required=True)
    parser.add_argument("--to", dest="end", required=True)
    args = parser.parse_args()

    tokens = refresh_xero_token()
    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {tokens['access_token']}",
        "Xero-tenant-id": tokens["tenant_id"],
        "Accept": "application/json",
    })

    where = f"Date >= {xero_date(args.start)} && Date <= {xero_date(args.end)}"
    out = Path("exports") / f"xero_{args.start}_{args.end}"
    out.mkdir(parents=True, exist_ok=True)

    datasets = {
        "bank_transactions": paged(session, "BankTransactions", "BankTransactions", where),
        "bank_transfers": get(session, "BankTransfers", {"where": where}).get("BankTransfers", []),
        "invoices": paged(session, "Invoices", "Invoices", where),
        "credit_notes": paged(session, "CreditNotes", "CreditNotes", where),
        "payments": paged(session, "Payments", "Payments", where),
        "accounts": get(session, "Accounts").get("Accounts", []),
        "tax_rates": get(session, "TaxRates").get("TaxRates", []),
    }

    for name, rows in datasets.items():
        (out / f"{name}.json").write_text(json.dumps(rows, indent=2))
    print(json.dumps({k: len(v) for k, v in datasets.items()} | {"out": str(out)}))


if __name__ == "__main__":
    main()
