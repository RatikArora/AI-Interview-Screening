#!/usr/bin/env python3
"""Verify provider credentials and model availability.

Reads .env from the repo root. Model listing is free; the --generate flag adds
one ~5-token completion per provider to confirm inference access actually works.

    python3 scripts/check_providers.py [--generate]
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

ENV_PATH = Path(__file__).resolve().parent.parent / ".env"


def load_env() -> None:
    if not ENV_PATH.exists():
        sys.exit(f"missing {ENV_PATH}")
    for line in ENV_PATH.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        os.environ.setdefault(key.strip(), value.strip())


def request(url: str, headers: dict[str, str], payload: dict | None = None) -> tuple[int, dict]:
    data = json.dumps(payload).encode() if payload is not None else None
    if data:
        headers = {**headers, "Content-Type": "application/json"}
    req = urllib.request.Request(url, data=data, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            return resp.status, json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        body = exc.read().decode(errors="replace")
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, {"raw": body[:500]}
    except Exception as exc:  # noqa: BLE001 - surface any transport failure
        return 0, {"transport_error": repr(exc)}


def check_openai(generate: bool) -> bool:
    key = os.environ.get("OPENAI_API_KEY", "")
    print("\n=== OpenAI ===")
    if not key:
        print("  no OPENAI_API_KEY")
        return False

    status, body = request(
        "https://api.openai.com/v1/models", {"Authorization": f"Bearer {key}"}
    )
    print(f"  GET /v1/models -> HTTP {status}")
    if status != 200:
        print(f"  {json.dumps(body)[:400]}")
        return False

    ids = sorted(m["id"] for m in body.get("data", []))
    print(f"  models visible: {len(ids)}")
    for label, needle in (
        ("realtime", lambda i: "realtime" in i),
        ("gpt-5*", lambda i: i.startswith("gpt-5")),
        ("transcription", lambda i: "transcribe" in i or "whisper" in i),
    ):
        matched = [i for i in ids if needle(i)]
        print(f"  {label:14s}: {matched or 'NONE'}")

    if not generate:
        return True

    status, body = request(
        "https://api.openai.com/v1/responses",
        {"Authorization": f"Bearer {key}"},
        {"model": "gpt-4o-mini", "input": "Reply with the single word: ok", "max_output_tokens": 16},
    )
    print(f"  POST /v1/responses -> HTTP {status}")
    if status == 200:
        usage = body.get("usage", {})
        print(f"  tokens in/out: {usage.get('input_tokens')}/{usage.get('output_tokens')}")
    else:
        print(f"  {json.dumps(body)[:400]}")
    return status == 200


def check_anthropic(generate: bool) -> bool:
    key = os.environ.get("ANTHROPIC_API_KEY", "")
    print("\n=== Anthropic ===")
    if not key:
        print("  no ANTHROPIC_API_KEY")
        return False

    headers = {"x-api-key": key, "anthropic-version": "2023-06-01"}
    status, body = request("https://api.anthropic.com/v1/models?limit=100", headers)
    print(f"  GET /v1/models -> HTTP {status}")
    if status != 200:
        print(f"  {json.dumps(body)[:400]}")
        return False

    models = [m["id"] for m in body.get("data", [])]
    print(f"  models visible: {len(models)}")
    for model_id in models:
        print(f"    {model_id}")

    if not generate:
        return True

    target = next((m for m in models if "sonnet" in m), models[0] if models else None)
    if not target:
        return False
    status, body = request(
        "https://api.anthropic.com/v1/messages",
        headers,
        {
            "model": target,
            "max_tokens": 8,
            "messages": [{"role": "user", "content": "Reply with the single word: ok"}],
        },
    )
    print(f"  POST /v1/messages ({target}) -> HTTP {status}")
    if status == 200:
        usage = body.get("usage", {})
        print(f"  tokens in/out: {usage.get('input_tokens')}/{usage.get('output_tokens')}")
    else:
        print(f"  {json.dumps(body)[:400]}")
    return status == 200


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


def livekit_token(api_key: str, api_secret: str, ttl: int = 600) -> str:
    """Minimal HS256 JWT with room-admin grants, so this script stays dependency-free."""
    now = int(time.time())
    header = _b64(json.dumps({"alg": "HS256", "typ": "JWT"}, separators=(",", ":")).encode())
    claims = _b64(
        json.dumps(
            {
                "iss": api_key,
                "sub": api_key,
                "nbf": now - 5,
                "exp": now + ttl,
                "video": {"roomList": True, "roomCreate": True},
            },
            separators=(",", ":"),
        ).encode()
    )
    signing_input = f"{header}.{claims}".encode()
    signature = hmac.new(api_secret.encode(), signing_input, hashlib.sha256).digest()
    return f"{header}.{claims}.{_b64(signature)}"


def check_livekit() -> bool:
    url = os.environ.get("LIVEKIT_URL", "")
    api_key = os.environ.get("LIVEKIT_API_KEY", "")
    api_secret = os.environ.get("LIVEKIT_API_SECRET", "")
    print("\n=== LiveKit ===")
    if not (url and api_key and api_secret):
        print("  credentials incomplete")
        return False

    host = url.replace("wss://", "https://").replace("ws://", "http://").rstrip("/")
    print(f"  host: {host}")
    token = livekit_token(api_key, api_secret)
    status, body = request(
        f"{host}/twirp/livekit.RoomService/ListRooms",
        {"Authorization": f"Bearer {token}"},
        {},
    )
    print(f"  RoomService/ListRooms -> HTTP {status}")
    if status == 200:
        print(f"  active rooms: {len(body.get('rooms', []))}")
        return True
    print(f"  {json.dumps(body)[:400]}")
    return False


def main() -> int:
    generate = "--generate" in sys.argv
    load_env()
    results = {
        "openai": check_openai(generate),
        "anthropic": check_anthropic(generate),
        "livekit": check_livekit(),
    }
    print("\n" + "  ".join(f"{k}={'OK' if v else 'FAIL'}" for k, v in results.items()))
    return 0 if all(results.values()) else 1


if __name__ == "__main__":
    raise SystemExit(main())
