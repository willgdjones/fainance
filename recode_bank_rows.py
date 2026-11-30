"""Change the account/tax coding of existing single-line Xero bank transactions.

Input CSV columns: xero_id, account, tax, description
Xero refuses edits to reconciled rows, so unreconcile them in the Xero UI first
(Account transactions > open row > Options > Unreconcile; NOT "Remove & Redo",
which deletes the row). Reconcile them again afterwards.

Usage:
    venv/bin/python recode_bank_rows.py rows.csv            # dry run
    venv/bin/python recode_bank_rows.py rows.csv --post     # apply
"""

import argparse
import csv
import time
from pathlib import Path

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

from upload_receipts import refresh_xero_token  # noqa: E402

API = "https://api.xero.com/api.xro/2.0"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rows")
    ap.add_argument("--post", action="store_true")
    args = ap.parse_args()

    tokens = refresh_xero_token()
    s = requests.Session()
    s.headers.update({"Authorization": f"Bearer {tokens['access_token']}",
                      "Xero-tenant-id": tokens["tenant_id"], "Accept": "application/json"})

    for r in csv.DictReader(open(args.rows)):
        txn = s.get(f"{API}/BankTransactions/{r['xero_id']}", timeout=60).json()["BankTransactions"][0]
        label = f"{txn['DateString'][:10]} £{txn['Total']} {(txn.get('Contact') or {}).get('Name', '')}"
        lines = txn["LineItems"]
        if len(lines) != 1:
            print(f"SKIP {label}: {len(lines)} lines, edit in Xero")
            continue
        old = (lines[0].get("AccountCode"), lines[0].get("TaxType"))
        new = (r["account"], r["tax"])
        if old == new:
            print(f"OK   {label}: already {new}")
            continue
        if txn.get("IsReconciled"):
            print(f"WAIT {label}: {old} -> {new}, unreconcile it in Xero first")
            continue
        if not args.post:
            print(f"WOULD {label}: {old} -> {new}")
            continue
        line = {"LineItemID": lines[0]["LineItemID"], "Description": r["description"],
                "Quantity": 1, "UnitAmount": lines[0]["LineAmount"],
                "AccountCode": r["account"], "TaxType": r["tax"]}
        resp = s.post(f"{API}/BankTransactions/{r['xero_id']}",
                      json={"BankTransactions": [{"BankTransactionID": r["xero_id"], "LineItems": [line]}]}, timeout=60)
        resp.raise_for_status()
        print(f"DONE {label}: {old} -> {new}")
        time.sleep(1.1)


if __name__ == "__main__":
    main()
