"""硬预算凑单测试：必须全部花完，单注不超过 40%。"""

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


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def even(value: int) -> bool:
    return value >= 2 and value % 2 == 0


def assert_exact(result: dict, budget: int) -> None:
    check(result["ok"], f"{budget} 元能生成方案")
    check(result["total_stake"] == budget, "总投入严格等于预算")
    check(result["remaining"] == 0, "剩余资金为 0")
    check(result.get("usage_rate") == 1.0, "资金使用率 100%")
    check(all(even(bet["stake"]) for bet in result["bets"]), "每注是 2 元整数倍")
    cap = max(2, (budget * 2 // 5) // 2 * 2)
    check(all(bet["stake"] <= cap for bet in result["bets"]), f"单注不超过 40%（{cap} 元）")
    expected = sum(bet["stake"] * bet["ev"] for bet in result["bets"])
    check(abs(result["expected_profit"] - expected) < 0.02, "总 EV 等于各注之和")


def test_exact_budget() -> None:
    for mode in ("单关", "串关", "混合"):
        for budget in (10, 20, 50):
            print(f"[{mode}] {budget} 元硬约束")
            result = generate_portfolio(MATCHES, budget, "2串1", mode)
            assert_exact(result, budget)
            check(all(len(bet["legs"]) == (1 if bet["type"] == "单关" else 2)
                      for bet in result["bets"]), "票面类型与腿数一致")


def test_invalid_budget() -> None:
    print("[非法预算]")
    check(not generate_portfolio(MATCHES, 11, "2串1", "混合")["ok"], "11 元不是 2 的倍数，拒绝")
    check(not generate_portfolio(MATCHES, 1, "2串1", "混合")["ok"], "低于 2 元拒绝")


def test_fallback() -> None:
    print("[高风险凑单] 安全票不足时用异常过滤比赛兜底")
    safe = {
        "match_id": "S", "home_team": "安全", "away_team": "客",
        "blended_probabilities": {"home": 0.55, "draw": 0.25, "away": 0.20},
        "market_probabilities": {"home": 0.45, "draw": 0.28, "away": 0.27},
        "market_odds": {"home": 2.10, "draw": 3.20, "away": 3.60},
    }
    risky = {
        "match_id": "R", "home_team": "异常", "away_team": "客",
        "blended_probabilities": {"home": 0.50, "draw": 0.25, "away": 0.25},
        "market_probabilities": {"home": 0.30, "draw": 0.35, "away": 0.35},
        "market_odds": {"home": 2.50, "draw": 3.10, "away": 3.20},
    }
    result = generate_portfolio([safe, risky], 10, "2串1", "混合")
    assert_exact(result, 10)
    check(result["fallback_used"] is True, "标记使用了兜底")
    check(result["high_risk_stake"] >= 2, "至少 2 元用于高风险凑单")
    check(any(bet["risk_label"] == "高风险凑单" for bet in result["bets"]), "购物车带高风险标签")


def test_guardrails() -> None:
    print("[防爆仓] 低于 40% 的异常方向不进入硬凑单")
    crazy = [{
        "match_id": "H", "home_team": "H", "away_team": "A",
        "blended_probabilities": {"home": 0.38, "draw": 0.30, "away": 0.32},
        "market_probabilities": {"home": 0.18, "draw": 0.30, "away": 0.52},
        "market_odds": {"home": 4.70, "draw": 3.20, "away": 1.75},
    }]
    check(not generate_portfolio(crazy, 20, "2串1", "混合")["ok"], "38% 主胜被 40% 门槛拒绝")

    cold = [{
        "match_id": "C", "home_team": "C", "away_team": "D",
        "blended_probabilities": {"home": 0.55, "draw": 0.20, "away": 0.25},
        "market_probabilities": {"home": 0.60, "draw": 0.25, "away": 0.15},
        "market_odds": {"home": 1.60, "draw": 3.40, "away": 7.40},
    }]
    check(not generate_portfolio(cold, 20, "2串1", "混合")["ok"], "高赔低概率被拒绝")


def test_risk_profile() -> None:
    print("[风险档位] 单注仍受本金上限约束")
    result = generate_portfolio(
        MATCHES, 100, "2串1", "混合", risk="conservative", bankroll=100
    )
    assert_exact(result, 14)
    check(result["budget_capped"] is True, "预算被 15% 总仓位上限压缩为 14")
    check(all(bet["stake"] <= 2 for bet in result["bets"]), "保守档单注不超过本金 3%")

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


def main() -> None:
    test_exact_budget()
    test_invalid_budget()
    test_fallback()
    test_guardrails()
    test_risk_profile()
    print("\nALL OPTIMIZER TESTS PASSED")


if __name__ == "__main__":
    main()
