import csv
import json
import os
import re
import shutil
import argparse
import time
from datetime import datetime
from decimal import Decimal
from pathlib import Path

import requests
from dotenv import load_dotenv


BASE = "https://api.xero.com/api.xro/2.0"

PERIOD_START = os.getenv("VAT_PERIOD_START", "2025-12-22")
PERIOD_END = os.getenv("VAT_PERIOD_END", "2026-03-31")
PACK_DIR = Path(f"accountant_pack_vat_{PERIOD_START}_to_{PERIOD_END}")


def xero_date(value):
    y, m, d = value.split("-")
    return f"DateTime({int(y)},{int(m)},{int(d)})"


def xero_where():
    return f"Date>={xero_date(PERIOD_START)} && Date<={xero_date(PERIOD_END)}"


def safe_name(value):
    value = str(value or "").strip()
    value = re.sub(r"[^A-Za-z0-9._ -]+", "_", value)
    value = re.sub(r"\s+", " ", value).strip()
    return value[:150] or "unnamed"


def money(value):
    return Decimal(str(value or "0")).quantize(Decimal("0.01"))


def reset_pack():
    if PACK_DIR.exists():
        shutil.rmtree(PACK_DIR)
    for subdir in [
        "01_monzo_business_transactions",
        "02_xero_exports",
        "03_sales_invoices_from_xero",
        "04_purchase_receipts_and_invoices/gmail",
        "04_purchase_receipts_and_invoices/vendor_receipts",
        "04_purchase_receipts_and_invoices/photo_receipts",
        "04_purchase_receipts_and_invoices/xero_attachments",
        "05_indexes",
    ]:
        (PACK_DIR / subdir).mkdir(parents=True, exist_ok=True)


def copy_if_exists(src, dst_dir, name=None):
    src = Path(src)
    if not src.exists():
        return None
    dst = dst_dir / (name or src.name)
    shutil.copy2(src, dst)
    return dst


def refresh_xero():
    load_dotenv(".env")
    with open("xero_tokens.json") as f:
        tokens = json.load(f)
    resp = requests.post(
        "https://identity.xero.com/connect/token",
        data={
            "grant_type": "refresh_token",
            "client_id": os.getenv("XERO_CLIENT_ID"),
            "refresh_token": tokens["refresh_token"],
        },
        auth=(os.getenv("XERO_CLIENT_ID"), os.getenv("XERO_CLIENT_SECRET")),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
        timeout=30,
    )
    resp.raise_for_status()
    new_tokens = resp.json()
    new_tokens["tenant_id"] = tokens["tenant_id"]
    new_tokens["tenant_name"] = tokens.get("tenant_name")
    with open("xero_tokens.json", "w") as f:
        json.dump(new_tokens, f, indent=2)
    return new_tokens


def xero_get_all(tokens, endpoint, key):
    out = []
    page = 1
    while True:
        resp = xero_get_with_retry(
            f"{BASE}/{endpoint}",
            tokens=tokens,
            timeout=30,
            params={"where": xero_where(), "page": page},
        )
        resp.raise_for_status()
        batch = resp.json().get(key, [])
        out.extend(batch)
        if len(batch) < 100:
            break
        page += 1
    return out


def write_csv(path, rows, fieldnames):
    with open(path, "w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def export_xero_source_records(tokens):
    invoices = xero_get_all(tokens, "Invoices", "Invoices")
    bank_txns = xero_get_all(tokens, "BankTransactions", "BankTransactions")

    xero_dir = PACK_DIR / "02_xero_exports"
    (xero_dir / "xero_invoices_raw.json").write_text(json.dumps(invoices, indent=2))
    (xero_dir / "xero_bank_transactions_raw.json").write_text(json.dumps(bank_txns, indent=2))

    invoice_rows = []
    for inv in invoices:
        invoice_rows.append(
            {
                "date": (inv.get("DateString") or "")[:10],
                "due_date": (inv.get("DueDateString") or "")[:10],
                "invoice_number": inv.get("InvoiceNumber", ""),
                "type": inv.get("Type", ""),
                "status": inv.get("Status", ""),
                "contact": (inv.get("Contact") or {}).get("Name", ""),
                "sub_total": inv.get("SubTotal", ""),
                "total_tax": inv.get("TotalTax", ""),
                "total": inv.get("Total", ""),
                "currency": inv.get("CurrencyCode", ""),
                "invoice_id": inv.get("InvoiceID", ""),
            }
        )
    write_csv(
        xero_dir / "xero_invoices_index.csv",
        invoice_rows,
        [
            "date",
            "due_date",
            "invoice_number",
            "type",
            "status",
            "contact",
            "sub_total",
            "total_tax",
            "total",
            "currency",
            "invoice_id",
        ],
    )

    txn_rows = []
    for txn in bank_txns:
        txn_rows.append(
            {
                "date": (txn.get("DateString") or "")[:10],
                "type": txn.get("Type", ""),
                "status": txn.get("Status", ""),
                "contact": (txn.get("Contact") or {}).get("Name", ""),
                "reference": txn.get("Reference", ""),
                "sub_total": txn.get("SubTotal", ""),
                "total_tax": txn.get("TotalTax", ""),
                "total": txn.get("Total", ""),
                "currency": txn.get("CurrencyCode", ""),
                "has_attachments": txn.get("HasAttachments", ""),
                "bank_transaction_id": txn.get("BankTransactionID", ""),
            }
        )
    write_csv(
        xero_dir / "xero_bank_transactions_index.csv",
        txn_rows,
        [
            "date",
            "type",
            "status",
            "contact",
            "reference",
            "sub_total",
            "total_tax",
            "total",
            "currency",
            "has_attachments",
            "bank_transaction_id",
        ],
    )

    return invoices, bank_txns


def download_sales_invoice_pdfs(tokens, invoices):
    headers = {
        "Authorization": f"Bearer {tokens['access_token']}",
        "Xero-tenant-id": tokens["tenant_id"],
        "Accept": "application/pdf",
    }
    out_dir = PACK_DIR / "03_sales_invoices_from_xero"
    rows = []
    for inv in invoices:
        if inv.get("Type") != "ACCREC" or inv.get("Status") == "DELETED":
            continue
        invoice_id = inv.get("InvoiceID")
        if not invoice_id:
            continue
        date = (inv.get("DateString") or "")[:10]
        number = safe_name(inv.get("InvoiceNumber") or invoice_id)
        contact = safe_name((inv.get("Contact") or {}).get("Name", ""))
        filename = f"{date}_{number}_{contact}.pdf"
        resp = requests.get(f"{BASE}/Invoices/{invoice_id}", headers=headers, timeout=30)
        status = resp.status_code
        saved = ""
        if resp.ok and resp.content:
            path = out_dir / filename
            path.write_bytes(resp.content)
            saved = str(path.relative_to(PACK_DIR))
        rows.append(
            {
                "date": date,
                "invoice_number": inv.get("InvoiceNumber", ""),
                "contact": (inv.get("Contact") or {}).get("Name", ""),
                "status": inv.get("Status", ""),
                "total": inv.get("Total", ""),
                "download_status": status,
                "file": saved,
            }
        )
    write_csv(
        PACK_DIR / "05_indexes" / "sales_invoice_pdfs_index.csv",
        rows,
        ["date", "invoice_number", "contact", "status", "total", "download_status", "file"],
    )


def xero_headers(tokens, accept="application/json"):
    return {
        "Authorization": f"Bearer {tokens['access_token']}",
        "Xero-tenant-id": tokens["tenant_id"],
        "Accept": accept,
    }


def xero_get_with_retry(url, tokens, accept="application/json", timeout=30, params=None):
    for attempt in range(6):
        resp = requests.get(url, headers=xero_headers(tokens, accept), timeout=timeout, params=params)
        if resp.status_code != 429:
            return resp
        retry_after = resp.headers.get("Retry-After")
        wait = int(retry_after) if retry_after and retry_after.isdigit() else 5 * (attempt + 1)
        time.sleep(wait)
    return resp


def download_xero_attachments(tokens, invoices, bank_txns):
    out_dir = PACK_DIR / "04_purchase_receipts_and_invoices" / "xero_attachments"
    rows = []

    def download_for(parent_type, parent_id, date, contact, total):
        index_resp = xero_get_with_retry(
            f"{BASE}/{parent_type}/{parent_id}/Attachments",
            timeout=30,
            tokens=tokens,
        )
        if index_resp.status_code == 404:
            return
        index_resp.raise_for_status()
        for attachment in index_resp.json().get("Attachments", []):
            original_name = attachment.get("FileName") or "attachment"
            filename = f"{date}_{safe_name(contact)}_{safe_name(total)}_{safe_name(original_name)}"
            path = out_dir / filename
            content_resp = xero_get_with_retry(
                f"{BASE}/{parent_type}/{parent_id}/Attachments/{original_name}",
                tokens=tokens,
                accept="application/octet-stream",
                timeout=60,
            )
            status = content_resp.status_code
            saved = ""
            if content_resp.ok:
                path.write_bytes(content_resp.content)
                saved = str(path.relative_to(PACK_DIR))
            rows.append(
                {
                    "xero_parent_type": parent_type,
                    "xero_parent_id": parent_id,
                    "date": date,
                    "contact": contact,
                    "total": total,
                    "original_filename": original_name,
                    "download_status": status,
                    "copied_to": saved,
                }
            )

    for txn in bank_txns:
        if not txn.get("HasAttachments") or txn.get("Status") == "DELETED":
            continue
        download_for(
            "BankTransactions",
            txn.get("BankTransactionID"),
            (txn.get("DateString") or "")[:10],
            (txn.get("Contact") or {}).get("Name", ""),
            txn.get("Total", ""),
        )

    for inv in invoices:
        if not inv.get("HasAttachments") or inv.get("Status") == "DELETED":
            continue
        download_for(
            "Invoices",
            inv.get("InvoiceID"),
            (inv.get("DateString") or "")[:10],
            (inv.get("Contact") or {}).get("Name", ""),
            inv.get("Total", ""),
        )

    write_csv(
        PACK_DIR / "05_indexes" / "xero_attachments_index.csv",
        rows,
        [
            "xero_parent_type",
            "xero_parent_id",
            "date",
            "contact",
            "total",
            "original_filename",
            "download_status",
            "copied_to",
        ],
    )
    return rows


def copy_monzo_exports():
    dst = PACK_DIR / "01_monzo_business_transactions"
    copied = []
    for src in [
        f"exports/monzo_business_{PERIOD_START}_{PERIOD_END}.csv",
        f"exports/monzo_business_{PERIOD_START}_{PERIOD_END}.json",
    ]:
        path = copy_if_exists(src, dst)
        if path:
            copied.append(str(path.relative_to(PACK_DIR)))
    return copied


def copy_receipt_evidence():
    rows = []
    period_tag = os.getenv("VAT_PERIOD_TAG") or (
        "q2" if PERIOD_START == "2026-04-01" and PERIOD_END == "2026-06-30" else "q1"
    )
    targets = [
        (Path(f"gmail_invoices_{period_tag}"), PACK_DIR / "04_purchase_receipts_and_invoices" / "gmail"),
        (Path("vendor_receipts"), PACK_DIR / "04_purchase_receipts_and_invoices" / "vendor_receipts"),
        (Path("receipt_scan"), PACK_DIR / "04_purchase_receipts_and_invoices" / "photo_receipts"),
    ]
    for src_dir, dst_dir in targets:
        if not src_dir.exists():
            continue
        for src in sorted(src_dir.iterdir()):
            if not src.is_file():
                continue
            if src.name.startswith(".") or src.suffix.lower() not in [".pdf", ".png", ".jpg", ".jpeg", ".heic", ".webp", ".csv"]:
                continue
            if not should_copy_evidence(src):
                continue
            dst = copy_if_exists(src, dst_dir)
            if dst:
                rows.append(
                    {
                        "source_folder": str(src_dir),
                        "filename": src.name,
                        "copied_to": str(dst.relative_to(PACK_DIR)),
                        "size_bytes": src.stat().st_size,
                    }
                )
    write_csv(
        PACK_DIR / "05_indexes" / "purchase_evidence_file_index.csv",
        rows,
        ["source_folder", "filename", "copied_to", "size_bytes"],
    )
    return rows


def date_in_period(text):
    match = re.search(r"20\d{2}-\d{2}-\d{2}", text)
    if not match:
        return True
    date = match.group(0)
    return PERIOD_START <= date <= PERIOD_END


def should_copy_evidence(src):
    name = src.name.lower()
    if src.parent.name == "vendor_receipts" and not date_in_period(name):
        return False
    irrelevant = [
        "willjonescv",
        "willjonesemcv",
        "willjonespmcv",
        "terms-of-service",
        "vantaca_vendor",
        "o-1a_agent",
        "kortext_investor",
        "outlook-",
        "image001",
        "image002",
        "image003",
        "image004",
        "image005",
        "gm_privacy",
        "terms_of_business",
        "appendix_1a",
        "appendix_1b",
        "payroll_appendix",
        "p127-form",
        "engagement_-_ltd",
        "statutory_letter",
        "draftpayslip",
    ]
    return not any(part in name for part in irrelevant)


def write_missing_receipts(bank_txns):
    rows = []
    for txn in bank_txns:
        if txn.get("Type") != "SPEND":
            continue
        if txn.get("Status") not in ("AUTHORISED", "PAID"):
            continue
        if txn.get("HasAttachments"):
            continue
        rows.append(
            {
                "date": (txn.get("DateString") or "")[:10],
                "contact": (txn.get("Contact") or {}).get("Name", ""),
                "reference": txn.get("Reference", ""),
                "total": txn.get("Total", ""),
                "total_tax": txn.get("TotalTax", ""),
                "bank_transaction_id": txn.get("BankTransactionID", ""),
            }
        )
    rows.sort(key=lambda r: (r["date"], r["contact"], str(r["total"])))
    write_csv(
        PACK_DIR / "05_indexes" / "xero_spend_transactions_without_attachments.csv",
        rows,
        ["date", "contact", "reference", "total", "total_tax", "bank_transaction_id"],
    )
    return rows


def write_readme(monzo_files, invoices, bank_txns, evidence_rows, xero_attachment_rows, missing_rows):
    readme = f"""# VAT return information pack

Company: Perihelion Limited
Period: {PERIOD_START} to {PERIOD_END}
Prepared: {datetime.now().strftime("%Y-%m-%d %H:%M")}

This pack contains source records and supporting evidence for quoting/preparing the VAT return.

## Contents

- `01_monzo_business_transactions/` - Monzo Business transaction exports for the period.
- `02_xero_exports/` - Xero invoice and bank transaction exports for the period.
- `03_sales_invoices_from_xero/` - Sales invoice PDFs downloaded from Xero where available.
- `04_purchase_receipts_and_invoices/` - Purchase receipts/invoices found locally and attachments downloaded from Xero.
- `05_indexes/` - CSV indexes, including Xero transactions without attachments.

## Notes

- Systems used: Monzo Business and Xero.
- Receipt/invoice evidence is included where available.
- Draft VAT analysis files have intentionally not been included.
- Xero remains the best place for Stacy to review the live bookkeeping and attachments.

## Counts

- Monzo export files copied: {len(monzo_files)}
- Xero invoices exported: {len(invoices)}
- Xero bank transactions exported: {len(bank_txns)}
- Local purchase evidence files copied: {len(evidence_rows)}
- Xero attachment files downloaded: {sum(1 for row in xero_attachment_rows if row.get("copied_to"))}
- Xero spend transactions currently marked without attachments: {len(missing_rows)}

## Key index files

- `02_xero_exports/xero_invoices_index.csv`
- `02_xero_exports/xero_bank_transactions_index.csv`
- `05_indexes/sales_invoice_pdfs_index.csv`
- `05_indexes/purchase_evidence_file_index.csv`
- `05_indexes/xero_attachments_index.csv`
- `05_indexes/xero_spend_transactions_without_attachments.csv`
"""
    (PACK_DIR / "README.md").write_text(readme)


def main():
    global PERIOD_START, PERIOD_END, PACK_DIR
    parser = argparse.ArgumentParser()
    parser.add_argument("--start", default=PERIOD_START)
    parser.add_argument("--end", default=PERIOD_END)
    args = parser.parse_args()
    PERIOD_START = args.start
    PERIOD_END = args.end
    PACK_DIR = Path(f"accountant_pack_vat_{PERIOD_START}_to_{PERIOD_END}")

    reset_pack()
    monzo_files = copy_monzo_exports()
    tokens = refresh_xero()
    invoices, bank_txns = export_xero_source_records(tokens)
    download_sales_invoice_pdfs(tokens, invoices)
    xero_attachment_rows = download_xero_attachments(tokens, invoices, bank_txns)
    evidence_rows = copy_receipt_evidence()
    missing_rows = write_missing_receipts(bank_txns)
    write_readme(monzo_files, invoices, bank_txns, evidence_rows, xero_attachment_rows, missing_rows)
    print(
        json.dumps(
            {
                "pack_dir": str(PACK_DIR),
                "monzo_files": len(monzo_files),
                "xero_invoices": len(invoices),
                "xero_bank_transactions": len(bank_txns),
                "purchase_evidence_files": len(evidence_rows),
                "xero_attachment_files": sum(1 for row in xero_attachment_rows if row.get("copied_to")),
                "spend_transactions_without_attachments": len(missing_rows),
            },
            indent=2,
        )
    )


if __name__ == "__main__":
    main()
