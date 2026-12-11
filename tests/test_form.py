"""近期状态 / 主客场修正测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.predictor import form_factor, predict_dixon_coles  # noqa: E402
from engine.optimizer import _edge_legs, get_profile  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def stats(w: int, d: int, l: int, gf: float, ga: float) -> dict:
    return {"matches": w + d + l, "w": w, "d": d, "l": l, "gf": gf, "ga": ga}


def main() -> None:
    hot = form_factor(stats(4, 1, 0, 10, 3))
    cold = form_factor(stats(0, 0, 5, 2, 12))
    check(hot > 1.02, "4胜1平上修")
    check(cold < 0.92, "5连败下修")

    base = {
        "gf_pg": 1.4, "ga_pg": 1.2, "matches": 10,
        "home_gf_pg": 1.5, "home_ga_pg": 1.1,
        "last5": stats(3, 1, 1, 8, 5),
        "venue_last5": stats(3, 1, 1, 8, 4),
    }
    away_good = {
        "gf_pg": 1.3, "ga_pg": 1.1, "matches": 10,
        "away_gf_pg": 1.3, "away_ga_pg": 1.0,
        "last5": stats(4, 1, 0, 10, 3),
        "venue_last5": stats(3, 0, 1, 6, 3),
    }
    away_bad = dict(away_good)
    away_bad["last5"] = stats(0, 0, 5, 2, 12)
    away_bad["venue_last5"] = stats(0, 0, 3, 1, 8)
    good = predict_dixon_coles(base, away_good)
    bad = predict_dixon_coles(base, away_bad)
    check(good["probabilities"]["away"] > bad["probabilities"]["away"], "客队状态差 -> 客胜概率下调")

    bad_match = {
        "match_id": "BAD", "home_team": "主", "away_team": "客",
        "blended_probabilities": {"home": 0.35, "draw": 0.21, "away": 0.44},
        "market_probabilities": {"home": 0.42, "draw": 0.28, "away": 0.30},
        "market_odds": {"home": 2.8, "draw": 3.4, "away": 2.2},
        "away_form_factor": 0.86,
        "single": 0,
    }
    assert any(not leg["is_home"] for leg in _edge_legs([bad_match], get_profile("balanced")))
    print("\nALL FORM TESTS PASSED")


if __name__ == "__main__":
    main()
