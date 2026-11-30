"""Month-by-month comparison of Monzo bank lines against the Xero ledger.

Read-only. Inputs are files already on disk:
  - every exports/monzo_business_*.json (merged, newest copy of each tx wins)
  - exports/xero_<from>_<to>/ written by export_xero_period.py

Matching, one-to-one, in this order:
  1. a Xero row whose reference/description quotes the Monzo tx id
  2. same signed amount, closest date within --window days

Writes to exports/baseline_<to>/:
  monthly_summary.csv, unmatched_monzo.csv, unmatched_xero.csv,
  unreconciled_xero.csv, matches.csv

Usage:
    venv/bin/python reconciliation_baseline.py --from 2026-04-01 --to 2026-11-30
"""

import argparse
import csv
import glob
import json
import re
from collections import defaultdict
from datetime import date, datetime, timezone
from decimal import Decimal
from pathlib import Path

TX_ID = re.compile(r"tx_[0-9A-Za-z]{10,}")


def xero_day(value):
    ms = int(re.search(r"\d+", value).group())
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).date()


def load_monzo(start, end):
    """Merge all Monzo exports; return (rows, last date covered)."""
    by_id, covered_to = {}, None
    for path in sorted(glob.glob("exports/monzo_business_*.json")):
        data = json.load(open(path))
        txns = data if isinstance(data, list) else data.get("transactions", [])
        for t in txns:
            prev = by_id.get(t["id"])
            if prev is None or (t.get("updated") or "") >= (prev.get("updated") or ""):
                by_id[t["id"]] = t
        days = [t["created"][:10] for t in txns]
        if days:
            covered_to = max(covered_to or days[0], max(days))
    rows = []
    for t in by_id.values():
        day = date.fromisoformat(t["created"][:10])
        if not (start <= day <= end) or t.get("decline_reason") or t.get("amount") == 0:
            continue
        merchant = t.get("merchant")
        name = (merchant or {}).get("name") if isinstance(merchant, dict) else None
        rows.append({
            "id": t["id"],
            "date": day,
            "amount": Decimal(t["amount"]) / 100,
            "name": name or (t.get("counterparty") or {}).get("name") or t.get("description", ""),
            "pending": not t.get("settled"),
            "local": f"{Decimal(t.get('local_amount', 0)) / 100} {t.get('local_currency', '')}",
        })
    return rows, date.fromisoformat(covered_to) if covered_to else None


def load_xero(folder):
    rows = []
    for t in json.load(open(folder / "bank_transactions.json")):
        if t["Status"] != "AUTHORISED":
            continue
        sign = Decimal(1) if t["Type"].startswith("RECEIVE") else Decimal(-1)
        text = " ".join([t.get("Reference") or ""] + [l.get("Description") or "" for l in t["LineItems"]])
        taxes = {l.get("TaxType") for l in t["LineItems"]}
        rows.append({
            "id": t["BankTransactionID"],
            "kind": t["Type"],
            "date": xero_day(t["Date"]),
            "amount": sign * Decimal(str(t["Total"])),
            "name": (t.get("Contact") or {}).get("Name", ""),
            "reconciled": t.get("IsReconciled", False),
            "attachments": t.get("HasAttachments", False),
            "vat": Decimal(str(t.get("TotalTax", 0))),
            "taxes": "|".join(sorted(x for x in taxes if x)),
            "tx_ids": set(TX_ID.findall(text)),
        })
    for p in json.load(open(folder / "payments.json")):
        if p["Status"] != "AUTHORISED":
            continue
        inv = p.get("Invoice") or {}
        sign = Decimal(1) if inv.get("Type") == "ACCREC" else Decimal(-1)
        rows.append({
            "id": p["PaymentID"],
            "kind": f"PAYMENT {inv.get('InvoiceNumber', '')}",
            "date": xero_day(p["Date"]),
            "amount": sign * Decimal(str(p["Amount"])),
            "name": (inv.get("Contact") or {}).get("Name", ""),
            "reconciled": p.get("IsReconciled", False),
            "attachments": True,
            "vat": Decimal(0),
            "taxes": "",
            "tx_ids": set(),
        })
    return rows


def match(monzo, xero, window):
    pairs, used = {}, set()
    by_tx = defaultdict(list)
    for x in xero:
        for tx in x["tx_ids"]:
            by_tx[tx].append(x)
    for m in monzo:
        for x in by_tx.get(m["id"], []):
            if x["id"] not in used:
                pairs[m["id"]] = (x, "tx id")
                used.add(x["id"])
                break
    for m in sorted(monzo, key=lambda r: r["date"]):
        if m["id"] in pairs:
            continue
        options = [x for x in xero if x["id"] not in used and x["amount"] == m["amount"]
                   and abs((x["date"] - m["date"]).days) <= window]
        if options:
            best = min(options, key=lambda x: abs((x["date"] - m["date"]).days))
            pairs[m["id"]] = (best, "amount+date")
            used.add(best["id"])
    return pairs, used


def write_csv(path, rows, fields):
    with open(path, "w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k) for k in fields})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--from", dest="start", required=True)
    ap.add_argument("--to", dest="end", required=True)
    ap.add_argument("--window", type=int, default=5)
    args = ap.parse_args()
    start, end = date.fromisoformat(args.start), date.fromisoformat(args.end)

    monzo, covered_to = load_monzo(start, end)
    xero = load_xero(Path("exports") / f"xero_{args.start}_{args.end}")
    pairs, used = match(monzo, xero, args.window)

    out = Path("exports") / f"baseline_{args.end}"
    out.mkdir(parents=True, exist_ok=True)

    month = lambda d: d.strftime("%Y-%m")
    months = sorted({month(r["date"]) for r in monzo + xero})
    summary = []
    for mo in months:
        mz = [r for r in monzo if month(r["date"]) == mo]
        xr = [r for r in xero if month(r["date"]) == mo]
        spend = [r for r in xr if r["kind"] == "SPEND"]
        summary.append({
            "month": mo,
            "monzo_lines": len(mz),
            "monzo_net": sum((r["amount"] for r in mz), Decimal(0)),
            "monzo_pending": sum(r["pending"] for r in mz),
            "xero_rows": len(xr),
            "xero_net": sum((r["amount"] for r in xr), Decimal(0)),
            "net_difference": sum((r["amount"] for r in mz), Decimal(0)) - sum((r["amount"] for r in xr), Decimal(0)),
            "matched": sum(1 for r in mz if r["id"] in pairs),
            "monzo_unmatched": sum(1 for r in mz if r["id"] not in pairs),
            "xero_unmatched": sum(1 for r in xr if r["id"] not in used),
            "xero_unreconciled": sum(1 for r in xr if not r["reconciled"]),
            "spend_without_attachment": sum(1 for r in spend if not r["attachments"]),
            "vat_coded_without_attachment": sum(1 for r in spend if not r["attachments"] and r["vat"]),
            "input_vat_coded": sum((r["vat"] for r in spend), Decimal(0)),
        })

    fields = list(summary[0].keys())
    write_csv(out / "monthly_summary.csv", summary, fields)
    write_csv(out / "unmatched_monzo.csv",
              [r for r in sorted(monzo, key=lambda r: r["date"]) if r["id"] not in pairs],
              ["date", "amount", "name", "pending", "local", "id"])
    write_csv(out / "unmatched_xero.csv",
              [r for r in sorted(xero, key=lambda r: r["date"]) if r["id"] not in used],
              ["date", "amount", "name", "kind", "reconciled", "attachments", "taxes", "id"])
    write_csv(out / "unreconciled_xero.csv",
              [r for r in sorted(xero, key=lambda r: r["date"]) if not r["reconciled"]],
              ["date", "amount", "name", "kind", "attachments", "taxes", "id"])
    write_csv(out / "matches.csv",
              [{"date": m["date"], "amount": m["amount"], "monzo": m["name"], "xero": pairs[m["id"]][0]["name"],
                "xero_date": pairs[m["id"]][0]["date"], "how": pairs[m["id"]][1]}
               for m in sorted(monzo, key=lambda r: r["date"]) if m["id"] in pairs],
              ["date", "amount", "monzo", "xero", "xero_date", "how"])

    print(f"Monzo data covers up to {covered_to}; later Xero rows have nothing to match against.")
    print(",".join(fields))
    for s in summary:
        print(",".join(str(s[k]) for k in fields))
    print(f"-> {out}")


if __name__ == "__main__":
    main()
