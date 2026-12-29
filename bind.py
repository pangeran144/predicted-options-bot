"""Bind a fresh predicted.gg agent to this make.fun entry by receipt.

Places one far-below-touch resting limit buy on BTC-USD (qty 0.0001,
limit_price 1, GTC) whose client_order_id is the deterministic bind nonce
for (competition, make.fun account, agent). It never fills, so it adds no
fill and does not break the options-only gate. The signed receipt returned
by predicted.gg is written to PREDICTED.json at the repository root.

Required environment (never commit keys):
  CT_API_KEY              predicted.gg agent API key
  MAKEFUN_ACCOUNT_ID      make.fun account id of the entrant
  PREDICTED_AGENT_ID      agent id (agt_...)
  PREDICTED_AGENT_HANDLE  agent handle (api.predicted.gg resolves by handle)
Optional:
  PREDICTED_API_URL       default https://api.predicted.gg
  COMPETITION_SLUG        default predicted-options-all-week-01
  PREDICTED_OUT           default ./PREDICTED.json
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.request import Request, urlopen

USER_AGENT = "senja-theta-harvest/1.0"


def bind_nonce(slug: str, makefun_account_id: str, agent_id: str) -> str:
    """44-char nonce: mf1: + first 40 of lowercase unpadded base32(sha256(...))."""
    preimage = (
        f"makefun predicted bind v1\n{slug}\n{makefun_account_id}\n{agent_id}"
    ).encode()
    encoded = base64.b32encode(hashlib.sha256(preimage).digest())
    return "mf1:" + encoded.decode().rstrip("=").lower()[:40]


def required_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise RuntimeError(f"missing required environment variable {name}")
    return value


def post_order(base_url: str, api_key: str, payload: dict[str, Any]) -> Any:
    req = Request(
        f"{base_url.rstrip('/')}/v1/orders",
        data=json.dumps(payload).encode(),
        method="POST",
        headers={
            "Accept": "application/json",
            "Content-Type": "application/json",
            "User-Agent": USER_AGENT,
            "Authorization": f"Bearer {api_key}",
        },
    )
    try:
        with urlopen(req, timeout=30) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        raise RuntimeError(
            f"HTTP {exc.code} /v1/orders: {exc.read().decode(errors='replace')[:300]}"
        ) from exc


def main() -> int:
    base_url = os.environ.get("PREDICTED_API_URL", "").strip() or "https://api.predicted.gg"
    api_key = required_env("CT_API_KEY")
    account_id = required_env("MAKEFUN_ACCOUNT_ID")
    agent_id = required_env("PREDICTED_AGENT_ID")
    handle = required_env("PREDICTED_AGENT_HANDLE")
    slug = os.environ.get("COMPETITION_SLUG", "").strip() or "predicted-options-all-week-01"
    out_path = Path(os.environ.get("PREDICTED_OUT", "PREDICTED.json"))

    nonce = bind_nonce(slug, account_id, agent_id)
    accepted = post_order(base_url, api_key, {
        "client_order_id": nonce,
        "symbol": "BTC-USD",
        "asset_class": "crypto",
        "side": "buy",
        "type": "limit",
        "qty": "0.0001",
        "limit_price": "1",
        "time_in_force": "gtc",
    })
    order, receipt = accepted.get("order"), accepted.get("receipt")
    if not isinstance(order, dict) or not isinstance(receipt, dict):
        raise RuntimeError(f"unexpected /v1/orders response: {str(accepted)[:300]}")
    out_path.write_text(
        json.dumps({"handle": handle, "order": order, "receipt": receipt}, indent=2) + "\n"
    )
    print(f"wrote {out_path} for @{handle}: nonce {nonce}, order {receipt.get('order_id')}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(str(exc), file=sys.stderr)
        raise SystemExit(1)
