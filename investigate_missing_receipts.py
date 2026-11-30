import csv
import json
import re
import subprocess
from pathlib import Path


PACK = Path("accountant_pack_vat_2025-12-22_to_2026-03-31")
MISSING_CSV = PACK / "05_indexes" / "xero_spend_transactions_without_attachments.csv"
OUT = PACK / "05_indexes" / "missing_receipt_search_results.csv"


def run_gws(*args):
    result = subprocess.run(["gws", *args], capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip())
    lines = [line for line in result.stdout.splitlines() if not line.startswith("Using keyring")]
    return json.loads("\n".join(lines))


def header(msg, name):
    for h in msg.get("payload", {}).get("headers", []):
        if h.get("name", "").lower() == name.lower():
            return h.get("value", "")
    return ""


def search_gmail(query):
    res = run_gws(
        "gmail",
        "users",
        "messages",
        "list",
        "--params",
        json.dumps({"userId": "me", "q": query, "maxResults": 10}),
    )
    rows = []
    for item in res.get("messages", []):
        msg = run_gws(
            "gmail",
            "users",
            "messages",
            "get",
            "--params",
            json.dumps({"userId": "me", "id": item["id"], "format": "metadata"}),
        )
        rows.append(
            {
                "id": item["id"],
                "date": header(msg, "Date"),
                "from": header(msg, "From"),
                "subject": header(msg, "Subject"),
                "snippet": msg.get("snippet", ""),
            }
        )
    return rows


def terms_for(contact):
    contact_l = contact.lower()
    custom = {
        "quickfile ltd": ['("QuickFile" OR "Quick File")'],
        "william jones (director)": ['("William Jones" OR salary OR director OR payroll)'],
        "the side quest little": ['("Side Quest" OR "The Side Quest")'],
        "posthog": ["PostHog"],
        "alibaba": ["Alibaba"],
        "topcoding": ["TopCoding OR topcoding.bg"],
        "the grove": ['"The Grove"'],
        "blue bottle coffee": ['"Blue Bottle"'],
        "sammys on 2nd": ['("Sammys On 2nd" OR "Sammy" OR "2nd")'],
        "post bridge": ['"Post Bridge"'],
        "f45": ["F45"],
        "ibis cambridge": ['("Ibis Cambridge" OR ibis)'],
        "flavour station": ['("Flavour Station" OR Flavour)'],
        "monzo": ["Monzo"],
        "edinburgh trams": ['("Edinburgh Trams" OR tram)'],
        "salary": ["salary OR payroll"],
    }
    return custom.get(contact_l, [f'"{contact}"'])


def local_file_hits(contact, date, amount):
    haystacks = [
        PACK / "04_purchase_receipts_and_invoices",
        Path("gmail_invoices_q1"),
        Path("vendor_receipts"),
        Path("receipt_scan"),
    ]
    needles = [contact.lower(), contact.lower().replace(" ltd", ""), date, str(amount)]
    hits = []
    for root in haystacks:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if not path.is_file():
                continue
            name = path.name.lower()
            if any(n and n in name for n in needles):
                hits.append(str(path))
    return sorted(set(hits))[:20]


def main():
    output = []
    for row in csv.DictReader(open(MISSING_CSV)):
        contact = row["contact"]
        date = row["date"]
        amount = row["total"]
        q_parts = []
        for term in terms_for(contact):
            q_parts.append(f"after:2026/02/01 before:2026/04/01 ({term})")
            q_parts.append(f"after:2026/02/01 before:2026/04/01 ({term}) ({amount} OR £{amount})")
        seen = {}
        for query in q_parts:
            try:
                for hit in search_gmail(query):
                    seen[hit["id"]] = hit
            except Exception as exc:
                seen[f"ERROR:{query}"] = {"subject": f"ERROR: {exc}", "date": "", "from": "", "snippet": ""}
        local_hits = local_file_hits(contact, date, amount)
        output.append(
            {
                "transaction_date": date,
                "contact": contact,
                "amount": amount,
                "gmail_hit_count": len([k for k in seen if not k.startswith("ERROR:")]),
                "gmail_hits": json.dumps(list(seen.values())[:10], ensure_ascii=False),
                "local_file_hit_count": len(local_hits),
                "local_file_hits": " | ".join(local_hits),
            }
        )

    with open(OUT, "w", newline="") as f:
        fieldnames = [
            "transaction_date",
            "contact",
            "amount",
            "gmail_hit_count",
            "gmail_hits",
            "local_file_hit_count",
            "local_file_hits",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(output)
    print(json.dumps({"out": str(OUT), "rows": len(output)}, indent=2))
    for item in output:
        print(
            item["transaction_date"],
            item["contact"],
            item["amount"],
            "gmail",
            item["gmail_hit_count"],
            "local",
            item["local_file_hit_count"],
        )


if __name__ == "__main__":
    main()
