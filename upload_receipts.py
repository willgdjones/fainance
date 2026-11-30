"""Download invoice PDFs from Gmail and upload them to matching Xero bank transactions.

No hardcoded message IDs: the script discovers receipts by searching Gmail for
each configured vendor since SINCE_DATE.

State is persisted in uploaded_receipts.json so re-runs are idempotent.
"""
import json
import subprocess
import base64
import os
import sys
import requests
from datetime import datetime, timezone
from dotenv import load_dotenv

load_dotenv()

# Only look at receipts on or after this date
SINCE_DATE = os.getenv("RECEIPTS_SINCE", "2026/02/01")

# Vendor config: each entry is a Gmail search query + Xero contact name.
# Queries must match emails that carry PDF attachments — HTML-only receipts
# (Lime, Trainline, Veezu, Apple, AWS) need a separate render-to-PDF flow.
VENDORS = [
    ('from:no-reply@excalidraw.com subject:invoice', 'Excalidraw'),
    ('from:invoice+statements@mail.anthropic.com', 'Anthropic'),
    ('from:stripe.com subject:"from Replit"', 'Replit'),
    ('from:stripe.com subject:"from X #"', 'X (Twitter)'),
    ('from:invoice+statements@cluely.com', 'Cluely Inc'),
    ('from:invoice+statements@invoicing.resend.com', 'Resend'),
    ('from:stripe.com subject:"from Railway"', 'Railway'),
    ('from:noreply@x.ai', 'xAI'),
    ('from:notify.cloudflare.com subject:invoice', 'Cloudflare'),
    ('from:payments-noreply@google.com', 'Google'),
]

STATE_FILE = "uploaded_receipts.json"


# ---------- Gmail helpers (via gws CLI) ----------

def run_gws(*args):
    """Run a gws command and return parsed JSON."""
    result = subprocess.run(
        ["gws", *args], capture_output=True, text=True,
    )
    if result.returncode != 0:
        raise RuntimeError(f"gws failed: {result.stderr.strip()}")
    lines = [l for l in result.stdout.split("\n") if not l.startswith("Using keyring")]
    return json.loads("\n".join(lines))


def search_messages(query):
    """List Gmail message IDs matching a query (paginates)."""
    ids = []
    page_token = None
    while True:
        params = {"userId": "me", "q": query, "maxResults": 50}
        if page_token:
            params["pageToken"] = page_token
        data = run_gws("gmail", "users", "messages", "list", "--params", json.dumps(params))
        ids.extend(m["id"] for m in data.get("messages", []))
        page_token = data.get("nextPageToken")
        if not page_token:
            return ids


def get_message(message_id):
    return run_gws(
        "gmail", "users", "messages", "get",
        "--params", json.dumps({"userId": "me", "id": message_id}),
    )


def extract_pdfs(message):
    """Walk MIME parts, return list of (filename, attachment_id) for PDFs."""
    pdfs = []

    def walk(parts):
        for part in parts:
            fn = part.get("filename", "")
            att_id = part.get("body", {}).get("attachmentId")
            if fn.lower().endswith(".pdf") and att_id:
                pdfs.append((fn, att_id))
            if part.get("parts"):
                walk(part["parts"])

    walk(message.get("payload", {}).get("parts", []))
    return pdfs


def download_attachment(message_id, attachment_id, filename):
    data = run_gws(
        "gmail", "users", "messages", "attachments", "get",
        "--params", json.dumps({"userId": "me", "messageId": message_id, "id": attachment_id}),
    )
    pdf_bytes = base64.urlsafe_b64decode(data["data"] + "==")
    filepath = f"/tmp/{filename}"
    with open(filepath, "wb") as f:
        f.write(pdf_bytes)
    return filepath, len(pdf_bytes)


def message_date(message):
    """Return the email's sent date as YYYY-MM-DD (UTC)."""
    ts = int(message["internalDate"]) / 1000
    return datetime.fromtimestamp(ts, tz=timezone.utc).strftime("%Y-%m-%d")


# ---------- Xero helpers ----------

def refresh_xero_token():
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
    resp.raise_for_status()
    new_tokens = resp.json()
    new_tokens["tenant_id"] = tokens["tenant_id"]
    new_tokens["tenant_name"] = tokens["tenant_name"]
    with open("xero_tokens.json", "w") as f:
        json.dump(new_tokens, f, indent=2)
    return new_tokens


def find_bank_transaction(tokens, contact_name, date):
    """Find an AUTHORISED bank transaction matching contact and date."""
    headers = {
        "Authorization": f"Bearer {tokens['access_token']}",
        "Xero-tenant-id": tokens["tenant_id"],
        "Accept": "application/json",
    }
    resp = requests.get(
        "https://api.xero.com/api.xro/2.0/BankTransactions",
        headers=headers,
        params={"where": f'Contact.Name=="{contact_name}" AND Status=="AUTHORISED"'},
    )
    resp.raise_for_status()
    txns = resp.json().get("BankTransactions", [])
    # Exact date match
    for t in txns:
        if t.get("DateString", "")[:10] == date:
            return t["BankTransactionID"], t.get("Total")
    # Fallback: within ±4 days (covers card-auth vs settlement lag)
    target = datetime.strptime(date, "%Y-%m-%d")
    for t in txns:
        t_date = t.get("DateString", "")[:10]
        try:
            diff = abs((datetime.strptime(t_date, "%Y-%m-%d") - target).days)
        except ValueError:
            continue
        if diff <= 4:
            return t["BankTransactionID"], t.get("Total")
    return None, None


def upload_to_xero(tokens, txn_id, filepath, filename):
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


# ---------- State (idempotent re-runs) ----------

def load_state():
    if os.path.exists(STATE_FILE):
        with open(STATE_FILE) as f:
            return json.load(f)
    return {"uploaded": []}


def save_state(state):
    with open(STATE_FILE, "w") as f:
        json.dump(state, f, indent=2)


# ---------- Main ----------

def main():
    tokens = refresh_xero_token()
    state = load_state()
    done = set(state["uploaded"])
    print(f"Token refreshed. Searching since {SINCE_DATE}. "
          f"{len(done)} message(s) already processed.\n")

    for query, contact in VENDORS:
        full_query = f"{query} has:attachment after:{SINCE_DATE}"
        try:
            ids = search_messages(full_query)
        except Exception as e:
            print(f"!! {contact}: gmail search failed: {e}")
            continue

        new_ids = [i for i in ids if i not in done]
        if not new_ids:
            continue
        print(f"--- {contact}: {len(new_ids)} new message(s) ---")

        for msg_id in new_ids:
            msg = get_message(msg_id)
            pdfs = extract_pdfs(msg)
            if not pdfs:
                print(f"  {msg_id}: no PDFs, skipping")
                done.add(msg_id)
                continue

            date = message_date(msg)
            txn_id, total = find_bank_transaction(tokens, contact, date)
            if not txn_id:
                print(f"  {msg_id} ({date}): no Xero match for {contact}")
                continue

            for filename, att_id in pdfs:
                filepath, size = download_attachment(msg_id, att_id, filename)
                status = upload_to_xero(tokens, txn_id, filepath, filename)
                print(f"  {date} £{total} ← {filename} ({size}b) → {status}")

            done.add(msg_id)
            state["uploaded"] = sorted(done)
            save_state(state)

    print("\nDone.")


if __name__ == "__main__":
    main()
