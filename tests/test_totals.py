"""大小球概率与 2串1 跨场隔离测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.optimizer import _edge_legs, evaluate_exact_goals, generate_portfolios, get_profile  # noqa: E402
from engine.totals import total_goals_probabilities  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def match(match_id: str, home: str, away: str, *, wdl: bool, totals: bool) -> dict:
    return {
        "match_id": match_id,
        "home_team": home,
        "away_team": away,
        "single": 0,
        "probabilities": {"home": 0.40, "draw": 0.25, "away": 0.35},
        "market_probabilities": {"home": 0.50, "draw": 0.28, "away": 0.35},
        "blended_probabilities": {
            "home": 0.60 if wdl else 0.35,
            "draw": 0.20,
            "away": 0.20 if wdl else 0.45,
        },
        "market_odds": {"home": 1.8, "draw": 3.3, "away": 3.9},
        "totals_probabilities": {"over25": 0.60 if totals else 0.45, "under25": 0.38 if totals else 0.55},
        "totals_market_probabilities": {"over25": 0.50, "under25": 0.50},
        "totals_odds": {"over25": 2.0, "under25": 1.9},
        "home_form_factor": 1.02,
        "away_form_factor": 1.0,
    }


def main() -> None:
    probs = total_goals_probabilities(1.5, 1.1)
    check(abs(sum(probs[key] for key in ("0", "1", "2", "3", "4", "5", "6", "7+")) - 1.0) < 1e-6, "总进球 0-5+ 概率和为 1")
    check(abs(probs["over25"] + probs["under25"] - 1.0) < 1e-6, "大小 2.5 概率互补")
    check("7+" in probs, "总进球包含 7+")

    manual = evaluate_exact_goals(
        {"0": 0.05, "1": 0.10, "2": 0.25, "3": 0.20},
        {"0": 5.0, "1": 4.0, "2": 4.5, "3": 4.0},
        bankroll=1000,
        risk="balanced",
    )
    check(manual["best"]["goals"] == "2", "手动赔率找出最高 EV 的 2 球")
    check(manual["best"]["stake"] >= 2, "给出建议投入金额")

    exact_match = match("3", "E", "F", wdl=False, totals=False)
    exact_match.update({
        "blended_probabilities": {"home": 0.30, "draw": 0.25, "away": 0.45},
        "market_probabilities": {"home": 0.35, "draw": 0.28, "away": 0.37},
        "best_exact_goals": "2", "best_exact_goals_prob": 0.30,
        "best_exact_goals_odds": 4.0,
        "totals_probabilities": {"over25": 0.40, "under25": 0.60},
        "totals_market_probabilities": {"over25": 0.40, "under25": 0.60},
        "totals_odds": {"over25": 1.8, "under25": 2.1},
    })
    exact_legs = _edge_legs([exact_match], get_profile("balanced"))
    check(any(leg.get("is_exact") for leg in exact_legs), "正 EV 精准进球数进入候选池")

    matches = [
        match("1", "A", "B", wdl=True, totals=False),
        match("2", "C", "D", wdl=False, totals=True),
    ]
    portfolios = generate_portfolios(matches, 10)["portfolios"]
    legs = [
        leg for portfolio in portfolios for bet in portfolio["bets"]
        for leg in bet.get("legs", [])
    ]
    check(any(not leg.get("is_totals") for leg in legs), "方案包含胜平负")
    check(any(leg.get("is_totals") for leg in legs), "方案包含大小球")
    for portfolio in portfolios:
        for bet in portfolio["bets"]:
            ids = [leg["match_id"] for leg in bet.get("legs", [])]
            check(len(ids) == len(set(ids)), "2串1 不含同场胜平负+大小球")
    print("\nALL TOTALS TESTS PASSED")


if __name__ == "__main__":
    main()
