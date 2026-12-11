"""聪明钱赔率异动测试。"""

from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import engine.smart_money as smart  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    tmp = ROOT / ".tmp-smart-test"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    try:
        rows = [
            {"captured_at": "2026-12-11T10:00:00+08:00", "date": "2026-12-11",
             "match_id": "2043391", "home": "珀斯", "away": "墨尔本城",
             "kickoff": "2026-12-11T20:00:00+08:00", "home_win": "2.20",
             "draw": "3.30", "away_win": "3.10", "source": "test"},
            {"captured_at": "2026-12-11T18:00:00+08:00", "date": "2026-12-11",
             "match_id": "2043391", "home": "珀斯", "away": "墨尔本城",
             "kickoff": "2026-12-11T20:00:00+08:00", "home_win": "1.90",
             "draw": "3.30", "away_win": "3.10", "source": "test"},
        ]
        snapshot = tmp / "snapshots.csv"
        with snapshot.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=smart.FIELDS)
            writer.writeheader()
            writer.writerows(rows)
        smart.SNAPSHOTS = snapshot
        smart.SIGNALS_JSON = tmp / "smart_money.json"
        payload = smart.build_signals()
        check(len(payload["signals"]) == 1, "检测到一场主胜赔率暴跌")
        signal = payload["signals"][0]
        check(signal["drop_pct"] <= -0.10, "跌幅超过 10%")
        check(signal["opening_home"] == 2.20 and signal["current_home"] == 1.9, "保留开盘/赛前赔率")
        print("\nALL SMART MONEY TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
