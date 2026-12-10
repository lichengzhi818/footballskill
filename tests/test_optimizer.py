"""现金保留模式：按凯利+40%上限分配，不强行花完。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.optimizer import generate_portfolio, generate_portfolios  # noqa: E402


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


def assert_cash(result: dict, budget: int) -> None:
    check(result["ok"], f"{budget} 元正常返回，不报错")
    check(result["total_stake"] <= budget, "总投入不超过预算")
    check(result["remaining"] == budget - result["total_stake"], "剩余资金等于预算减投入")
    check(result.get("usage_rate") is not None, "返回资金使用率")
    check(all(even(bet["stake"]) for bet in result["bets"]), "每注是 2 元整数倍")
    cap = max(2, (budget * 2 // 5) // 2 * 2)
    check(all(bet["stake"] <= cap for bet in result["bets"]), f"单注不超过 40%（{cap} 元）")
    expected = sum(bet["stake"] * bet["ev"] for bet in result["bets"])
    check(abs(result["expected_profit"] - expected) < 0.02, "总 EV 等于各注之和")


def test_single_match() -> None:
    print("[100 元一场] 买 40，留 60")
    result = generate_portfolio(MATCHES[:1], 100, "2串1", "单关")
    assert_cash(result, 100)
    check(len(result["bets"]) == 1, "只买一场")
    check(result["bets"][0]["stake"] == 40, "单注 40 元")
    check(result["remaining"] == 60, "保留 60 元")
    check("剩余资金" in result["cash_reason"], "返回保留现金原因")

    print("[10 元一场] 买 4，留 6")
    result = generate_portfolio(MATCHES[:1], 10, "2串1", "单关")
    assert_cash(result, 10)
    check(result["bets"][0]["stake"] == 4 and result["remaining"] == 6, "4 + 6")

    print("[1000 元一场] 买 400，留 600")
    result = generate_portfolio(MATCHES[:1], 1000, "2串1", "单关")
    assert_cash(result, 1000)
    check(result["bets"][0]["stake"] == 400 and result["remaining"] == 600, "400 + 600")


def test_multiple_matches() -> None:
    print("[100 元两场] 40 + 40，留 20")
    result = generate_portfolio(MATCHES[:2], 100, "2串1", "单关")
    assert_cash(result, 100)
    check([bet["stake"] for bet in result["bets"]] == [40, 40], "两场各 40")
    check(result["remaining"] == 20, "保留 20")

    print("[100 元五场] 最多分配 3 场，剩余保留")
    result = generate_portfolio(MATCHES, 100, "2串1", "单关")
    assert_cash(result, 100)
    check(len(result["bets"]) == 3, "最多 3 场")
    check(result["remaining"] >= 0, "剩余可为 0 或正数")

    print("[50 元两场] 20 + 20，留 10")
    result = generate_portfolio(MATCHES[:2], 50, "2串1", "单关")
    assert_cash(result, 50)
    check([bet["stake"] for bet in result["bets"]] == [20, 20], "两场各 20")
    check(result["remaining"] == 10, "保留 10")


def test_no_candidates() -> None:
    print("[无优质比赛] 不报错，保留全部")
    result = generate_portfolio([], 100, "2串1", "单关")
    assert_cash(result, 100)
    check(result["bets"] == [], "不出注")
    check(result["remaining"] == 100, "保留 100")

    print("[低于 40%] 不买")
    crazy = [{
        "match_id": "H", "home_team": "H", "away_team": "A",
        "blended_probabilities": {"home": 0.38, "draw": 0.30, "away": 0.32},
        "market_probabilities": {"home": 0.18, "draw": 0.30, "away": 0.52},
        "market_odds": {"home": 4.70, "draw": 3.20, "away": 1.75},
    }]
    result = generate_portfolio(crazy, 100, "2串1", "单关")
    check(result["ok"] and not result["bets"], "38% 被 40% 门槛拒绝，保留现金")


def test_invalid_budget() -> None:
    print("[非法预算] 仍要求 2 元整数倍")
    check(not generate_portfolio(MATCHES, 11, "2串1", "单关")["ok"], "11 元拒绝")
    check(not generate_portfolio(MATCHES, 1, "2串1", "单关")["ok"], "低于 2 元拒绝")


def test_risk_profile() -> None:
    print("[风险档位] 本金上限压缩单注，但不再报错")
    result = generate_portfolio(
        MATCHES, 100, "2串1", "单关", risk="conservative", bankroll=100
    )
    assert_cash(result, 14)
    check(result["budget_capped"] is True, "预算压缩到 14")
    check(all(bet["stake"] <= 4 for bet in result["bets"]), "单注不超过 14 的 40%")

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
    check(not result["ok"], "熔断时仍拒绝生成")
    check(result["circuit"]["active"] is True, "返回熔断原因")


def test_three_schemes() -> None:
    print("[多方案] 同时输出稳健/均衡/激进")
    result = generate_portfolios(MATCHES, 100)
    check(result["ok"], "组合接口返回 ok")
    check(len(result["portfolios"]) == 3, "输出 3 个方案")
    names = [item["name"] for item in result["portfolios"]]
    check("🛡️ 稳健型" in names and "⚖️ 均衡型" in names and "🎲 激进型" in names,
          "三个策略名称正确")
    for item in result["portfolios"]:
        check(item["total_stake"] <= 100, f"{item['name']} 不超预算")
        check(item["remaining"] >= 0, f"{item['name']} 剩余不为负")

    one = generate_portfolios(MATCHES[:1], 100)
    stable = one["portfolios"][0]
    check(stable["total_stake"] == 40 and stable["remaining"] == 60, "稳健型单场 40 + 60")

    balanced = generate_portfolios(MATCHES, 10)["portfolios"][1]
    types = {bet["type"] for bet in balanced["bets"]}
    check("单关" in types and "2串1" in types, "均衡型同时包含单关和 2串1")

    aggressive = generate_portfolios(MATCHES[:2] + [RISKY], 60)["portfolios"][2]
    check(aggressive["high_risk_stake"] > 0, "激进型包含高风险资金")


def test_no_single_matches() -> None:
    print("[仅限串关] 自动切换 2串1，不生成单关")
    only_parlay = []
    for match in MATCHES[:4]:
        item = dict(match)
        item["single"] = 0
        item["single_supported"] = False
        only_parlay.append(item)
    result = generate_portfolios(only_parlay, 100)
    check(result["auto_switch_parlay"] is True, "标记自动切换")
    check(result["single_supported_count"] == 0, "单关场次为 0")
    for portfolio in result["portfolios"]:
        check(all(bet["type"] == "2串1" for bet in portfolio["bets"]),
              f"{portfolio['name']} 不含单关")
        check(portfolio["total_stake"] <= 100, "不超预算")


def main() -> None:
    test_single_match()
    test_multiple_matches()
    test_no_candidates()
    test_invalid_budget()
    test_risk_profile()
    test_three_schemes()
    test_no_single_matches()
    print("\nALL OPTIMIZER TESTS PASSED")


if __name__ == "__main__":
    main()
