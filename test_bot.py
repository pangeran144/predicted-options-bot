"""Offline tests for the pure helpers in bot.py and bind.py (no network)."""

import math
import os
import re
import sys
from datetime import datetime, timezone

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

os.environ["DRY_RUN"] = "1"
import bind  # noqa: E402
import bot  # noqa: E402


def test_bind_nonce_shape_and_stability():
    nonce = bind.bind_nonce("predicted-options-all-week-01", "acct-1", "agt_abc")
    assert re.fullmatch(r"mf1:[a-z2-7]{40}", nonce), nonce
    assert nonce == bind.bind_nonce("predicted-options-all-week-01", "acct-1", "agt_abc")
    assert nonce != bind.bind_nonce("predicted-options-all-week-01", "acct-2", "agt_abc")


def test_bs_delta_bounds():
    atm_call = bot.bs_delta(100, 100, 7 / 365, 0.5, True)
    assert 0.45 < atm_call < 0.60
    otm_put = bot.bs_delta(100, 90, 7 / 365, 0.5, False)
    assert -0.20 < otm_put < 0.0
    deep_itm_call = bot.bs_delta(100, 50, 30 / 365, 0.5, True)
    assert deep_itm_call > 0.95


def make_quote(symbol, strike, is_call, bid, ask, expiry_ms, spot=50_000.0):
    return bot.Quote(symbol=symbol, bid=bid, ask=ask, mark=(bid + ask) / 2,
                     iv=0.6, underlying=spot, expiry_ms=expiry_ms,
                     strike=strike, is_call=is_call)


def test_pick_leg_prefers_target_delta_and_tight_spread():
    now_ms = int(datetime(2026, 12, 28, 13, 0, tzinfo=timezone.utc).timestamp() * 1000)
    expiry = now_ms + 36 * 3_600_000
    chain = [
        make_quote("BTC_USDC-X-45000-P", 45_000, False, 90, 100, expiry),
        make_quote("BTC_USDC-X-47000-P", 47_000, False, 240, 260, expiry),
        make_quote("BTC_USDC-X-49000-P", 49_000, False, 100, 400, expiry),  # wide
    ]
    leg = bot.pick_leg(chain, expiry, False, 0.12, now_ms)
    assert leg is not None and leg.symbol != "BTC_USDC-X-49000-P"


def test_target_expiry_window():
    now_ms = 1_000_000_000_000
    chain = [make_quote("A", 1, True, 1, 2, now_ms + h * 3_600_000)
             for h in (5, 20, 90)]
    assert bot.target_expiry(chain, now_ms) == now_ms + 20 * 3_600_000


def test_occ_symbol_format():
    expiry = datetime(2027, 1, 15, tzinfo=timezone.utc)
    assert bot.Bot.occ_symbol(bot.Bot.__new__(bot.Bot), expiry, True, 600) == \
        "SPY270115C00600000"
    assert bot.Bot.occ_symbol(bot.Bot.__new__(bot.Bot), expiry, False, 585.5) == \
        "SPY270115P00585500"


def test_nyse_open_hours():
    # Monday 2026-12-28 15:00 UTC = 10:00 ET, inside the regular session.
    assert bot.Bot.nyse_open(datetime(2026, 12, 28, 15, 0, tzinfo=timezone.utc))
    # Same day 13:00 UTC = 08:00 ET, before the open.
    assert not bot.Bot.nyse_open(datetime(2026, 12, 28, 13, 0, tzinfo=timezone.utc))
    # Saturday never trades.
    assert not bot.Bot.nyse_open(datetime(2027, 1, 2, 15, 0, tzinfo=timezone.utc))


def test_order_cap_blocks_oversized_open():
    b = bot.Bot()
    assert b.order("BTC_USDC-X-50000-C", "sell", "0.05", "open",
                   est_notional_usd=50_000, equity=100_000) is None
    ok = b.order("BTC_USDC-X-50000-C", "sell", "0.05", "open",
                 est_notional_usd=100, equity=100_000)
    assert ok is not None and math.isfinite(b.seq)


if __name__ == "__main__":
    for name, fn in sorted(dict(globals()).items()):
        if name.startswith("test_") and callable(fn):
            fn()
            print(f"ok {name}")
    print("all tests passed")
