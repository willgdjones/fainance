"""Download invoice PDFs from Gmail and upload them to matching Xero bank transactions."""
import json
import subprocess
import base64
import os
import requests
from dotenv import load_dotenv

load_dotenv()

# Email message IDs and their invoice details
# Format: (gmail_message_id, vendor_name, date, amount_gbp)
INVOICE_EMAILS = [
    ("19d6eb41729806d9", "X (Twitter)", "2026-04-08", 8.00),
    ("19d6da29ebeea4fd", "Anthropic", "2026-04-08", 73.99),
    ("19d58457621e2c9a", "Replit", "2026-04-04", 18.19),
    ("19d4ad077437ef1d", "Google", "2026-04-01", 8.13),
    ("19d082bc7606c65e", "Resend", "2026-03-19", 15.10),
    ("19d07cde29f5eb66", "Railway", "2026-03-19", 1.68),
    ("19cf6e8df7cac1d2", "Excalidraw", "2026-03-16", 5.29),
    ("19cd9019a3fe5666", "Anthropic", "2026-03-10", 15.00),
    ("19ccf087584c266a", "X (Twitter)", "2026-03-08", 8.00),
    ("19cc33637655d226", "Cloudflare", "2026-03-06", 10.68),
    ("19cb677aab613f75", "xAI", "2026-03-04", None),  # no exact GBP match
    ("19caddc4d614dd49", "Cluely Inc", "2026-03-02", 55.82),
    ("19c99f1bb87f8b8c", "Replit", "2026-02-26", 17.80),
]


def run_gws(params_json):
    """Run a gws gmail command and return parsed JSON."""
    result = subprocess.run(
        ["gws", "gmail", "users", "messages", "get", "--params", params_json],
        capture_output=True, text=True,
    )
    lines = [l for l in result.stdout.split("\n") if not l.startswith("Using keyring")]
    return json.loads("\n".join(lines))


def get_attachments(message_id):
    """Get list of (filename, attachment_id) from a Gmail message."""
    msg = run_gws(json.dumps({"userId": "me", "id": message_id}))
    attachments = []

    def walk_parts(parts):
        for part in parts:
            body = part.get("body", {})
            fn = part.get("filename", "")
            if fn and body.get("attachmentId"):
                attachments.append((fn, body["attachmentId"]))
            if part.get("parts"):
                walk_parts(part["parts"])

    walk_parts(msg.get("payload", {}).get("parts", []))
    return attachments


def download_attachment(message_id, attachment_id, filename):
    """Download a Gmail attachment and save to /tmp."""
    result = subprocess.run(
        [
            "gws", "gmail", "users", "messages", "attachments", "get",
            "--params", json.dumps({"userId": "me", "messageId": message_id, "id": attachment_id}),
        ],
        capture_output=True, text=True,
    )
    lines = [l for l in result.stdout.split("\n") if not l.startswith("Using keyring")]
    data = json.loads("\n".join(lines))
    pdf_bytes = base64.urlsafe_b64decode(data["data"] + "==")
    filepath = f"/tmp/{filename}"
    with open(filepath, "wb") as f:
        f.write(pdf_bytes)
    return filepath, len(pdf_bytes)


def refresh_xero_token():
    """Refresh the Xero access token."""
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
    )
    new_tokens = resp.json()
    new_tokens["tenant_id"] = tokens["tenant_id"]
    new_tokens["tenant_name"] = tokens["tenant_name"]
    with open("xero_tokens.json", "w") as f:
        json.dump(new_tokens, f, indent=2)
    return new_tokens


def find_bank_transaction(tokens, contact_name, date, amount):
    """Find a matching bank transaction in Xero."""
    headers = {
        "Authorization": f"Bearer {tokens['access_token']}",
        "Xero-tenant-id": tokens["tenant_id"],
        "Accept": "application/json",
    }
    # Search by contact name
    resp = requests.get(
        f"https://api.xero.com/api.xro/2.0/BankTransactions",
        headers=headers,
        params={"where": f'Contact.Name=="{contact_name}" AND Status=="AUTHORISED"'},
    )
    txns = resp.json().get("BankTransactions", [])
    # Find best match by date and amount
    for t in txns:
        t_date = t.get("DateString", "")[:10]
        t_amount = t.get("Total", 0)
        if t_date == date and (amount is None or abs(t_amount - amount) < 0.01):
            return t["BankTransactionID"]
    # Try just date match
    for t in txns:
        t_date = t.get("DateString", "")[:10]
        if t_date == date:
            return t["BankTransactionID"]
    return None


def upload_to_xero(tokens, txn_id, filepath, filename):
    """Upload a PDF to a Xero bank transaction."""
    headers = {
        "Authorization": f"Bearer {tokens['access_token']}",
        "Xero-tenant-id": tokens["tenant_id"],
        "Content-Type": "application/pdf",
    }
    with open(filepath, "rb") as f:
        resp = requests.put(
            f"https://api.xero.com/api.xro/2.0/BankTransactions/{txn_id}/Attachments/{filename}",
            headers=headers,
            data=f.read(),
        )
    return resp.status_code


def main():
    tokens = refresh_xero_token()
    print("Token refreshed\n")

    for msg_id, vendor, date, amount in INVOICE_EMAILS:
        print(f"--- {vendor} ({date}) ---")

        # Get attachments from email
        attachments = get_attachments(msg_id)
        invoice_pdfs = [(fn, aid) for fn, aid in attachments if fn.lower().endswith(".pdf")]

        if not invoice_pdfs:
            print("  No PDF attachments found, skipping")
            continue

        # Find matching Xero bank transaction
        txn_id = find_bank_transaction(tokens, vendor, date, amount)
        if not txn_id:
            print(f"  No matching Xero transaction found for {vendor} {date} £{amount}")
            continue

        # Download and upload each PDF
        for filename, att_id in invoice_pdfs:
            filepath, size = download_attachment(msg_id, att_id, filename)
            status = upload_to_xero(tokens, txn_id, filepath, filename)
            print(f"  {filename} ({size} bytes) → Xero: {status}")

    print("\nDone!")


if __name__ == "__main__":
    main()
