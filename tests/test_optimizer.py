"""Mock 数据测试集中资金版 generate_portfolio。"""

from __future__ import annotations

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

# 最佳方向是平局，但同时存在正 EV 的主胜，用于测试玩法分散。
DRAW_WITH_HOME = [
    {
        "match_id": f"D{i}", "home_team": f"主{i}", "away_team": f"客{i}",
        "probabilities": {"home": 0.40, "draw": 0.45, "away": 0.15},
        "market_odds": {"home": 2.80, "draw": 2.60, "away": 4.00},
    }
    for i in range(10)
]

# 只有平局是正 EV，用于测试 50% 平局上限。
DRAW_ONLY = [
    {
        "match_id": f"P{i}", "home_team": f"主{i}", "away_team": f"客{i}",
        "probabilities": {"home": 0.30, "draw": 0.50, "away": 0.20},
        "market_odds": {"home": 2.80, "draw": 2.20, "away": 3.00},
    }
    for i in range(10)
]


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def even(value: int) -> bool:
    return value >= 2 and value % 2 == 0


def test_single() -> None:
    print("[单关] budget=10，不得铺满 4 场")
    result = generate_portfolio(MATCHES, 10, "2串1", "单关")
    check(result["ok"], "返回 ok")
    check(len(result["bets"]) <= 2, "最多 2 注（10 // 4）")
    check(all(even(bet["stake"]) for bet in result["bets"]), "每注是 2 元整数倍")
    check(result["total_stake"] <= 10, "总投入不超过预算")
    check(result["remaining"] >= 0, "剩余预算不为负")
    print("  stakes:", [(b["match_id"], b["outcome"], b["stake"]) for b in result["bets"]])

    print("[单关] budget=20，最多 3 注")
    result = generate_portfolio(MATCHES, 20, "2串1", "单关")
    check(len(result["bets"]) <= 3, "最多 3 注（20 // 4）")
    check(all(even(bet["stake"]) for bet in result["bets"]), "每注是 2 元整数倍")

    print("[单关] 单场精品 + 保留资金")
    result = generate_portfolio(MATCHES[:1], 10, "2串1", "单关")
    check(len(result["bets"]) == 1, "只推荐 1 场")
    check(result["bets"][0]["stake"] == 8, "单场 10 元 -> 投 8，留 2")
    check(result["remaining"] == 2, "保留 2 元")

    print("[单关] budget=2 / 1")
    check(generate_portfolio(MATCHES, 2, "2串1", "单关")["bets"][0]["stake"] == 2,
          "2 元只能下 1 注 2 元")
    check(not generate_portfolio(MATCHES, 1, "2串1", "单关")["ok"], "不足 2 元返回错误")


def test_draw_diversification() -> None:
    print("[平局偏态] 有主胜备选时必须分散")
    result = generate_portfolio(DRAW_WITH_HOME, 10, "2串1", "单关")
    outcomes = [bet["outcome"] for bet in result["bets"]]
    check(len(set(outcomes)) >= 2, "至少包含两种玩法")
    draw_stake = sum(bet["stake"] for bet in result["bets"] if bet["outcome"] == "draw")
    check(draw_stake <= 5, "平局仓位不超过总预算 50%")
    print("  stakes:", [(b["outcome"], b["stake"]) for b in result["bets"]])

    print("[平局偏态] 只有平局正 EV 时，不得买满 10 场")
    result = generate_portfolio(DRAW_ONLY, 10, "2串1", "单关")
    check(result["ok"], "返回 ok")
    check(len(result["bets"]) <= 1, "只保留 1 注平局")
    check(result["total_stake"] <= 4, "平局总仓位不超过 4 元（50% 的 2 元倍数）")
    check(result["remaining"] >= 6, "剩余资金保留")
    print("  stakes:", [(b["outcome"], b["stake"]) for b in result["bets"]])


def test_parlay() -> None:
    print("[2串1] budget=10，集中而非铺满")
    result = generate_portfolio(MATCHES, 10, "2串1", "串关")
    check(result["ok"], "返回 ok")
    check(len(result["bets"]) <= 2, "最多 2 组")
    check(all(len(b["legs"]) == 2 for b in result["bets"]), "每组 2 条腿")
    check(all(len({leg["match_id"] for leg in b["legs"]}) == 2 for b in result["bets"]),
          "同一组内比赛不重复")
    check(all(even(b["stake"]) for b in result["bets"]), "每注是 2 元整数倍")
    check(result["total_stake"] <= 10, "总投入不超过预算")
    for bet in result["bets"]:
        expected_odds = 1.0
        expected_prob = 1.0
        for leg in bet["legs"]:
            expected_odds *= leg["odds"]
            expected_prob *= leg["probability"]
        check(abs(bet["odds"] - expected_odds) < 1e-4, "联合赔率等于各腿乘积")
        check(abs(bet["probability"] - expected_prob) < 1e-6, "联合概率等于各腿乘积")
        check(abs(bet["expected_return"] - bet["probability"] * bet["odds"]) < 1e-6,
              "期望回报率 = 联合概率 × 联合赔率")

    print("[3串1] / [4串1]")
    result = generate_portfolio(MATCHES, 10, "3串1", "串关")
    check(result["ok"] and all(len(b["legs"]) == 3 for b in result["bets"]), "3串1 正常")
    result = generate_portfolio(MATCHES, 10, "4串1", "串关")
    check(result["ok"] and all(len(b["legs"]) == 4 for b in result["bets"]), "4串1 正常")

    print("[2串1] 正 EV 不足")
    result = generate_portfolio(MATCHES[:1], 10, "2串1", "串关")
    check(not result["ok"], "只有 1 场正 EV，无法组成 2串1")


def test_mixed() -> None:
    print("[混合] 70% 单关 + 30% 串关")
    result = generate_portfolio(MATCHES, 20, "2串1", "混合")
    check(result["ok"], "返回 ok")
    types = {bet["type"] for bet in result["bets"]}
    check("单关" in types, "包含单关")
    check("2串1" in types, "包含 2串1")
    check(sum(1 for b in result["bets"] if b["type"] == "单关") <= 2, "单关部分最多 2 场")
    check(result["total_stake"] <= 20, "总投入不超过预算")
    check(all(even(bet["stake"]) for bet in result["bets"]), "每注是 2 元整数倍")
    print("  bets:", [(b["type"], b["stake"]) for b in result["bets"]])


def test_risk() -> None:
    print("[风险档位] 本金单场上限 + 总仓位上限")
    result = generate_portfolio(
        MATCHES, 100, "单关", "单关", risk="conservative", bankroll=100
    )
    check(result["ok"], "保守档返回 ok")
    check(result["budget_capped"] is True, "预算被 15% 总仓位上限压缩")
    check(result["budget"] == 14, "100 本金保守档最多投 14 元（2 元倍数）")
    check(all(bet["stake"] <= 2 for bet in result["bets"]), "单注不超过本金 3%（2 元）")

    print("[熔断] 连败/日亏触发后不出方案")
    ledger = {
        "summary": {
            "today_pnl": -60,
            "current_drawdown": 130,
            "consecutive_losses": 3,
        }
    }
    result = generate_portfolio(
        MATCHES, 10, "单关", "单关", risk="balanced", bankroll=1000, ledger=ledger
    )
    check(not result["ok"], "熔断时拒绝生成")
    check(result["circuit"]["active"] is True, "返回熔断原因")


def test_guardrails() -> None:
    print("[防爆仓] 异常高 EV / 过度偏离市场 / 高赔率低概率")
    # 模型 38%，市场 18%，赔率 4.70：EV 78.6%，同时偏离 20pp，必须过滤。
    crazy = [{
        "match_id": "H", "home_team": "H", "away_team": "A",
        "probabilities": {"home": 0.18, "draw": 0.30, "away": 0.52},
        "blended_probabilities": {"home": 0.38, "draw": 0.30, "away": 0.32},
        "market_odds": {"home": 4.70, "draw": 3.20, "away": 1.75},
    }]
    result = generate_portfolio(crazy, 20, "单关", "单关")
    check(not result["ok"], "模型 38% + 4.70 被强制过滤，不出方案")

    # 高赔率低概率：7.40 赔率，模型只有 25%，即使 EV 很高也过滤。
    cold = [{
        "match_id": "C", "home_team": "C", "away_team": "D",
        "probabilities": {"home": 0.60, "draw": 0.25, "away": 0.15},
        "blended_probabilities": {"home": 0.55, "draw": 0.20, "away": 0.25},
        "market_odds": {"home": 1.60, "draw": 3.40, "away": 7.40},
    }]
    result = generate_portfolio(cold, 20, "单关", "单关")
    check(not result["ok"], "7.40 高赔 + 25% 概率被过滤")

    # 正常价值单：模型 52%，市场 50%，赔率 2.10，EV 9.2%，应保留。
    value = [{
        "match_id": "V", "home_team": "V", "away_team": "W",
        "probabilities": {"home": 0.50, "draw": 0.27, "away": 0.23},
        "blended_probabilities": {"home": 0.52, "draw": 0.27, "away": 0.21},
        "market_odds": {"home": 2.10, "draw": 3.30, "away": 3.80},
    }]
    result = generate_portfolio(value, 20, "单关", "单关")
    check(result["ok"], "正常价值单保留")


def main() -> None:
    test_single()
    test_draw_diversification()
    test_parlay()
    test_mixed()
    test_risk()
    test_guardrails()
    print("\nALL OPTIMIZER TESTS PASSED")


if __name__ == "__main__":
    main()
