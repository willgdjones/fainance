import os
import json
import webbrowser
import urllib.parse
from flask import Flask, request
import requests
from dotenv import load_dotenv

load_dotenv()

CLIENT_ID = os.getenv("XERO_CLIENT_ID")
CLIENT_SECRET = os.getenv("XERO_CLIENT_SECRET")
REDIRECT_URI = os.getenv("XERO_REDIRECT_URI")
TOKEN_FILE = "xero_tokens.json"

SCOPES = " ".join([
    "openid", "profile", "email", "offline_access",
    "accounting.invoices",
    "accounting.contacts",
    "accounting.banktransactions",
    "accounting.payments",
    "accounting.settings",
    "accounting.attachments",
    # Needed to read the VAT/balance-sheet reports and the director's loan
    # account balance. This app uses Xero's granular scopes: the broad
    # accounting.reports.read and accounting.journals.read are rejected
    # with invalid_scope.
    "accounting.reports.balancesheet.read",
    "accounting.reports.trialbalance.read",
    "accounting.reports.profitandloss.read",
    "accounting.reports.banksummary.read",
    "accounting.reports.taxreports.read",
    "accounting.manualjournals.read",
])

app = Flask(__name__)


@app.route("/callback")
def callback():
    code = request.args.get("code")
    if not code:
        return "Error: no code received", 400

    # Exchange code for tokens
    resp = requests.post(
        "https://identity.xero.com/connect/token",
        data={
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": REDIRECT_URI,
        },
        auth=(CLIENT_ID, CLIENT_SECRET),
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )

    if resp.status_code != 200:
        return f"Token exchange failed: {resp.status_code} {resp.text}", 400

    tokens = resp.json()

    # Get tenant ID (connected org)
    connections = requests.get(
        "https://api.xero.com/connections",
        headers={"Authorization": f"Bearer {tokens['access_token']}"},
    ).json()

    tokens["tenant_id"] = connections[0]["tenantId"] if connections else None
    tokens["tenant_name"] = connections[0].get("tenantName") if connections else None

    with open(TOKEN_FILE, "w") as f:
        json.dump(tokens, f, indent=2)

    print(f"\nConnected to: {tokens['tenant_name']}")
    print(f"Tokens saved to {TOKEN_FILE}")

    # Shutdown after success
    os._exit(0)


if __name__ == "__main__":
    params = urllib.parse.urlencode({
        "response_type": "code",
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "scope": SCOPES,
    })
    auth_url = f"https://login.xero.com/identity/connect/authorize?{params}"

    print(f"Opening browser for Xero login...\n")
    webbrowser.open(auth_url)

    app.run(port=3000)
