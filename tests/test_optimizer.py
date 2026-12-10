"""高胜率 2串1 覆盖 + 异常过滤测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.optimizer import generate_portfolio, generate_portfolios  # noqa: E402

MATCHES = [
    {"match_id": "A", "home_team": "A队", "away_team": "A客",
     "probabilities": {"home": 0.60, "draw": 0.22, "away": 0.18},
     "market_odds": {"home": 2.00, "draw": 3.30, "away": 4.20}, "single": 1},
    {"match_id": "B", "home_team": "B队", "away_team": "B客",
     "probabilities": {"home": 0.55, "draw": 0.25, "away": 0.20},
     "market_odds": {"home": 2.10, "draw": 3.20, "away": 3.60}, "single": 1},
    {"match_id": "C", "home_team": "C队", "away_team": "C客",
     "probabilities": {"home": 0.55, "draw": 0.22, "away": 0.23},
     "market_odds": {"home": 2.20, "draw": 3.10, "away": 3.30}, "single": 1},
    {"match_id": "D", "home_team": "D队", "away_team": "D客",
     "probabilities": {"home": 0.50, "draw": 0.25, "away": 0.25},
     "market_odds": {"home": 1.90, "draw": 3.20, "away": 3.80}, "single": 1},
    {"match_id": "E", "home_team": "E队", "away_team": "E客",
     "probabilities": {"home": 0.45, "draw": 0.25, "away": 0.30},
     "market_odds": {"home": 2.40, "draw": 3.10, "away": 2.80}, "single": 1},
]

RISKY = {
    "match_id": "R", "home_team": "异常", "away_team": "客",
    "blended_probabilities": {"home": 0.52, "draw": 0.24, "away": 0.24},
    "market_probabilities": {"home": 0.30, "draw": 0.35, "away": 0.35},
    "market_odds": {"home": 2.47, "draw": 3.10, "away": 3.20},
    "single": 0,
}

AC = {
    "match_id": "AC", "home_team": "AC米兰", "away_team": "桑德兰",
    "blended_probabilities": {"home": 0.598, "draw": 0.223, "away": 0.178},
    "market_probabilities": {"home": 0.60, "draw": 0.22, "away": 0.18},
    "market_odds": {"home": 1.57, "draw": 3.65, "away": 4.40},
    "single": 0,
}
OM = {
    "match_id": "OM", "home_team": "马赛", "away_team": "塞尔塔",
    "blended_probabilities": {"home": 0.553, "draw": 0.244, "away": 0.202},
    "market_probabilities": {"home": 0.56, "draw": 0.24, "away": 0.20},
    "market_odds": {"home": 1.80, "draw": 3.30, "away": 3.56},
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
    print("[10 元] 稳健 10，均衡 6，激进 2 + 8")
    aggregate = generate_portfolios(MATCHES, 10)
    check(aggregate["ok"] and len(aggregate["portfolios"]) == 3, "三档同时输出")
    stable, balanced, aggressive = aggregate["portfolios"]
    for scheme in (stable, balanced, aggressive):
        assert_scheme(scheme, 10)
    check(stable["total_stake"] == 10, "稳健型打满 10")
    check(stable["bets"][0]["type"] == "2串1", "稳健型是 2串1")
    check([leg["match_id"] for leg in stable["bets"][0]["legs"]][0] == "A", "稳健选最高胜率 A")
    check(all(leg["probability"] >= 0.55 for leg in stable["bets"][0]["legs"]), "稳健两场都≥55%")
    check(stable["bets"][0]["probability"] > 0.30, "稳健联合胜率 >30%")
    check(balanced["total_stake"] == 6 and len(balanced["bets"]) == 3, "均衡 3 注共 6 元")
    check(all(bet["stake"] == 2 for bet in balanced["bets"]), "均衡每注 2 元")
    check(all(bet["probability"] > 0.30 for bet in balanced["bets"]), "均衡每组联合 >30%")
    check([bet["type"] for bet in aggressive["bets"]] == ["单关", "2串1"], "激进 单关 + 2串1")
    check(aggressive["bets"][0]["stake"] == 2 and aggressive["bets"][1]["stake"] == 8, "激进 2 + 8")


def test_20_budget() -> None:
    print("[20 元] 稳健 20，均衡 6，激进 2 + 18")
    aggregate = generate_portfolios(MATCHES, 20)
    stable, balanced, aggressive = aggregate["portfolios"]
    check(stable["total_stake"] == 20 and stable["bets"][0]["stake"] == 20, "稳健 2串1 20")
    check(balanced["total_stake"] == 6, "均衡每注 2 元，共 6")
    check(aggressive["total_stake"] == 20 and aggressive["bets"][0]["stake"] == 2, "激进 2 + 18")


def test_two_and_one() -> None:
    print("[只有两场] 三档都有数字")
    aggregate = generate_portfolios(MATCHES[:2], 10)
    check(not aggregate["no_quality"], "两场有质量")
    for portfolio in aggregate["portfolios"]:
        check(portfolio["total_stake"] > 0, f"{portfolio['name']} 有投入")
    print("[只有一场] 空仓")
    empty = generate_portfolios(MATCHES[:1], 10)
    check(empty["no_quality"] is True, "质量不足")
    check(all(not p["bets"] for p in empty["portfolios"]), "三档空仓")


def test_no_single() -> None:
    print("[全部仅限串关] 不出单关")
    matches = []
    for match in MATCHES[:3]:
        item = dict(match)
        item["single"] = 0
        item["single_supported"] = False
        matches.append(item)
    aggregate = generate_portfolios(matches, 10)
    check(aggregate["auto_switch_parlay"] is True, "自动切换")
    check(aggregate["single_supported_count"] == 0, "单关场次 0")
    for portfolio in aggregate["portfolios"]:
        check(all(bet["type"] == "2串1" for bet in portfolio["bets"]), f"{portfolio['name']} 无单关")


def test_anomaly_and_high_prob() -> None:
    print("[异常比赛] 三档全部禁用")
    aggregate = generate_portfolios(MATCHES[:2] + [RISKY], 10)
    for portfolio in aggregate["portfolios"]:
        for bet in portfolio["bets"]:
            check(all(leg["match_id"] != "R" for leg in bet.get("legs", [])),
                  f"{portfolio['name']} 不含异常")
        check(portfolio.get("high_risk_stake", 0) == 0, f"{portfolio['name']} 无高风险")

    print("[高胜率低 EV] 米兰、马赛进入稳健")
    result = generate_portfolios([AC, OM, RISKY], 10)
    stable = result["portfolios"][0]
    check(stable["total_stake"] == 10, "稳健打满 10")
    labels = [leg["home_team"] for leg in stable["bets"][0]["legs"]]
    check(labels == ["AC米兰", "马赛"], "稳健选米兰 + 马赛")
    check(stable["bets"][0]["probability"] > 0.30, "联合胜率 >30%")
    for portfolio in result["portfolios"]:
        for bet in portfolio["bets"]:
            check(all(leg["match_id"] != "R" for leg in bet.get("legs", [])), "异常队不出现")


def test_legacy_and_invalid() -> None:
    print("[旧接口/非法预算]")
    matches = []
    for match in MATCHES[:3]:
        item = dict(match)
        item["single"] = 0
        item["single_supported"] = False
        matches.append(item)
    legacy = generate_portfolio(matches, 10, "2串1", "单关")
    check(legacy["ok"] and all(bet["type"] == "2串1" for bet in legacy["bets"]), "旧接口无单关")
    check(not generate_portfolios(MATCHES, 11)["ok"], "11 元拒绝")


def main() -> None:
    test_10_budget()
    test_20_budget()
    test_two_and_one()
    test_no_single()
    test_anomaly_and_high_prob()
    test_legacy_and_invalid()
    print("\nALL OPTIMIZER TESTS PASSED")


if __name__ == "__main__":
    main()
