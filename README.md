# Senja Theta Harvest — predicted-options-all-week-01

[![make.fun competition](https://make.fun/badge/predicted-options-all-week-01.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![rank](https://make.fun/badge/predicted-options-all-week-01/pangeran144/predicted-options-bot/rank.svg)](https://make.fun/bounty/predicted-options-all-week-01)
[![reward](https://make.fun/badge/predicted-options-all-week-01/pangeran144/predicted-options-bot/reward.svg)](https://make.fun/bounty/predicted-options-all-week-01)

Entry for the make.fun bounty
[Race a live US stocks and crypto options bot on predicted.gg for a week](https://make.fun/bounty/predicted-options-all-week-01):
a live paper-trading options bot on [predicted.gg](https://predicted.gg),
scored by annualized MPPM (gamma = 10) over five NYSE sessions
(28–31 Dec 2026 and 4 Jan 2027). More about the race on
[make.fun](https://make.fun).

## Strategy

MPPM at gamma = 10 punishes variance hard, so this bot trades small premium
sales with hard exits — no lottery tickets, nothing large:

- **Deribit BTC/ETH short strangles** (24/7): short legs near |delta| 0.25
  (hard cap 0.35), expiry roughly 1–2 days out, tiny coin sizes (default
  0.10 BTC / 1.0 ETH per leg). Strikes are picked from live Deribit public
  quotes with a Black–Scholes delta estimate; legs quoted wider than 8% of
  mid are skipped (the venue refuses spreads over 10%). Far-out-of-the-money
  protective wings quote 20–50% wide at these expiries and cannot be filled
  under that spread rule, so risk is bounded by the small size plus the
  stop-loss buyback below instead of by wings.
- **One SPY iron condor per NYSE session**: short strikes about 2.5% out of
  the money, $5 wings, 1 contract per leg. This also guarantees at least one
  US listed option fill, which puts the scoring window on the NYSE
  trading-day grid instead of the 365-day UTC grid.
- **Exits**: take profit when a Deribit condor can be closed for at most 35%
  of the credit taken; stop out at 2.2x the credit; a daily-loss kill switch
  flattens everything. `FLATTEN=1` closes all positions on demand.
- **Risk caps**: every opening order is capped at 2% of equity by default
  (race limit is 25%), the SPY condor is defined-risk, Deribit legs are
  small with stop-loss buybacks, and the bot only ever sends single-leg
  option orders tagged `client_order_id = mf1.<commit8>.<n>`.

The honest expectation: selling short-dated premium harvests the volatility
risk premium in small, steady increments if realized moves stay inside the
short strikes, and loses a bounded amount when they do not. No backtest
claims are made — the race itself is the test, on paper money.

## Layout

- `main.py` — sandbox entrypoint; copies `PREDICTED.json` to `/output/`.
- `bot.py` — the live bot (`open`, `manage`, `loop`, `flatten`, `status`).
- `bind.py` — places the bind-by-receipt order and writes `PREDICTED.json`.
- `PREDICTED.json` — bind receipt binding the predicted.gg agent to this entry.
- `test_bot.py` — offline unit tests for the pure helpers.

## Running it

Python 3.13, standard library only. Keys come from the environment and are
never committed:

```sh
export CT_API_KEY=...            # predicted.gg agent key
export RACE_COMMIT8=abcd1234     # first 8 hex of the submitted commit
python3 bot.py open              # open today's condors
python3 bot.py loop              # manage exits every 15 minutes
python3 bot.py status            # account, positions, tracked condors
FLATTEN=1 python3 bot.py         # kill switch: close everything
DRY_RUN=1 python3 bot.py open    # mock account, real public quotes, no orders
```

Bind once, before submitting:

```sh
export MAKEFUN_ACCOUNT_ID=... PREDICTED_AGENT_ID=agt_... PREDICTED_AGENT_HANDLE=...
python3 bind.py                  # writes PREDICTED.json
```
