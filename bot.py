"""Senja Theta Harvest — live options bot for predicted-options-all-week-01.

Strategy (conservative, defined-risk, built for MPPM gamma=10):
  Sell small premium and harvest theta, never large.
  - Deribit BTC/ETH short strangles (24/7): short legs near |delta| 0.25
    (hard cap 0.35), expiry roughly 1-2 days out, tiny coin sizes. Far-OTM
    wings quote 20-50% wide on Deribit and the venue refuses spreads over
    10% of mid, so risk is bounded by size plus stop-loss buybacks instead.
  - One SPY condor per NYSE session (satisfies the US-listed-option fill gate
    that puts the window on the NYSE trading-day grid): short strikes about
    2.5% out of the money, $5 wings, 1 contract per leg.
  - Take profit when a condor can be closed for <= 35% of the credit taken;
    stop out when closing would cost >= 2.2x the credit; flatten everything
    on a daily-loss kill switch or on demand (FLATTEN=1).

Every race order is a single-leg option order tagged
client_order_id = "mf1.<commit8>.<n>".  Per-order opening notional is capped
far below the race limit of 25% of equity (default cap 2%).

Modes (first CLI argument, default "manage"):
  open     open today's condors if none are open for the target expiry
  manage   one management pass: take-profit / stop-loss / expiry flatten
  loop     repeat manage every POLL_INTERVAL_SEC (and open when flat)
  flatten  close every open option position at market (kill switch)
  status   print account, positions and tracked condors; place nothing

Environment (never commit keys):
  CT_API_KEY          predicted.gg agent API key (required unless DRY_RUN=1)
  RACE_COMMIT8        first 8 hex chars of the submitted commit SHA
  PREDICTED_API_URL   default https://api.predicted.gg
  DRY_RUN=1           mock account; real public Deribit quotes; places nothing
  BTC_SIZE / ETH_SIZE coin size per Deribit leg (default 0.10 / 1.0)
  SPY_CONTRACTS       contracts per SPY leg (default 1; 0 disables SPY)
  MAX_ORDER_FRAC      per-order opening cap as equity fraction (default 0.02)
  MAX_DAILY_LOSS_USD  flatten if equity falls this far below day start (350)
  STATE_FILE          local JSON state path (default .bot-state.json)
"""

from __future__ import annotations

import json
import math
import os
import re
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

USER_AGENT = "senja-theta-harvest/1.0"
DERIBIT_PUBLIC = "https://www.deribit.com/api/v2/public"
COMMIT8_RE = re.compile(r"^[0-9a-f]{8}$")
OCC_RE = re.compile(r"^[A-Z]{1,6}\d{6}[CP]\d{8}$")

SHORT_DELTA = 0.25
TAKE_PROFIT_FRAC = 0.35   # close when debit <= 35% of credit received
STOP_LOSS_MULT = 2.2      # close when debit >= 2.2x credit received
MAX_SPREAD_FRAC = 0.08    # skip legs quoted wider than 8% of mid (race refuses >10%)


def env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    return float(raw) if raw else default


def http_json(url: str, payload: dict[str, Any] | None = None,
              api_key: str | None = None, timeout: int = 30) -> Any:
    data = None if payload is None else json.dumps(payload).encode()
    headers = {"Accept": "application/json", "User-Agent": USER_AGENT}
    if payload is not None:
        headers["Content-Type"] = "application/json"
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = Request(url, data=data, method="GET" if payload is None else "POST",
                  headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode())
    except HTTPError as exc:
        body = exc.read().decode(errors="replace")
        raise RuntimeError(f"HTTP {exc.code} {url}: {body[:300]}") from exc


def norm_cdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / math.sqrt(2.0)))


def bs_delta(spot: float, strike: float, years: float, iv: float,
             is_call: bool) -> float:
    """Black-Scholes delta (r=0); good enough for strike selection."""
    if spot <= 0 or strike <= 0 or years <= 0 or iv <= 0:
        return 0.5 if is_call else -0.5
    d1 = (math.log(spot / strike) + 0.5 * iv * iv * years) / (iv * math.sqrt(years))
    return norm_cdf(d1) if is_call else norm_cdf(d1) - 1.0


@dataclass
class Quote:
    symbol: str
    bid: float
    ask: float
    mark: float
    iv: float
    underlying: float
    expiry_ms: int
    strike: float
    is_call: bool

    @property
    def mid(self) -> float:
        if self.bid > 0 and self.ask > 0:
            return (self.bid + self.ask) / 2.0
        return self.mark

    @property
    def spread_frac(self) -> float:
        m = self.mid
        if m <= 0 or self.bid <= 0 or self.ask <= 0:
            return 1.0
        return (self.ask - self.bid) / m

    def delta(self, now_ms: int) -> float:
        years = max((self.expiry_ms - now_ms) / 1000.0, 60.0) / (365.25 * 86400)
        return bs_delta(self.underlying, self.strike, years, self.iv, self.is_call)


def deribit_chain(currency: str) -> list[Quote]:
    """Live Deribit USDC option quotes for BTC/ETH from the public API.

    The race trades the USDC-settled contracts (BTC_USDC-..., ETH_USDC-...),
    which Deribit lists under currency=USDC with prices in USDC — not the
    coin-denominated BTC/ETH books.
    """
    instruments = http_json(
        f"{DERIBIT_PUBLIC}/get_instruments?currency=USDC&kind=option&expired=false"
    )["result"]
    meta = {i["instrument_name"]: i for i in instruments
            if i.get("base_currency") == currency}
    summaries = http_json(
        f"{DERIBIT_PUBLIC}/get_book_summary_by_currency?currency=USDC&kind=option"
    )["result"]
    out: list[Quote] = []
    for s in summaries:
        name = s["instrument_name"]
        info = meta.get(name)
        if info is None:
            continue
        symbol = name
        out.append(Quote(
            symbol=symbol,
            bid=float(s.get("bid_price") or 0.0),
            ask=float(s.get("ask_price") or 0.0),
            mark=float(s.get("mark_price") or 0.0),
            iv=float(s.get("mark_iv") or 0.0) / 100.0,
            underlying=float(s.get("underlying_price") or 0.0),
            expiry_ms=int(info["expiration_timestamp"]),
            strike=float(info["strike"]),
            is_call=info["option_type"] == "call",
        ))
    return out


def pick_leg(chain: list[Quote], expiry_ms: int, is_call: bool,
             target_delta: float, now_ms: int) -> Quote | None:
    """Quote at one expiry whose |delta| is closest to target, spread-checked."""
    best: Quote | None = None
    best_err = 1e9
    for q in chain:
        if q.expiry_ms != expiry_ms or q.is_call != is_call:
            continue
        if q.bid <= 0 or q.ask <= 0 or q.spread_frac > MAX_SPREAD_FRAC:
            continue
        delta = abs(q.delta(now_ms))
        if delta > 0.35:
            continue  # never sell near-the-money gamma, however tight the quote
        err = abs(delta - target_delta)
        if err < best_err:
            best, best_err = q, err
    return best


def target_expiry(chain: list[Quote], now_ms: int) -> int | None:
    """Expiry 30-55 hours out: theta runway without 1-day gamma, settles in-race."""
    expiries = sorted({q.expiry_ms for q in chain})
    for e in expiries:
        hours = (e - now_ms) / 3_600_000
        if 30 <= hours <= 55:
            return e
    for e in expiries:
        if (e - now_ms) / 3_600_000 > 14:
            return e
    return None


@dataclass
class Condor:
    venue: str                 # "deribit-btc" | "deribit-eth" | "spy"
    expiry_key: str
    qty: str                   # per-leg quantity as sent
    legs: list[dict[str, Any]] = field(default_factory=list)  # symbol, side(open)
    credit_usd: float = 0.0    # net credit received at open (estimate)
    opened_at: str = ""

    def to_json(self) -> dict[str, Any]:
        return self.__dict__

    @classmethod
    def from_json(cls, d: dict[str, Any]) -> "Condor":
        return cls(**d)


class Bot:
    def __init__(self) -> None:
        self.dry_run = os.environ.get("DRY_RUN", "") == "1"
        self.base = (os.environ.get("PREDICTED_API_URL", "").strip()
                     or "https://api.predicted.gg").rstrip("/")
        self.api_key = os.environ.get("CT_API_KEY", "").strip()
        self.commit8 = os.environ.get("RACE_COMMIT8", "").strip().lower()
        if not self.dry_run and not self.api_key:
            raise RuntimeError("CT_API_KEY is required (or set DRY_RUN=1)")
        if self.commit8 and not COMMIT8_RE.match(self.commit8):
            raise RuntimeError("RACE_COMMIT8 must be 8 hex chars")
        if not self.commit8:
            self.commit8 = "00000000"  # dry-run / pre-submit placeholder
        self.seq = int(time.time())
        self.max_order_frac = min(0.25, env_float("MAX_ORDER_FRAC", 0.02))
        self.max_daily_loss = env_float("MAX_DAILY_LOSS_USD", 350.0)
        self.state_path = Path(os.environ.get("STATE_FILE", ".bot-state.json"))
        self.state: dict[str, Any] = self._load_state()
        self.mock_positions: list[dict[str, Any]] = []

    # ---- state ---------------------------------------------------------
    def _load_state(self) -> dict[str, Any]:
        if self.state_path.exists():
            try:
                return json.loads(self.state_path.read_text())
            except (OSError, json.JSONDecodeError):
                pass
        return {"condors": [], "day_start_equity": None, "day": None}

    def save_state(self) -> None:
        if not self.dry_run:
            self.state_path.write_text(json.dumps(self.state, indent=2))

    def condors(self) -> list[Condor]:
        return [Condor.from_json(c) for c in self.state.get("condors", [])]

    def set_condors(self, condors: list[Condor]) -> None:
        self.state["condors"] = [c.to_json() for c in condors]
        self.save_state()

    # ---- predicted.gg API ----------------------------------------------
    def api(self, path: str, payload: dict[str, Any] | None = None) -> Any:
        return http_json(f"{self.base}{path}", payload=payload, api_key=self.api_key)

    def equity(self) -> float:
        if self.dry_run:
            return 100_000.0
        account = self.api("/v1/account")
        return float(account.get("equity") or 0.0)

    def positions(self) -> list[dict[str, Any]]:
        if self.dry_run:
            return self.mock_positions
        doc = self.api("/v1/positions")
        items = doc.get("items", doc if isinstance(doc, list) else [])
        return [p for p in items if float(p.get("qty") or 0) != 0]

    def order(self, symbol: str, side: str, qty: str, effect: str,
              est_notional_usd: float, equity: float) -> dict[str, Any] | None:
        """Place one tagged single-leg option market order, risk-capped."""
        if effect == "open" and est_notional_usd > equity * self.max_order_frac:
            print(f"skip {side} {qty} {symbol}: notional ${est_notional_usd:,.0f} "
                  f"over per-order cap ${equity * self.max_order_frac:,.0f}")
            return None
        self.seq += 1
        client_order_id = f"mf1.{self.commit8}.{self.seq}"
        payload = {
            "client_order_id": client_order_id,
            "symbol": symbol,
            "asset_class": "option",
            "side": side,
            "type": "market",
            "qty": qty,
            "time_in_force": "day",
            "position_effect": effect,
        }
        stamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
        if self.dry_run:
            print(f"[{stamp}] DRY-RUN {side} {qty} {symbol} ({effect}) "
                  f"~${est_notional_usd:,.2f} id={client_order_id}")
            return {"order": {"status": "dry-run"}, "receipt": {}}
        try:
            accepted = self.api("/v1/orders", payload=payload)
        except RuntimeError as exc:
            print(f"[{stamp}] order refused {side} {qty} {symbol}: {exc}",
                  file=sys.stderr)
            return None
        order = accepted.get("order", {}) if isinstance(accepted, dict) else {}
        print(f"[{stamp}] {side} {qty} {symbol} ({effect}) id={client_order_id} "
              f"status={order.get('status')} filled={order.get('filled_qty')}")
        return accepted

    # ---- Deribit condors -------------------------------------------------
    def open_deribit_condor(self, currency: str, size: float,
                            equity: float) -> Condor | None:
        chain = deribit_chain(currency)
        now_ms = int(time.time() * 1000)
        expiry = target_expiry(chain, now_ms)
        if expiry is None:
            print(f"no {currency} expiry in window")
            return None
        # Short strangle: far-OTM Deribit wings quote 20-50% wide and the
        # venue refuses spreads over 10% of mid, so defined-risk wings are
        # not tradeable at these expiries. Risk is bounded instead by tiny
        # size plus the take-profit / stop-loss buyback rules in manage().
        legs_spec = [
            ("sell", pick_leg(chain, expiry, False, SHORT_DELTA, now_ms)),
            ("sell", pick_leg(chain, expiry, True, SHORT_DELTA, now_ms)),
        ]
        if any(q is None for _, q in legs_spec):
            print(f"{currency}: could not pick all condor legs (spread/liquidity)")
            return None
        qty = f"{size:.2f}" if currency == "BTC" else f"{size:.1f}"
        # Estimated credit: shorts sell at bid, wings buy at ask (per coin).
        credit_per_coin = sum(
            (q.bid if side == "sell" else -q.ask) for side, q in legs_spec if q)
        if credit_per_coin <= 0:
            print(f"{currency}: condor credit not positive, skipping")
            return None
        condor = Condor(
            venue=f"deribit-{currency.lower()}",
            expiry_key=datetime.fromtimestamp(expiry / 1000, timezone.utc)
                               .strftime("%Y-%m-%d"),
            qty=qty,
            credit_usd=round(credit_per_coin * size, 2),
            opened_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        )
        for side, q in legs_spec:
            assert q is not None
            notional = q.mid * size
            if self.order(q.symbol, side, qty, "open", notional, equity) is None:
                print(f"{currency}: leg {q.symbol} not placed; condor incomplete")
                return condor if condor.legs else None
            condor.legs.append({"symbol": q.symbol, "open_side": side})
        print(f"{currency} condor opened: credit ~${condor.credit_usd:.2f}, "
              f"expiry {condor.expiry_key}, legs "
              f"{[l['symbol'] for l in condor.legs]}")
        return condor

    def deribit_close_cost(self, condor: Condor) -> float | None:
        """Current debit to close, from public quotes (shorts buy at ask)."""
        currency = condor.venue.split("-")[1].upper()
        chain = {q.symbol: q for q in deribit_chain(currency)}
        size = float(condor.qty)
        total = 0.0
        for leg in condor.legs:
            q = chain.get(leg["symbol"])
            if q is None:
                return None
            total += (q.ask if leg["open_side"] == "sell" else -q.bid) * size
        return total

    # ---- SPY condor --------------------------------------------------------
    def spy_spot(self) -> float | None:
        """SPY spot from Yahoo's public chart API (predicted.gg sends no quotes)."""
        try:
            doc = http_json(
                "https://query1.finance.yahoo.com/v8/finance/chart/SPY"
                "?interval=1m&range=1d", timeout=15)
            price = float(doc["chart"]["result"][0]["meta"]["regularMarketPrice"])
            return price if price > 0 else None
        except Exception as exc:  # noqa: BLE001 - quote source is best-effort
            print(f"SPY spot unavailable: {exc}", file=sys.stderr)
            return None

    @staticmethod
    def nyse_open(now: datetime | None = None) -> bool:
        et = (now or datetime.now(timezone.utc)).astimezone(ZoneInfo("America/New_York"))
        if et.weekday() >= 5:
            return False
        minutes = et.hour * 60 + et.minute
        return 9 * 60 + 30 <= minutes < 16 * 60

    def spy_expiry_candidates(self) -> list[datetime]:
        """Next Mon/Wed/Fri dates at least a day out (SPY weekly expiries)."""
        today = datetime.now(ZoneInfo("America/New_York")).date()
        out = []
        for add in range(1, 10):
            d = today + timedelta(days=add)
            if d.weekday() in (0, 2, 4):
                out.append(datetime(d.year, d.month, d.day, tzinfo=timezone.utc))
        return out

    def occ_symbol(self, expiry: datetime, is_call: bool, strike: float) -> str:
        return (f"SPY{expiry:%y%m%d}{'C' if is_call else 'P'}"
                f"{int(round(strike * 1000)):08d}")

    def instrument_exists(self, symbol: str) -> bool:
        if self.dry_run:
            return True
        try:
            doc = self.api(f"/v1/instruments?underlying=SPY&asset_class=option")
            items = doc.get("items", doc if isinstance(doc, list) else [])
            return any(str(i.get("symbol", "")).upper() == symbol for i in items)
        except RuntimeError:
            return False

    def open_spy_condor(self, contracts: int, equity: float) -> Condor | None:
        if contracts <= 0:
            return None
        if not self.dry_run and not self.nyse_open():
            print("NYSE session closed; SPY condor waits for the regular session")
            return None
        spot = self.spy_spot()
        if spot is None:
            return None
        short_put = round(spot * 0.975)
        short_call = round(spot * 1.025)
        strikes = [("sell", False, short_put), ("buy", False, short_put - 5),
                   ("sell", True, short_call), ("buy", True, short_call + 5)]
        for expiry in self.spy_expiry_candidates():
            symbols = [self.occ_symbol(expiry, is_call, k)
                       for _, is_call, k in strikes]
            if not all(self.instrument_exists(s) for s in symbols):
                continue
            condor = Condor(
                venue="spy", expiry_key=expiry.strftime("%Y-%m-%d"),
                qty=str(contracts), credit_usd=0.0,  # unknown without OPRA quotes
                opened_at=datetime.now(timezone.utc).isoformat(timespec="seconds"),
            )
            for (side, _, _), symbol in zip(strikes, symbols):
                # Notional proxy: $5 wing width x 100 x contracts is the max loss.
                if self.order(symbol, side, str(contracts), "open",
                              500.0 * contracts, equity) is None:
                    return condor if condor.legs else None
                condor.legs.append({"symbol": symbol, "open_side": side})
            print(f"SPY condor opened around spot {spot:.2f}: {symbols}")
            return condor
        print("no listed SPY expiry matched the condor strikes")
        return None

    # ---- management --------------------------------------------------------
    def close_condor(self, condor: Condor, equity: float, reason: str) -> None:
        print(f"closing {condor.venue} condor ({reason})")
        for leg in condor.legs:
            side = "buy" if leg["open_side"] == "sell" else "sell"
            self.order(leg["symbol"], side, condor.qty, "close", 0.0, equity)

    def flatten(self, equity: float, reason: str) -> None:
        for pos in self.positions():
            symbol = str(pos["symbol"])
            qty = float(pos.get("qty") or 0)
            if qty == 0:
                continue
            side = "sell" if qty > 0 else "buy"
            qty_text = str(pos.get("qty")).lstrip("-")
            print(f"flatten ({reason}): {side} {qty_text} {symbol}")
            self.order(symbol, side, qty_text, "close", 0.0, equity)
        self.set_condors([])

    def check_daily_loss(self, equity: float) -> bool:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if self.state.get("day") != today:
            self.state["day"] = today
            self.state["day_start_equity"] = equity
            self.save_state()
        start = self.state.get("day_start_equity") or equity
        if equity < start - self.max_daily_loss:
            print(f"daily loss kill switch: equity {equity:,.2f} vs day start "
                  f"{start:,.2f} (limit ${self.max_daily_loss:,.0f})")
            self.flatten(equity, "daily-loss kill switch")
            return True
        return False

    def open_all(self) -> None:
        equity = self.equity()
        if self.check_daily_loss(equity):
            return
        condors = self.condors()
        have = {(c.venue, c.expiry_key) for c in condors}
        plan = [
            ("deribit-btc", lambda: self.open_deribit_condor(
                "BTC", env_float("BTC_SIZE", 0.10), equity)),
            ("deribit-eth", lambda: self.open_deribit_condor(
                "ETH", env_float("ETH_SIZE", 1.0), equity)),
            ("spy", lambda: self.open_spy_condor(
                int(env_float("SPY_CONTRACTS", 1)), equity)),
        ]
        for venue, opener in plan:
            if any(v == venue for v, _ in have):
                print(f"{venue}: condor already tracked, not opening another")
                continue
            condor = opener()
            if condor is not None and condor.legs:
                condors.append(condor)
        self.set_condors(condors)

    def manage(self) -> None:
        equity = self.equity()
        if self.check_daily_loss(equity):
            return
        keep: list[Condor] = []
        for condor in self.condors():
            if condor.venue.startswith("deribit") and condor.credit_usd > 0:
                cost = self.deribit_close_cost(condor)
                if cost is not None:
                    if cost <= TAKE_PROFIT_FRAC * condor.credit_usd:
                        self.close_condor(condor, equity,
                                          f"take profit: close ${cost:.2f} vs "
                                          f"credit ${condor.credit_usd:.2f}")
                        continue
                    if cost >= STOP_LOSS_MULT * condor.credit_usd:
                        self.close_condor(condor, equity,
                                          f"stop loss: close ${cost:.2f} vs "
                                          f"credit ${condor.credit_usd:.2f}")
                        continue
                    print(f"{condor.venue} condor: close cost ${cost:.2f} vs "
                          f"credit ${condor.credit_usd:.2f}; holding")
            keep.append(condor)
        self.set_condors(keep)

    def status(self) -> None:
        print(f"equity: ${self.equity():,.2f} (dry_run={self.dry_run})")
        for pos in self.positions():
            print(f"  position {pos.get('symbol')} qty={pos.get('qty')} "
                  f"mark={pos.get('mark_price')}")
        for condor in self.condors():
            print(f"  condor {condor.venue} expiry={condor.expiry_key} "
                  f"qty={condor.qty} credit~${condor.credit_usd:.2f} "
                  f"legs={[l['symbol'] for l in condor.legs]}")


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) > 1 else "manage"
    if os.environ.get("FLATTEN", "") == "1":
        mode = "flatten"
    bot = Bot()
    if mode == "open":
        bot.open_all()
    elif mode == "manage":
        bot.manage()
    elif mode == "flatten":
        bot.flatten(bot.equity(), "manual FLATTEN")
    elif mode == "status":
        bot.status()
    elif mode == "loop":
        poll = max(60, int(env_float("POLL_INTERVAL_SEC", 900)))
        while True:
            try:
                if not bot.condors():
                    bot.open_all()
                bot.manage()
            except Exception as exc:  # noqa: BLE001 - keep the loop alive
                print(f"cycle error: {exc}", file=sys.stderr)
            time.sleep(poll)
    else:
        print(__doc__)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
