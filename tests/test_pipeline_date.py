"""竞彩业务日窗口测试：当天全天 + 次日凌晨。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.pipeline import _match_in_window, _parse_sporttery_payload  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def match(mid: str, day: str, clock: str, odds: bool = True) -> dict:
    return {
        "matchId": mid,
        "matchDate": day,
        "matchTime": clock,
        "homeTeamAbbName": "主" + mid,
        "awayTeamAbbName": "客" + mid,
        "had": {"h": "2.0", "d": "3.2", "a": "3.8"} if odds else {},
    }


def main() -> None:
    target = "2026-12-10"
    print("[窗口] 当天 + 次日凌晨")
    check(_match_in_window(match("A", "2026-12-10", "20:00"), target), "当天晚场包含")
    check(_match_in_window(match("B", "2026-12-11", "01:45"), target), "次日 01:45 包含")
    check(_match_in_window(match("C", "2026-12-11", "04:00"), target), "次日 04:00 包含")
    check(_match_in_window(match("C2", "2026-12-11", "07:30"), target), "次日 07:30 包含")
    check(not _match_in_window(match("D", "2026-12-11", "08:30"), target), "次日 08:30 不包含")
    check(not _match_in_window(match("D", "2026-12-11", "13:00"), target), "次日 13:00 不包含")
    check(not _match_in_window(match("E", "2026-12-12", "01:45"), target), "次日之后不包含")

    payload = {
        "success": True,
        "value": {
            "matchInfoList": [{
                "subMatchList": [
                    match("A", "2026-12-10", "20:00"),
                    match("B", "2026-12-11", "01:45"),
                    match("D", "2026-12-11", "13:00"),
                    match("F", "2026-12-10", "22:00", odds=False),
                ]
            }]
        },
    }
    rows = _parse_sporttery_payload(payload, target)
    check([row["match_id"] for row in rows] == ["A", "B"], "解析当天 + 次日凌晨，跳过未开售")

    print("\nALL PIPELINE DATE TESTS PASSED")


if __name__ == "__main__":
    main()
