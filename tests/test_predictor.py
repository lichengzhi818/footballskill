"""Dixon-Coles 纯函数测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.predictor import (  # noqa: E402
    attach_predictions,
    blend_probabilities,
    decay_weight,
    latest_team_reset,
    predict_dixon_coles,
    score_matrix,
    significant_edge,
    value_pick,
    weighted_stats,
)


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    matrix = score_matrix(1.6, 1.1)
    total = sum(sum(row) for row in matrix)
    check(abs(total - 1) < 1e-9, "比分矩阵归一化")
    check(len(matrix) == 11 and len(matrix[0]) == 11, "比分矩阵维度正确")

    home = {"gf_pg": 1.8, "ga_pg": 0.9, "home_gf_pg": 2.0, "home_ga_pg": 0.8}
    away = {"gf_pg": 1.1, "ga_pg": 1.5, "away_gf_pg": 1.0, "away_ga_pg": 1.8}
    result = predict_dixon_coles(home, away)
    probs = result["probabilities"]
    check(abs(sum(probs.values()) - 1) < 1e-9, "DC 概率和为 1")
    check(result["lambda_home"] > result["lambda_away"], "主队预期进球更高")

    market = {"home": 0.50, "draw": 0.28, "away": 0.22}
    blended = blend_probabilities(probs, market)
    check(abs(sum(blended.values()) - 1) < 1e-9, "融合概率和为 1")
    check(blended["home"] > market["home"] * 0.99, "模型偏主胜时融合不反向下调")

    edge = significant_edge({"home": 0.58, "draw": 0.25, "away": 0.17}, market)
    check(edge["significant"] is True and edge["key"] == "home", "5pp 以上标记显著")
    pick = value_pick(
        {"home": 0.58, "draw": 0.25, "away": 0.17},
        market,
        {"home": 2.0, "draw": 3.2, "away": 3.8},
    )
    check(pick and pick["key"] == "home", "显著且 EV>0 才返回方向")

    fundamentals = {
        "matches": {
            "A": {
                "home": home,
                "away": away,
                "h2h": {"matches": 3, "home_wins": 2, "draws": 1, "away_wins": 0},
            }
        }
    }
    rows = [{
        "match_id": "A",
        "home_win": 2.0, "draw": 3.2, "away_win": 3.8,
        "home_win_prob": 0.50, "draw_prob": 0.28, "away_win_prob": 0.22,
    }]
    enriched = attach_predictions(rows, fundamentals)
    check(enriched[0]["model_source"] == "dixon-coles", "模型字段写入行")
    check(enriched[0]["model_meta"], "保存 lambda/特征元数据")

    print("[时间衰减] 近期比赛权重更高")
    check(abs(decay_weight(0, 90) - 1.0) < 1e-9, "当天权重 1")
    check(abs(decay_weight(90, 90) - 0.5) < 1e-9, "半衰期权重 0.5")
    games = [
        {"date": "2026-01-01", "venue": "home", "gf": 1, "ga": 0},
        {"date": "2026-03-25", "venue": "home", "gf": 3, "ga": 0},
    ]
    stats = weighted_stats(games, "2026-04-01", half_life_days=90)
    check(stats["effective_matches"] > 1.0, "有效样本按权重累计")
    check(stats["gf_pg"] > 2.0, "近期 3 球权重更高")

    print("[事件重置] 换帅后只用新比赛")
    events = [{
        "date": "2026-02-01", "team": "A队",
        "event_type": "manager_change", "detail": "新帅",
    }]
    reset = latest_team_reset(events, "A队")
    check(reset and reset["event_type"] == "manager_change", "识别换帅事件")
    after = weighted_stats(games, "2026-04-01", reset=reset, half_life_days=90)
    check(after["matches"] == 1 and abs(after["gf_pg"] - 3.0) < 1e-9, "换帅前比赛被排除")
    print("\nALL PREDICTOR TESTS PASSED")


if __name__ == "__main__":
    main()
