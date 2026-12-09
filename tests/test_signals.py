"""伤停角色加权测试（不请求 API-Football）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.fetch_signals import injury_metrics, key_player_names  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def item(name: str, kind: str = "Missing Fixture") -> dict:
    return {"player": {"name": name}, "type": kind}


def main() -> None:
    print("[伤停] 角色权重")
    check(injury_metrics([])["level"] == 0, "无伤停 = 0 级")
    check(injury_metrics([item("Bench One")])["level"] == 1, "1 名普通伤停 = 1 级")
    three = injury_metrics([item("Bench One"), item("Bench Two"), item("Bench Three")])
    check(three["level"] == 2, "3 名普通伤停 = 2 级，而不是直接 3 级")
    key = injury_metrics([item("Isco")], ["Isco"])
    check(key["level"] == 2 and key["key_count"] == 1, "1 名核心 = 2 级")
    two_keys = injury_metrics([item("Isco"), item("Pablo Fornals")], ["Isco", "Pablo Fornals"])
    check(two_keys["level"] == 3 and two_keys["key_count"] == 2, "2 名核心 = 3 级")
    doubt = injury_metrics([item("Bench One", "Questionable")])
    check(doubt["weighted"] == 0.5 and doubt["level"] == 0, "存疑只算半档")

    print("[伤停] 关键球员映射")
    aliases = {"贝蒂斯": "Real Betis"}
    roles = {"贝蒂斯": ["Isco"], "Real Betis": ["Isco", "Fornals"]}
    names = key_player_names("贝蒂斯", "Real Betis", aliases, roles)
    check(names == ["Isco", "Fornals"], "中文/英文队名都能取到关键球员")
    print("\nALL SIGNAL TESTS PASSED")


if __name__ == "__main__":
    main()
