import argparse
import csv
import json
import os
from pathlib import Path

import requests
from dotenv import load_dotenv


load_dotenv(".env")


def get_transactions(account_id, start, end):
    token = os.getenv("MONZO_ACCESS_TOKEN")
    if not token:
        raise SystemExit("MONZO_ACCESS_TOKEN is not set in .env")

    transactions = []
    seen = set()
    since = f"{start}T00:00:00Z"
    before = f"{end}T23:59:59Z"
    while True:
        params = {
            "account_id": account_id,
            "since": since,
            "before": before,
            "limit": 100,
            "expand[]": "merchant",
        }
        resp = requests.get(
            "https://api.monzo.com/transactions",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
            timeout=30,
        )
        if resp.status_code == 403:
            params.pop("expand[]", None)
            resp = requests.get(
                "https://api.monzo.com/transactions",
                headers={"Authorization": f"Bearer {token}"},
                params=params,
                timeout=30,
            )
        resp.raise_for_status()
        batch = resp.json().get("transactions", [])
        new_batch = [txn for txn in batch if txn.get("id") not in seen]
        for txn in new_batch:
            seen.add(txn.get("id"))
        transactions.extend(new_batch)
        if len(batch) < 100 or not new_batch:
            break
        since = max(txn["created"] for txn in batch if txn.get("created"))
    return transactions


def row(txn):
    merchant = txn.get("merchant") or {}
    return {
        "created": txn.get("created", ""),
        "settled": txn.get("settled", ""),
        "description": txn.get("description", ""),
        "merchant": merchant.get("name", ""),
        "amount": f"{(txn.get('amount') or 0) / 100:.2f}",
        "currency": txn.get("currency", ""),
        "local_amount": f"{(txn.get('local_amount') or 0) / 100:.2f}",
        "local_currency": txn.get("local_currency", ""),
        "category": txn.get("category", ""),
        "notes": txn.get("notes", ""),
        "id": txn.get("id", ""),
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", required=True)
    parser.add_argument("--end", required=True)
    parser.add_argument("--account-id", default=os.getenv("MONZO_BUSINESS_ACCOUNT_ID"))
    args = parser.parse_args()
    if not args.account_id:
        raise SystemExit("No Monzo account id supplied")

    txns = get_transactions(args.account_id, args.start, args.end)
    rows = [row(txn) for txn in txns]
    rows.sort(key=lambda item: item["created"])

    out_dir = Path("exports")
    out_dir.mkdir(exist_ok=True)
    stem = f"monzo_business_{args.start}_{args.end}"
    (out_dir / f"{stem}.json").write_text(json.dumps(txns, indent=2))
    with open(out_dir / f"{stem}.csv", "w", newline="") as f:
        fields = [
            "created",
            "settled",
            "description",
            "merchant",
            "amount",
            "currency",
            "local_amount",
            "local_currency",
            "category",
            "notes",
            "id",
        ]
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    print(json.dumps({"transactions": len(rows), "csv": str(out_dir / f"{stem}.csv"), "json": str(out_dir / f"{stem}.json")}, indent=2))


if __name__ == "__main__":
    main()
