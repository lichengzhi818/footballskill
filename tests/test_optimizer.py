"""高胜率 2串1 覆盖 + 单关规则测试。"""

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
        "single": 1,
    },
    {
        "match_id": "B", "home_team": "B队", "away_team": "B客",
        "probabilities": {"home": 0.55, "draw": 0.25, "away": 0.20},
        "market_odds": {"home": 2.10, "draw": 3.20, "away": 3.60},
        "single": 1,
    },
    {
        "match_id": "C", "home_team": "C队", "away_team": "C客",
        "probabilities": {"home": 0.50, "draw": 0.25, "away": 0.25},
        "market_odds": {"home": 2.20, "draw": 3.10, "away": 3.30},
        "single": 1,
    },
    {
        "match_id": "D", "home_team": "D队", "away_team": "D客",
        "probabilities": {"home": 0.50, "draw": 0.25, "away": 0.25},
        "market_odds": {"home": 1.90, "draw": 3.20, "away": 3.80},
        "single": 1,
    },
    {
        "match_id": "E", "home_team": "E队", "away_team": "E客",
        "probabilities": {"home": 0.45, "draw": 0.25, "away": 0.30},
        "market_odds": {"home": 2.40, "draw": 3.10, "away": 2.80},
        "single": 1,
    },
]

RISKY = {
    "match_id": "R", "home_team": "异常", "away_team": "客",
    "blended_probabilities": {"home": 0.50, "draw": 0.25, "away": 0.25},
    "market_probabilities": {"home": 0.30, "draw": 0.35, "away": 0.35},
    "market_odds": {"home": 2.50, "draw": 3.10, "away": 3.20},
    "single": 0,
}


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def even(value: int) -> bool:
    return value >= 2 and value % 2 == 0


def assert_scheme(result: dict, budget: int) -> None:
    check(result["ok"], "组合接口 ok")
    check(result["total_stake"] <= budget, "总投入不超过预算")
    check(result["remaining"] == budget - result["total_stake"], "剩余资金正确")
    check(all(even(bet["stake"]) for bet in result["bets"]), "每注 2 元整数倍")


def test_10_budget() -> None:
    print("[10 元] 稳健 10，均衡 6，激进 2 单关 + 8 串关")
    aggregate = generate_portfolios(MATCHES, 10)
    check(aggregate["ok"] and len(aggregate["portfolios"]) == 3, "三档同时输出")
    stable, balanced, aggressive = aggregate["portfolios"]
    for scheme in (stable, balanced, aggressive):
        assert_scheme(scheme, 10)

    check(stable["total_stake"] == 10, "稳健型打满 10")
    check(stable["bets"][0]["type"] == "2串1", "稳健型是 2串1")
    check([leg["match_id"] for leg in stable["bets"][0]["legs"]] == ["A", "B"], "稳健选胜率前二")

    check(balanced["total_stake"] == 6, "均衡型用 60% = 6 元")
    check(len(balanced["bets"]) == 3, "均衡型 3 个 2串1")
    check(all(bet["stake"] == 2 for bet in balanced["bets"]), "均衡每注 2 元")

    check(aggressive["total_stake"] == 10, "激进型花完 10")
    check([bet["type"] for bet in aggressive["bets"]] == ["单关", "2串1"], "激进 单关 + 2串1")
    check(aggressive["bets"][0]["stake"] == 2, "单关博冷 2 元")
    check(aggressive["bets"][1]["stake"] == 8, "2串1 兜底 8 元")


def test_20_budget() -> None:
    print("[20 元] 稳健 20，均衡 12，激进 2 + 18")
    aggregate = generate_portfolios(MATCHES, 20)
    stable, balanced, aggressive = aggregate["portfolios"]
    check(stable["total_stake"] == 20 and stable["bets"][0]["stake"] == 20, "稳健 2串1 20")
    check(balanced["total_stake"] == 12, "均衡总投入 12")
    check([bet["stake"] for bet in balanced["bets"]] == [4, 4, 4], "均衡三注各 4")
    check(aggressive["total_stake"] == 20 and aggressive["bets"][0]["stake"] == 2,
          "激进 2 + 18")


def test_two_matches() -> None:
    print("[只有两场] 三档都必须有数字")
    aggregate = generate_portfolios(MATCHES[:2], 10)
    check(not aggregate["no_quality"], "两场仍算有质量")
    for portfolio in aggregate["portfolios"]:
        check(portfolio["total_stake"] > 0, f"{portfolio['name']} 有投入")
    check(aggregate["portfolios"][0]["total_stake"] == 10, "稳健两场 10")

    print("[只有一场] 空仓")
    aggregate = generate_portfolios(MATCHES[:1], 10)
    check(aggregate["no_quality"] is True, "标记质量不足")
    check(all(not p["bets"] for p in aggregate["portfolios"]), "三档都不出注")


def test_no_single() -> None:
    print("[全部仅限串关] 不出单关，自动 2串1")
    only_parlay = []
    for match in MATCHES[:3]:
        item = dict(match)
        item["single"] = 0
        item["single_supported"] = False
        only_parlay.append(item)
    aggregate = generate_portfolios(only_parlay, 10)
    check(aggregate["auto_switch_parlay"] is True, "标记自动切换")
    check(aggregate["single_supported_count"] == 0, "单关场次 0")
    for portfolio in aggregate["portfolios"]:
        check(all(bet["type"] == "2串1" for bet in portfolio["bets"]),
              f"{portfolio['name']} 不含单关")


def test_aggressive_risk_and_guard() -> None:
    print("[激进型] 高风险可进入")
    aggregate = generate_portfolios(MATCHES[:2] + [RISKY], 10)
    aggressive = aggregate["portfolios"][2]
    check(aggressive["high_risk_stake"] > 0, "激进型有高风险资金")

    print("[非法预算]")
    check(not generate_portfolios(MATCHES, 11)["ok"], "11 元拒绝")
    check(not generate_portfolios(MATCHES, 1)["ok"], "1 元拒绝")


def test_legacy_single_api() -> None:
    print("[旧接口] 无单关时自动切换 2串1")
    only_parlay = []
    for match in MATCHES[:3]:
        item = dict(match)
        item["single"] = 0
        item["single_supported"] = False
        only_parlay.append(item)
    result = generate_portfolio(only_parlay, 10, "2串1", "单关")
    check(result["ok"], "旧接口返回 ok")
    check(all(bet["type"] == "2串1" for bet in result["bets"]), "旧接口不出单关")


def main() -> None:
    test_10_budget()
    test_20_budget()
    test_two_matches()
    test_no_single()
    test_aggressive_risk_and_guard()
    test_legacy_single_api()
    print("\nALL OPTIMIZER TESTS PASSED")


if __name__ == "__main__":
    main()
