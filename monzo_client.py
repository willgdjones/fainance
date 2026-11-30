"""Monzo API helpers with automatic token refresh.

Reads/writes monzo_tokens.json (produced by monzo_auth.py).
"""
import os
import json
import time
import requests
from dotenv import load_dotenv

load_dotenv()

TOKEN_FILE = "monzo_tokens.json"


def _load():
    with open(TOKEN_FILE) as f:
        return json.load(f)


def _save(tokens):
    with open(TOKEN_FILE, "w") as f:
        json.dump(tokens, f, indent=2)


def refresh_token():
    tokens = _load()
    resp = requests.post(
        "https://api.monzo.com/oauth2/token",
        data={
            "grant_type": "refresh_token",
            "client_id": os.getenv("MONZO_CLIENT_ID"),
            "client_secret": os.getenv("MONZO_CLIENT_SECRET"),
            "refresh_token": tokens["refresh_token"],
        },
    )
    resp.raise_for_status()
    new_tokens = resp.json()
    new_tokens["obtained_at"] = int(time.time())
    _save(new_tokens)
    return new_tokens


def get_access_token():
    """Return a valid access token, refreshing if near expiry."""
    tokens = _load()
    obtained = tokens.get("obtained_at", 0)
    expires_in = tokens.get("expires_in", 0)
    # refresh if within 60s of expiry, or if we never recorded obtained_at
    if not obtained or time.time() >= obtained + expires_in - 60:
        tokens = refresh_token()
    return tokens["access_token"]


def api_get(path, params=None):
    token = get_access_token()
    resp = requests.get(
        f"https://api.monzo.com{path}",
        headers={"Authorization": f"Bearer {token}"},
        params=params,
    )
    if resp.status_code == 401:
        # token was rejected — force refresh and retry once
        token = refresh_token()["access_token"]
        resp = requests.get(
            f"https://api.monzo.com{path}",
            headers={"Authorization": f"Bearer {token}"},
            params=params,
        )
    resp.raise_for_status()
    return resp.json()


def list_accounts():
    return api_get("/accounts")["accounts"]


def list_transactions(account_id, limit=50, since=None, newest_first=True):
    """List transactions. Monzo returns oldest-first; we reverse by default.

    Note: when newest_first=True and `limit` is set, we fetch without the API
    limit and slice locally so you actually get the most recent N rather than
    the oldest N.
    """
    params = {"account_id": account_id}
    if since:
        params["since"] = since
    if not newest_first and limit:
        params["limit"] = limit
    txns = api_get("/transactions", params=params)["transactions"]
    if newest_first:
        txns = sorted(txns, key=lambda t: t["created"], reverse=True)
        if limit:
            txns = txns[:limit]
    return txns


if __name__ == "__main__":
    accounts = list_accounts()
    for a in accounts:
        print(f"{a['id']}  {a.get('type')}  {a.get('description', '')}")
