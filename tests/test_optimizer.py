"""Mock 数据测试 generate_portfolio 的 2 元起步与组合逻辑。"""

from __future__ import annotations

import itertools
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.optimizer import generate_portfolio  # noqa: E402


MATCHES = [
    {
        "match_id": "A", "home_team": "A队", "away_team": "A客",
        "probabilities": {"home": 0.60, "draw": 0.22, "away": 0.18},
        "market_odds": {"home": 2.00, "draw": 3.30, "away": 4.20},
    },
    {
        "match_id": "B", "home_team": "B队", "away_team": "B客",
        "probabilities": {"home": 0.55, "draw": 0.25, "away": 0.20},
        "market_odds": {"home": 2.10, "draw": 3.20, "away": 3.60},
    },
    {
        "match_id": "C", "home_team": "C队", "away_team": "C客",
        "probabilities": {"home": 0.50, "draw": 0.25, "away": 0.25},
        "market_odds": {"home": 2.20, "draw": 3.10, "away": 3.30},
    },
    {
        "match_id": "D", "home_team": "D队", "away_team": "D客",
        "probabilities": {"home": 0.50, "draw": 0.25, "away": 0.25},
        "market_odds": {"home": 1.90, "draw": 3.20, "away": 3.80},
    },
    {
        "match_id": "E", "home_team": "E队", "away_team": "E客",
        "probabilities": {"home": 0.45, "draw": 0.25, "away": 0.30},
        "market_odds": {"home": 2.40, "draw": 3.10, "away": 2.80},
    },
]


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def test_single() -> None:
    print("[单关] budget=10")
    result = generate_portfolio(MATCHES, 10, "2串1", "单关")
    check(result["ok"], "返回 ok")
    check(result["total_stake"] == 10, "总投入等于预算 10")
    check(all(bet["stake"] >= 2 for bet in result["bets"]), "每注至少 2 元")
    check(all(bet["match_id"] != "D" for bet in result["bets"]), "排除负 EV 的 D")
    check(result["remaining"] == 0, "无剩余预算")
    print("  stakes:", [(b["match_id"], b["stake"]) for b in result["bets"]])

    print("[单关] budget=5")
    result = generate_portfolio(MATCHES, 5, "2串1", "单关")
    check(result["total_stake"] == 5, "总投入等于预算 5")
    check(len(result["bets"]) == 2, "最多 2 注（5 // 2）")
    check(all(bet["stake"] >= 2 for bet in result["bets"]), "每注至少 2 元")

    print("[单关] budget=2")
    result = generate_portfolio(MATCHES, 2, "2串1", "单关")
    check(result["total_stake"] == 2 and len(result["bets"]) == 1, "2 元只能下 1 注")

    print("[单关] budget=1")
    result = generate_portfolio(MATCHES, 1, "2串1", "单关")
    check(not result["ok"], "不足 2 元返回错误")


def test_parlay() -> None:
    print("[2串1] budget=10")
    result = generate_portfolio(MATCHES, 10, "2串1", "串关")
    check(result["ok"], "返回 ok")
    check(result["parlay_type"] == "2串1", "玩法为 2串1")
    check(result["total_stake"] == 10, "总投入等于预算 10")
    check(all(len(b["legs"]) == 2 for b in result["bets"]), "每组 2 条腿")
    check(all(len({leg["match_id"] for leg in b["legs"]}) == 2 for b in result["bets"]),
          "同一组内比赛不重复")
    check(all(b["stake"] >= 2 for b in result["bets"]), "每注至少 2 元")
    for bet in result["bets"]:
        expected_odds = 1.0
        expected_prob = 1.0
        for leg in bet["legs"]:
            expected_odds *= leg["odds"]
            expected_prob *= leg["probability"]
        check(abs(bet["odds"] - expected_odds) < 1e-4, "联合赔率等于各腿乘积")
        check(abs(bet["probability"] - expected_prob) < 1e-6, "联合概率等于各腿乘积")
    print("  stakes:", [(b["type"], b["stake"], b["odds"]) for b in result["bets"]])

    print("[3串1] budget=10")
    result = generate_portfolio(MATCHES, 10, "3串1", "串关")
    check(result["ok"], "返回 ok")
    check(all(len(b["legs"]) == 3 for b in result["bets"]), "每组 3 条腿")
    check(result["total_stake"] == 10, "总投入等于预算 10")

    print("[4串1] budget=10")
    result = generate_portfolio(MATCHES, 10, "4串1", "串关")
    check(result["ok"], "返回 ok")
    check(all(len(b["legs"]) == 4 for b in result["bets"]), "每组 4 条腿")

    print("[2串1] 正 EV 不足")
    result = generate_portfolio(MATCHES[:1], 10, "2串1", "串关")
    check(not result["ok"], "只有 1 场正 EV，无法组成 2串1")


def test_combinations_count() -> None:
    positive = [m for m in MATCHES if m["match_id"] != "D"]
    pairs = list(itertools.combinations(positive, 2))
    result = generate_portfolio(MATCHES, 100, "2串1", "串关", top_n=99)
    check(len(pairs) == 6, "4 场正 EV 生成 6 个两两组合")
    check(len(result["bets"]) <= 6, "结果不超过组合总数")


def main() -> None:
    test_single()
    test_parlay()
    test_combinations_count()
    print("\nALL OPTIMIZER TESTS PASSED")


if __name__ == "__main__":
    main()
