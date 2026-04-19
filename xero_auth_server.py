"""Minimal auth callback server - run this, then open the auth URL in browser."""
import os
import json
import requests
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlparse, parse_qs
from dotenv import load_dotenv

load_dotenv()

CLIENT_ID = os.getenv("XERO_CLIENT_ID")
CLIENT_SECRET = os.getenv("XERO_CLIENT_SECRET")
REDIRECT_URI = os.getenv("XERO_REDIRECT_URI")


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed = urlparse(self.path)
        if parsed.path != "/callback":
            self.send_response(404)
            self.end_headers()
            return

        params = parse_qs(parsed.query)
        code = params.get("code", [None])[0]
        if not code:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(b"No code received")
            return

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
            self.send_response(400)
            self.end_headers()
            self.wfile.write(f"Token exchange failed: {resp.text}".encode())
            print(f"FAILED: {resp.text}")
            return

        tokens = resp.json()

        # Get tenant
        connections = requests.get(
            "https://api.xero.com/connections",
            headers={"Authorization": f"Bearer {tokens['access_token']}"},
        ).json()

        tokens["tenant_id"] = connections[0]["tenantId"] if connections else None
        tokens["tenant_name"] = connections[0].get("tenantName") if connections else None

        with open("xero_tokens.json", "w") as f:
            json.dump(tokens, f, indent=2)

        self.send_response(200)
        self.end_headers()
        self.wfile.write(f"Connected to: {tokens['tenant_name']}! You can close this tab.".encode())
        print(f"\nSUCCESS - Connected to: {tokens['tenant_name']}")
        print("Tokens saved to xero_tokens.json")


if __name__ == "__main__":
    server = HTTPServer(("127.0.0.1", 3000), Handler)
    print("Listening on http://localhost:3000 - waiting for callback...")
    server.handle_request()  # Handle exactly one request then exit
