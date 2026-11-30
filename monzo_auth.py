"""One-time OAuth flow to capture Monzo access + refresh tokens.

Prerequisite: register a client at https://developers.monzo.com/apps/new
with redirect URI http://localhost:3000/monzo-callback and put these in .env:

    MONZO_CLIENT_ID=...
    MONZO_CLIENT_SECRET=...
    MONZO_REDIRECT_URI=http://localhost:3000/monzo-callback

Then: python monzo_auth.py
After approving in the browser, you must also confirm the login in the Monzo app
within a few minutes, otherwise the token will only return limited data.
"""
import os
import json
import secrets
import webbrowser
import urllib.parse
from flask import Flask, request
import requests
from dotenv import load_dotenv

load_dotenv()

CLIENT_ID = os.getenv("MONZO_CLIENT_ID")
CLIENT_SECRET = os.getenv("MONZO_CLIENT_SECRET")
REDIRECT_URI = os.getenv("MONZO_REDIRECT_URI", "http://localhost:3000/monzo-callback")
TOKEN_FILE = "monzo_tokens.json"

STATE = os.getenv("MONZO_AUTH_STATE") or secrets.token_urlsafe(24)

app = Flask(__name__)


@app.route("/monzo-callback")
def callback():
    if request.args.get("state") != STATE:
        return "State mismatch", 400
    code = request.args.get("code")
    if not code:
        return "Error: no code received", 400

    resp = requests.post(
        "https://api.monzo.com/oauth2/token",
        data={
            "grant_type": "authorization_code",
            "client_id": CLIENT_ID,
            "client_secret": CLIENT_SECRET,
            "redirect_uri": REDIRECT_URI,
            "code": code,
        },
    )

    if resp.status_code != 200:
        return f"Token exchange failed: {resp.status_code} {resp.text}", 400

    tokens = resp.json()
    with open(TOKEN_FILE, "w") as f:
        json.dump(tokens, f, indent=2)

    print(f"\nTokens saved to {TOKEN_FILE}")
    print("IMPORTANT: open the Monzo app and approve 'Allow access to your data'")
    print("within a few minutes, or the token will be limited.")

    os._exit(0)


if __name__ == "__main__":
    if not CLIENT_ID or not CLIENT_SECRET:
        raise SystemExit("Set MONZO_CLIENT_ID and MONZO_CLIENT_SECRET in .env first")

    params = urllib.parse.urlencode({
        "client_id": CLIENT_ID,
        "redirect_uri": REDIRECT_URI,
        "response_type": "code",
        "state": STATE,
    })
    auth_url = f"https://auth.monzo.com/?{params}"

    print("Opening browser for Monzo login...")
    print(auth_url, flush=True)
    webbrowser.open(auth_url)

    app.run(port=3000)
