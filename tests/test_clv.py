"""CLV 赔率异动分析测试。"""

from __future__ import annotations

import csv
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import engine.clv_analyzer as clv  # noqa: E402
from engine.optimizer import _edge_legs, get_profile  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    tmp = ROOT / ".tmp-clv-test"
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir()
    try:
        rows = [
            {"captured_at": "2026-12-11T10:00:00+08:00", "date": "2026-12-11",
             "match_id": "2043391", "home": "珀斯", "away": "墨尔本城",
             "kickoff": "2026-12-11T20:00:00+08:00", "home_win": "2.20",
             "draw": "3.50", "away_win": "3.10", "source": "test"},
            {"captured_at": "2026-12-11T18:00:00+08:00", "date": "2026-12-11",
             "match_id": "2043391", "home": "珀斯", "away": "墨尔本城",
             "kickoff": "2026-12-11T20:00:00+08:00", "home_win": "2.00",
             "draw": "3.10", "away_win": "3.40", "source": "test"},
        ]
        history = tmp / "odds_history.csv"
        with history.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=clv.__dict__.get("FIELDS", list(rows[0].keys())))
            writer.writeheader()
            writer.writerows(rows)
        clv.HISTORY = history
        clv.SIGNALS_CSV = tmp / "clv_signals.csv"
        clv.SIGNALS_JSON = tmp / "clv_signals.json"
        payload = clv.analyze()
        check(len(payload["signals"]) == 1, "检测到聪明钱异动")
        check(payload["signals"][0]["change_pct"] <= -0.08, "赔率下降超过 8%")
        check("聪明钱涌入" in payload["signals"][0]["label"], "信号文案正确")
        boosted = {
            "match_id": "1", "home_team": "A", "away_team": "B",
            "probabilities": {"home": 0.4, "draw": 0.25, "away": 0.35},
            "market_probabilities": {"home": 0.45, "draw": 0.28, "away": 0.27},
            "blended_probabilities": {"home": 0.55, "draw": 0.25, "away": 0.45},
            "market_odds": {"home": 2.0, "draw": 3.3, "away": 2.5},
            "clv_signal": {"outcome": "home", "type": "inflow", "label": "主胜赔率下降 9%，聪明钱涌入"},
            "single": 0,
        }
        legs = _edge_legs([boosted], get_profile("balanced"))
        check(legs and legs[0]["outcome"] == "home", "CLV 异动选项获得资金优先级")
        print("\nALL CLV TESTS PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
