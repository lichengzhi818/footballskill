"""资金量级自适应测试：<=50 小资金集中，>50 风控分散。"""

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

RISKY = {
    "match_id": "R", "home_team": "异常", "away_team": "客",
    "blended_probabilities": {"home": 0.50, "draw": 0.25, "away": 0.25},
    "market_probabilities": {"home": 0.30, "draw": 0.35, "away": 0.35},
    "market_odds": {"home": 2.50, "draw": 3.10, "away": 3.20},
}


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
    max_stake = budget if budget <= 50 else max(2, (budget * 2 // 5) // 2 * 2)
    check(all(bet["stake"] <= max_stake for bet in result["bets"]), "单注符合当前模式上限")
    expected = sum(bet["stake"] * bet["ev"] for bet in result["bets"])
    check(abs(result["expected_profit"] - expected) < 0.02, "总 EV 等于各注之和")
    if budget > 50:
        distinct = {leg["match_id"] for bet in result["bets"] for leg in bet.get("legs", [])}
        if not distinct:
            distinct = {bet["match_id"] for bet in result["bets"]}
        check(len(distinct) >= 3, "风控模式至少分散到 3 场")


def test_small_budget() -> None:
    print("[小资金] 10 元两场 -> 6 + 4")
    result = generate_portfolio(MATCHES[:2], 10, "2串1", "单关")
    assert_exact(result, 10)
    check(result.get("small_mode") is True, "标记小资金模式")
    check([bet["stake"] for bet in result["bets"]] == [6, 4], "两场按 6 + 4 集中分配")
    check([bet["match_id"] for bet in result["bets"]] == ["A", "B"], "选 EV 最高的两场")

    print("[小资金] 10 元一场 -> 全部 10")
    result = generate_portfolio(MATCHES[:1], 10, "2串1", "单关")
    assert_exact(result, 10)
    check(result["bets"][0]["stake"] == 10, "单场直接打满 10 元")

    print("[小资金] 50 元三场不受 40% 限制")
    result = generate_portfolio(MATCHES[:3], 50, "2串1", "单关")
    assert_exact(result, 50)
    check(max(bet["stake"] for bet in result["bets"]) > 20, "允许超过 40%")
    check(len(result["bets"]) == 3, "最多集中 3 场")


def test_large_budget() -> None:
    print("[风控模式] 52 / 100 元必须分散到 3 场")
    for budget in (52, 100):
        result = generate_portfolio(MATCHES, budget, "2串1", "单关")
        assert_exact(result, budget)
        check(result.get("small_mode") is not True, "标记风控模式")

    print("[风控模式] 只有两场好比赛 -> 拒绝")
    result = generate_portfolio(MATCHES[:2], 52, "2串1", "单关")
    check(not result["ok"], "不足 3 场时拒绝，避免违反分散约束")


def test_high_risk_fallback() -> None:
    print("[风控兜底] 安全票不足时用异常比赛补足 3 场")
    result = generate_portfolio(MATCHES[:2] + [RISKY], 60, "2串1", "混合")
    assert_exact(result, 60)
    check(result["fallback_used"] is True, "标记兜底")
    check(result["high_risk_stake"] >= 2, "高风险资金大于 0")


def test_negative_candidates() -> None:
    print("[异常过滤] 低于 40% 的方向不进入小资金")
    crazy = [{
        "match_id": "H", "home_team": "H", "away_team": "A",
        "blended_probabilities": {"home": 0.38, "draw": 0.30, "away": 0.32},
        "market_probabilities": {"home": 0.18, "draw": 0.30, "away": 0.52},
        "market_odds": {"home": 4.70, "draw": 3.20, "away": 1.75},
    }]
    check(not generate_portfolio(crazy, 10, "2串1", "单关")["ok"], "38% 被 40% 门槛拒绝")


def test_risk_profile() -> None:
    print("[风险档位] 大资金单注仍受本金上限约束")
    result = generate_portfolio(
        MATCHES, 100, "2串1", "混合", risk="conservative", bankroll=1000
    )
    assert_exact(result, 100)
    check(all(bet["stake"] <= 30 for bet in result["bets"]), "本金 1000 保守档单注 <=30")

    print("[风险档位] 总仓位压缩后仍按输入金额判断模式")
    result = generate_portfolio(
        MATCHES, 100, "2串1", "混合", risk="conservative", bankroll=100
    )
    assert_exact(result, 14)
    check(result["budget_capped"] is True, "预算被压缩到 14 元")
    check(result.get("small_mode") is not True, "仍按输入 100 元走风控模式")

    ledger = {
        "summary": {
            "today_pnl": -60,
            "current_drawdown": 130,
            "consecutive_losses": 3,
        }
    }
    result = generate_portfolio(
        MATCHES, 100, "2串1", "单关", risk="balanced", bankroll=1000, ledger=ledger
    )
    check(not result["ok"], "熔断时拒绝生成")
    check(result["circuit"]["active"] is True, "返回熔断原因")


def main() -> None:
    test_small_budget()
    test_large_budget()
    test_high_risk_fallback()
    test_negative_candidates()
    test_risk_profile()
    print("\nALL OPTIMIZER TESTS PASSED")


if __name__ == "__main__":
    main()
