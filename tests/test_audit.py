"""过滤审计与赛果匹配测试（不联网）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.audit_filters import build_audit  # noqa: E402
from engine.results import find_match  # noqa: E402
from engine.settle_results import _clv  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    matches = [{
        "match_id": "1", "match_date": "2026-01-01",
        "home_team": "马赛", "away_team": "塞尔塔",
        "probabilities": {"home": 0.18, "draw": 0.28, "away": 0.54},
        "blended_probabilities": {"home": 0.38, "draw": 0.28, "away": 0.34},
        "model_probabilities": {"home": 0.42, "draw": 0.28, "away": 0.30},
        "market_odds": {"home": 4.70, "draw": 3.2, "away": 1.75},
    }]
    rows = build_audit(matches)
    home = [row for row in rows if row["outcome"] == "home"][0]
    check(home["status"] == "filtered", "38% + 4.70 被记录为过滤")
    check("EV>30%" in home["reason"] and "15pp" in home["reason"], "过滤原因完整")

    results = [{"date": "2026-01-01", "event_id": "x", "league": "eng.1",
                "home": "Marseille", "away": "Celta Vigo",
                "home_goals": 2, "away_goals": 0, "result": "home"}]
    aliases = {"马赛": "Marseille", "塞尔塔": "Celta Vigo"}
    found = find_match(results, "马赛", "塞尔塔", aliases)
    check(found and found["result"] == "home", "中英文别名匹配赛果")

    check(_clv("2.0", "1.8") == "0.111111", "CLV 计算正确")
    check(_clv("2.0", "") == "", "缺收盘赔率不计算 CLV")
    print("\nALL AUDIT TESTS PASSED")


if __name__ == "__main__":
    main()
