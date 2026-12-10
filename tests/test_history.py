"""历史赔率解析测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.fetch_history import parse_odds  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    items = [{
        "provider": {"id": "58"},
        "open": {"draw": {"value": 5.25}},
        "close": {"draw": {"value": 5.75}},
        "homeTeamOdds": {
            "open": {"moneyLine": {"value": 6.75}},
            "close": {"moneyLine": {"value": 7.5}},
        },
        "awayTeamOdds": {
            "open": {"moneyLine": {"value": 1.36}},
            "close": {"moneyLine": {"value": 1.323}},
        },
    }]
    parsed = parse_odds(items)
    check(parsed["close_home"] == 7.5, "收盘主胜赔率")
    check(parsed["close_draw"] == 5.75, "收盘平局赔率")
    check(parsed["open_away"] == 1.36, "开盘客胜赔率")
    check(parse_odds([]) is None, "空赔率返回 None")
    print("\nALL HISTORY TESTS PASSED")


if __name__ == "__main__":
    main()
