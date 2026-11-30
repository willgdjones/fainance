"""Post Monzo bank lines to Xero as spend/receive-money transactions.

Input is a CSV with columns:
    monzo_id, date, amount, contact, account, tax, description[, attachments]
amount is signed GBP (negative = money out). attachments is an optional
"|"-separated list of receipt files uploaded to the new Xero row. Each Xero row gets the reference
"Monzo <monzo_id>", which makes reruns safe (rows already in Xero with that
reference are skipped) and lets reconciliation_baseline.py pair them exactly.

Nothing is reconciled: match the new rows to the bank feed in the Xero UI.

Usage:
    venv/bin/python post_bank_rows.py rows.csv            # dry run
    venv/bin/python post_bank_rows.py rows.csv --post     # create in Xero
"""

import argparse
import csv
import json
import time
from pathlib import Path
from urllib.parse import quote

import requests
from dotenv import load_dotenv

load_dotenv(Path(__file__).with_name(".env"))

from upload_receipts import refresh_xero_token  # noqa: E402

API = "https://api.xero.com/api.xro/2.0"
CONTENT_TYPES = {".pdf": "application/pdf", ".txt": "text/plain", ".png": "image/png",
                 ".jpg": "image/jpeg", ".jpeg": "image/jpeg"}


def existing_references(session):
    refs, page = set(), 1
    while True:
        resp = session.get(f"{API}/BankTransactions", params={"page": page, "where": 'Status=="AUTHORISED"'}, timeout=60)
        resp.raise_for_status()
        batch = resp.json()["BankTransactions"]
        refs.update(t.get("Reference") or "" for t in batch)
        if len(batch) < 100:
            return refs
        page += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("rows")
    ap.add_argument("--post", action="store_true")
    args = ap.parse_args()
    rows = list(csv.DictReader(open(args.rows)))

    tokens = refresh_xero_token()
    session = requests.Session()
    session.headers.update({"Authorization": f"Bearer {tokens['access_token']}",
                            "Xero-tenant-id": tokens["tenant_id"], "Accept": "application/json"})
    accounts = session.get(f"{API}/Accounts", timeout=60).json()["Accounts"]
    bank = next(a["AccountID"] for a in accounts if a["Type"] == "BANK" and a["Name"] == "Business Account")
    codes = {a["Code"] for a in accounts if a.get("Code") and a["Status"] == "ACTIVE"}
    refs = existing_references(session)

    log_path = Path(args.rows).with_suffix(".log.csv")
    log = []
    for r in rows:
        ref = f"Monzo {r['monzo_id']}"
        amount = float(r["amount"])
        if r["account"] not in codes:
            raise SystemExit(f"Unknown or inactive account {r['account']} for {ref}")
        if ref in refs:
            log.append(r | {"status": "already in Xero", "xero_id": ""})
            continue
        if not args.post:
            log.append(r | {"status": "would create", "xero_id": ""})
            continue
        body = {"BankTransactions": [{
            "Type": "RECEIVE" if amount > 0 else "SPEND",
            "Date": r["date"],
            "Contact": {"Name": r["contact"]},
            "BankAccount": {"AccountID": bank},
            "LineAmountTypes": "Inclusive",
            "Reference": ref,
            "LineItems": [{"Description": r["description"], "Quantity": 1, "UnitAmount": abs(amount),
                           "AccountCode": r["account"], "TaxType": r["tax"]}],
        }]}
        for attempt in range(5):
            resp = session.post(f"{API}/BankTransactions", json=body,
                                headers={"Idempotency-Key": ref}, timeout=60)
            if resp.status_code != 429:
                break
            time.sleep(int(resp.headers.get("Retry-After", "10")) + attempt)
        resp.raise_for_status()
        txn = resp.json()["BankTransactions"][0]
        if txn.get("HasValidationErrors"):
            raise SystemExit(f"{ref}: {txn.get('ValidationErrors')}")
        refs.add(ref)
        ident = txn["BankTransactionID"]
        attached = []
        for path in filter(None, (r.get("attachments") or "").split("|")):
            p = Path(path)
            ctype = CONTENT_TYPES.get(p.suffix.lower(), "application/octet-stream")
            url = f"{API}/BankTransactions/{ident}/Attachments/{quote(p.name)}"
            up = session.put(url, data=p.read_bytes(), headers={"Content-Type": ctype}, timeout=120)
            up.raise_for_status()
            attached.append(p.name)
            time.sleep(1.1)
        log.append(r | {"status": "created", "xero_id": ident, "attached": len(attached)})
        time.sleep(1.1)

    with open(log_path, "w", newline="") as f:
        fields = list(dict.fromkeys(k for row in log for k in row))
        w = csv.DictWriter(f, fieldnames=fields, restval="")
        w.writeheader()
        w.writerows(log)
    counts = {}
    for row in log:
        counts[row["status"]] = counts.get(row["status"], 0) + 1
    print(json.dumps(counts | {"log": str(log_path)}))


if __name__ == "__main__":
    main()
