import csv
import json
import re
from pathlib import Path

import Quartz
import Vision
from Foundation import NSURL


PACK = Path("accountant_pack_vat_2025-12-22_to_2026-03-31")
MISSING_CSV = PACK / "05_indexes" / "xero_spend_transactions_without_attachments.csv"
OCR_DIR = PACK / "05_indexes" / "photo_ocr_text"
OUT = PACK / "05_indexes" / "photo_ocr_missing_receipt_matches.csv"


IMAGE_DIRS = [
    PACK / "06_photo_ocr_candidates",
    PACK / "04_purchase_receipts_and_invoices" / "photo_receipts",
    Path("receipt_scan"),
]


def normalized(text):
    return re.sub(r"\s+", " ", text.lower())


def amount_variants(amount):
    raw = str(amount)
    try:
        value = float(raw)
    except ValueError:
        return [raw]
    variants = {
        raw,
        f"{value:.2f}",
        f"{value:g}",
        f"£{value:.2f}",
        f"gbp {value:.2f}",
    }
    return sorted(variants)


def contact_terms(contact):
    c = contact.lower()
    custom = {
        "quickfile ltd": ["quickfile", "quick file"],
        "william jones (director)": ["william jones", "director"],
        "the side quest little": ["side quest"],
        "posthog": ["posthog"],
        "alibaba": ["alibaba"],
        "topcoding": ["topcoding", "top coding"],
        "the grove": ["the grove", "grove"],
        "blue bottle coffee": ["blue bottle"],
        "sammys on 2nd": ["sammys", "sammy", "2nd"],
        "post bridge": ["post bridge"],
        "f45": ["f45"],
        "ibis cambridge": ["ibis", "ibis cambridge"],
        "flavour station": ["flavour station", "flavor station"],
        "monzo": ["monzo"],
        "edinburgh trams": ["edinburgh trams", "tram"],
        "salary": ["salary", "payroll"],
    }
    return custom.get(c, [c])


def image_paths():
    seen = set()
    for root in IMAGE_DIRS:
        if not root.exists():
            continue
        for path in root.rglob("*"):
            if path.suffix.lower() not in [".jpg", ".jpeg", ".png", ".heic", ".webp", ".tif", ".tiff"]:
                continue
            resolved = str(path.resolve())
            if resolved in seen:
                continue
            seen.add(resolved)
            yield path


def ocr_image(path):
    url = NSURL.fileURLWithPath_(str(path.resolve()))
    request = Vision.VNRecognizeTextRequest.alloc().init()
    request.setRecognitionLevel_(Vision.VNRequestTextRecognitionLevelAccurate)
    request.setUsesLanguageCorrection_(True)
    handler = Vision.VNImageRequestHandler.alloc().initWithURL_options_(url, {})
    ok = handler.performRequests_error_([request], None)
    if not ok:
        return ""
    lines = []
    for observation in request.results() or []:
        candidates = observation.topCandidates_(1)
        if candidates:
            lines.append(str(candidates[0].string()))
    return "\n".join(lines)


def main():
    OCR_DIR.mkdir(parents=True, exist_ok=True)
    missing = list(csv.DictReader(open(MISSING_CSV)))
    match_rows = []
    processed = 0

    for path in image_paths():
        processed += 1
        try:
            text = ocr_image(path)
        except Exception as exc:
            text = f"OCR_ERROR: {type(exc).__name__}: {exc}"
        text_path = OCR_DIR / f"{path.stem[:120]}__{abs(hash(str(path.resolve())))}.txt"
        text_path.write_text(text)
        hay = normalized(text + " " + path.name)
        if len(hay.strip()) < 8:
            continue
        for txn in missing:
            terms = contact_terms(txn["contact"])
            amounts = amount_variants(txn["total"])
            term_hits = [term for term in terms if term in hay]
            amount_hits = [amount.lower() for amount in amounts if amount.lower() in hay]
            receiptish = any(word in hay for word in ["receipt", "vat", "tax", "total", "card", "sale", "invoice"])
            if term_hits or (amount_hits and receiptish):
                snippet = re.sub(r"\s+", " ", text)[:500]
                match_rows.append(
                    {
                        "transaction_date": txn["date"],
                        "contact": txn["contact"],
                        "amount": txn["total"],
                        "image": str(path),
                        "ocr_text_file": str(text_path),
                        "term_hits": " | ".join(term_hits),
                        "amount_hits": " | ".join(amount_hits),
                        "snippet": snippet,
                    }
                )

    with open(OUT, "w", newline="") as f:
        fieldnames = [
            "transaction_date",
            "contact",
            "amount",
            "image",
            "ocr_text_file",
            "term_hits",
            "amount_hits",
            "snippet",
        ]
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(match_rows)

    print(json.dumps({"processed_images": processed, "matches": len(match_rows), "out": str(OUT)}, indent=2))
    for row in match_rows:
        print(row["transaction_date"], row["contact"], row["amount"], row["image"])
        print("  hits", row["term_hits"], row["amount_hits"])
        print("  ", row["snippet"][:220])


if __name__ == "__main__":
    main()
