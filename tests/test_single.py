"""竞彩单关标记解析测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.pipeline import _parse_sporttery_payload  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def match(mid: str, single: int) -> dict:
    return {
        "matchId": mid,
        "matchDate": "2026-12-10",
        "matchTime": "20:00",
        "homeTeamAbbName": "主" + mid,
        "awayTeamAbbName": "客" + mid,
        "had": {"h": "2.0", "d": "3.2", "a": "3.8"},
        "poolList": [{"poolCode": "HAD", "single": single, "bettingSingle": single}],
    }


def main() -> None:
    payload = {
        "success": True,
        "value": {"matchInfoList": [{"subMatchList": [match("S", 1), match("P", 0)]}]},
    }
    rows = _parse_sporttery_payload(payload, "2026-12-10")
    check(rows[0]["single"] == 1, "single=1 解析为支持单关")
    check(rows[1]["single"] == 0, "single=0 解析为仅限串关")
    print("\nALL SINGLE FLAG TESTS PASSED")


if __name__ == "__main__":
    main()
