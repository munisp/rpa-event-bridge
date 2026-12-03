"""Dependency-free HTTP helper for OpenRPA Python script activities."""
import json
import os
import urllib.request


def call(path, method="GET", payload=None, idempotency_key=None):
    base_url = os.environ["LEGACY_BRIDGE_URL"].rstrip("/")
    api_key = os.environ["BRIDGE_API_KEY"]
    body = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {
        "X-API-Key": api_key,
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    if idempotency_key:
        headers["Idempotency-Key"] = str(idempotency_key)
    request = urllib.request.Request(
        base_url + path, data=body, method=method, headers=headers
    )
    with urllib.request.urlopen(request, timeout=60) as response:
        raw = response.read().decode("utf-8")
    return json.loads(raw) if raw else {}
