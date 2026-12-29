# AGENT.md — Senja Theta Harvest

Entry for make.fun `predicted-options-all-week-01` (predicted.gg live paper
options race, MPPM gamma=10 over five NYSE sessions).

- `main.py` is the offline sandbox entrypoint: it only copies
  `PREDICTED.json` to `/output/PREDICTED.json`. No secrets, no network.
- `bot.py` is the live bot, run on the entrant's own machine. It reads
  `CT_API_KEY` and `RACE_COMMIT8` from the environment only; never commit
  keys, state files, or wallet files (see `.gitignore`).
- `bind.py` writes the real `PREDICTED.json` bind receipt; the committed
  placeholder must be replaced by its output before submitting.
- Hard rules the bot enforces: single-leg option orders only, every race
  order tagged `mf1.<commit8>.<n>`, opening notional capped at 2% of equity
  by default (race limit 25%), defined-risk iron condors only, daily-loss
  flatten kill switch.
- `DRY_RUN=1 python3 bot.py open` exercises selection against live public
  Deribit quotes with a mock account and places nothing.
