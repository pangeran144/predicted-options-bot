"""Sandbox entrypoint for predicted-options-all-week-01 (Python 3.13, stdlib).

The make.fun grader runs this offline with no secrets. It copies the bind
receipt PREDICTED.json from the repository root (/bot) to
/output/PREDICTED.json, byte for byte, and nothing else is scored from the
sandbox. The live trading bot is bot.py, run on the entrant's own machine.
"""

from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path


def main() -> int:
    bot_dir = Path(os.environ.get("MAKEFUN_BOT_DIR", "/bot"))
    output_dir = Path(os.environ.get("MAKEFUN_OUTPUT_DIR", "/output"))
    output_dir.mkdir(parents=True, exist_ok=True)
    source = bot_dir / "PREDICTED.json"
    target = output_dir / "PREDICTED.json"
    try:
        shutil.copyfile(source, target)
    except OSError as exc:
        print(f"could not copy {source} to {target}: {exc}", file=sys.stderr)
        return 1
    print(f"copied {source} -> {target} ({target.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
