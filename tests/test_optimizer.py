"""模型优势（Edge）推荐机制测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.optimizer import generate_portfolio, generate_portfolios  # noqa: E402

# 模型高于市场 3pp 以上，允许微负 EV。
MATCHES = [
    {"match_id": "A", "home_team": "A队", "away_team": "A客",
     "blended_probabilities": {"home": 0.60, "draw": 0.22, "away": 0.18},
     "market_probabilities": {"home": 0.50, "draw": 0.27, "away": 0.23},
     "market_odds": {"home": 1.75, "draw": 3.30, "away": 4.20}, "single": 0},
    {"match_id": "B", "home_team": "B队", "away_team": "B客",
     "blended_probabilities": {"home": 0.55, "draw": 0.24, "away": 0.21},
     "market_probabilities": {"home": 0.50, "draw": 0.27, "away": 0.23},
     "market_odds": {"home": 1.75, "draw": 3.20, "away": 3.60}, "single": 0},
    {"match_id": "C", "home_team": "C队", "away_team": "C客",
     "blended_probabilities": {"home": 0.56, "draw": 0.22, "away": 0.22},
     "market_probabilities": {"home": 0.48, "draw": 0.27, "away": 0.25},
     "market_odds": {"home": 1.80, "draw": 3.10, "away": 3.30}, "single": 0},
]

ANOMALY = {
    "match_id": "R", "home_team": "异常", "away_team": "客",
    "blended_probabilities": {"home": 0.62, "draw": 0.20, "away": 0.18},
    "market_probabilities": {"home": 0.30, "draw": 0.35, "away": 0.35},
    "market_odds": {"home": 2.40, "draw": 3.10, "away": 3.20}, "single": 0,
}


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def even(value: int) -> bool:
    return value >= 2 and value % 2 == 0


def assert_scheme(result: dict, budget: int) -> None:
    check(result["ok"], "组合 ok")
    check(result["total_stake"] <= budget, "不超预算")
    check(result["remaining"] == budget - result["total_stake"], "剩余正确")
    check(all(even(bet["stake"]) for bet in result["bets"]), "2 元整数倍")


def test_10() -> None:
    print("[10 元] 稳健 3串3，均衡全仓，激进兜底")
    aggregate = generate_portfolios(MATCHES, 10)
    check(aggregate["ok"] and len(aggregate["portfolios"]) == 3, "三档输出")
    stable, balanced, aggressive = aggregate["portfolios"]
    for scheme in (stable, balanced, aggressive):
        assert_scheme(scheme, 10)
    check(stable["total_stake"] == 6 and len(stable["bets"]) == 3, "稳健 3 注各 2 元")
    check(all(bet["stake"] == 2 for bet in stable["bets"]), "稳健每注 2")
    check(all(bet["ev"] >= -0.10 for bet in stable["bets"]), "稳健 EV 不低于 -10%")
    check(balanced["total_stake"] == 10 and len(balanced["bets"]) == 1, "均衡 2 场全仓")
    check(balanced["bets"][0]["type"] == "2串1", "均衡是 2串1")
    check(aggressive["total_stake"] == 10, "激进花完 10")
    check(all(bet["type"] == "2串1" for bet in aggressive["bets"]), "无单关时激进 2串1")


def test_20() -> None:
    print("[20 元] 稳健固定 6，均衡全仓 20，激进 20")
    aggregate = generate_portfolios(MATCHES, 20)
    stable, balanced, aggressive = aggregate["portfolios"]
    check(stable["total_stake"] == 6, "稳健仍 3 注各 2")
    check(balanced["total_stake"] == 20, "均衡全仓 20")
    check(balanced["bets"][0]["stake"] == 20, "均衡 2串1 20")
    check(aggressive["total_stake"] == 20, "激进 20")


def test_edges_and_floor() -> None:
    print("[模型优势] 只选 Edge ≥3pp")
    aggregate = generate_portfolios(MATCHES, 10)
    for portfolio in aggregate["portfolios"]:
        for bet in portfolio["bets"]:
            for leg in bet.get("legs", []):
                check(leg.get("edge", 0) >= 0.03, "每条腿 Edge ≥3pp")

    print("[异常] 三档全部排除")
    risky = generate_portfolios(MATCHES + [ANOMALY], 10)
    for portfolio in risky["portfolios"]:
        for bet in portfolio["bets"]:
            check(all(leg["match_id"] != "R" for leg in bet.get("legs", [])), "无异常队")

    print("[EV 地板] 联合 EV < -10% 不推荐")
    bad = []
    for match in MATCHES:
        item = dict(match)
        item["market_odds"] = {
            "home": 1.40, "draw": 3.30, "away": 4.20,
        }
        bad.append(item)
    result = generate_portfolios(bad, 10)
    check(result["no_quality"] is True, "低 EV 组合被拒绝")


def test_single_and_legacy() -> None:
    print("[单关标记] 有单关时激进 2+8")
    with_single = []
    for index, match in enumerate(MATCHES):
        item = dict(match)
        item["single"] = 1 if index == 0 else 0
        with_single.append(item)
    aggressive = generate_portfolios(with_single, 10)["portfolios"][2]
    check([bet["type"] for bet in aggressive["bets"]] == ["单关", "2串1"], "单关 + 2串1")
    check(aggressive["bets"][0]["stake"] == 2, "单关 2 元")

    print("[旧接口] 全无单关自动 2串1")
    legacy = generate_portfolio(MATCHES, 10, "2串1", "单关")
    check(legacy["ok"] and all(bet["type"] == "2串1" for bet in legacy["bets"]), "旧接口无单关")


def test_reasons() -> None:
    print("[推荐理由] 每个方案带模型/赔率/状态解释")
    aggregate = generate_portfolios(MATCHES, 10)
    for portfolio in aggregate["portfolios"]:
        for bet in portfolio["bets"]:
            check(bool(bet.get("reasons")), f"{portfolio['name']} 有推荐理由")
            check(all("模型" in reason for reason in bet["reasons"]), "理由包含模型概率")
            if len(bet.get("legs", [])) >= 2:
                check(len(bet["reasons"]) >= 2, "2串1 两场理由分别列出")


def main() -> None:
    test_10()
    test_20()
    test_edges_and_floor()
    test_single_and_legacy()
    test_reasons()
    print("\nALL OPTIMIZER TESTS PASSED")


if __name__ == "__main__":
    main()
