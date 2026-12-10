"""战绩看板统计测试（不联网）。"""

from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.settlement import build_ledger  # noqa: E402

CN = timezone(timedelta(hours=8))


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    today = datetime.now(CN).date()
    rows = []
    results = [
        ("win", 2.0, 10),
        ("loss", 2.0, 10),
        ("loss", 3.0, 10),
        ("loss", 2.0, 10),
        ("win", 2.5, 10),
        ("loss", 2.0, 10),
    ]
    for index, (result, odds, stake) in enumerate(results):
        day = (today - timedelta(days=5 - index)).isoformat()
        rows.append({
            "date": day, "match_id": f"m{index}", "home_team": "主",
            "away_team": "客", "outcome": "home", "odds": str(odds),
            "stake": str(stake), "result": result, "source": "test",
            "mode": "单关", "note": "test", "closing_odds": "",
        })
    payload = build_ledger(rows)
    summary = payload["summary"]
    check(summary["settled"] == 6, "结算 6 笔")
    check(summary["wins"] == 2 and summary["losses"] == 4, "胜/负统计")
    check(summary["max_losing_streak"] == 3, "最大连黑 3")
    check(len(payload["equity_curve"]) == 6, "资金曲线 6 个点")
    check(payload["recent_30"]["bets"] == 6, "最近 30 天 6 笔")
    check(payload["last_5"]["bets"] == 5, "最近 5 天 5 笔")
    check(summary["pause_alert"] is True, "最近 5 天胜率低于 40% 亮红灯")
    check(summary["recent_30_win_rate"] < 0.4, "30 天胜率正确")
    print("\nALL SETTLEMENT DASHBOARD TESTS PASSED")


if __name__ == "__main__":
    main()
