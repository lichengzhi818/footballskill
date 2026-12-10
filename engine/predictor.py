"""独立预测引擎：Dixon-Coles 比分模型 + 市场融合。

全部使用纯函数，不定义类：
- 输入两队基本面特征（近 5 场进球/失球、主客场拆分、H2H）
- 输出主胜/平局/客胜的真实概率分布
- 与市场去水概率按 60/40 融合
- 只有模型概率与市场概率相差 >= 5 个百分点，才标记为高置信机会
"""

from __future__ import annotations

import json
import math
from typing import Any

MAX_GOALS = 10
DEFAULT_LEAGUE_HOME = 1.35
DEFAULT_LEAGUE_AWAY = 1.10
DEFAULT_RHO = -0.08
DEFAULT_SHRINKAGE = 0.55
MODEL_WEIGHT = 0.60
MARKET_WEIGHT = 0.40
EDGE_THRESHOLD = 0.05


def _num(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result if math.isfinite(result) else default


def _poisson(goals: int, lam: float) -> float:
    return math.exp(-lam) * lam ** goals / math.factorial(goals)


def _tau(home: int, away: int, lam_home: float, lam_away: float, rho: float) -> float:
    """Dixon-Coles 低比分修正。"""
    if home == 0 and away == 0:
        return 1.0 - lam_home * lam_away * rho
    if home == 0 and away == 1:
        return 1.0 + lam_home * rho
    if home == 1 and away == 0:
        return 1.0 + lam_away * rho
    if home == 1 and away == 1:
        return 1.0 - rho
    return 1.0


def score_matrix(
    lam_home: float,
    lam_away: float,
    rho: float = DEFAULT_RHO,
    max_goals: int = MAX_GOALS,
) -> list[list[float]]:
    """返回 (max_goals+1) x (max_goals+1) 的比分概率矩阵。"""
    lam_home = max(0.05, min(6.0, _num(lam_home, 1.35)))
    lam_away = max(0.05, min(6.0, _num(lam_away, 1.10)))
    matrix = []
    total = 0.0
    for home in range(max_goals + 1):
        row = []
        for away in range(max_goals + 1):
            value = (
                _poisson(home, lam_home)
                * _poisson(away, lam_away)
                * max(0.01, _tau(home, away, lam_home, lam_away, rho))
            )
            row.append(value)
            total += value
        matrix.append(row)
    if total <= 0:
        return matrix
    return [[value / total for value in row] for row in matrix]


def probabilities_from_matrix(matrix: list[list[float]]) -> dict[str, float]:
    home = draw = away = 0.0
    for h, row in enumerate(matrix):
        for a, value in enumerate(row):
            if h > a:
                home += value
            elif h == a:
                draw += value
            else:
                away += value
    total = home + draw + away
    if total <= 0:
        return {"home": 1 / 3, "draw": 1 / 3, "away": 1 / 3}
    return {"home": home / total, "draw": draw / total, "away": away / total}


def _split(features: dict, key: str, fallback: str) -> float:
    value = _num(features.get(key), -1.0)
    if value < 0:
        value = _num(features.get(fallback), 1.0)
    return max(0.15, value)


def predict_dixon_coles(
    home: dict,
    away: dict,
    league_home: float = DEFAULT_LEAGUE_HOME,
    league_away: float = DEFAULT_LEAGUE_AWAY,
    rho: float = DEFAULT_RHO,
    shrinkage: float = DEFAULT_SHRINKAGE,
    h2h: dict | None = None,
) -> dict[str, Any]:
    """基于两队特征计算 Dixon-Coles 概率。

    features 支持：
        gf_pg / ga_pg            近 5 场场均进球/失球
        home_gf_pg / home_ga_pg  主队主场拆分
        away_gf_pg / away_ga_pg  客队客场拆分

    小样本会向联赛均值收缩，避免 5 场样本直接推出极端概率。
    """
    league_home = max(0.4, _num(league_home, DEFAULT_LEAGUE_HOME))
    league_away = max(0.4, _num(league_away, DEFAULT_LEAGUE_AWAY))
    shrink = max(0.0, min(0.9, _num(shrinkage, DEFAULT_SHRINKAGE)))
    home_scored = _split(home, "home_gf_pg", "gf_pg")
    home_conceded = _split(home, "home_ga_pg", "ga_pg")
    away_scored = _split(away, "away_gf_pg", "gf_pg")
    away_conceded = _split(away, "away_ga_pg", "ga_pg")

    # 向联赛均值收缩；样本越少越保守。
    home_scored = home_scored * (1 - shrink) + league_home * shrink
    home_conceded = home_conceded * (1 - shrink) + league_away * shrink
    away_scored = away_scored * (1 - shrink) + league_away * shrink
    away_conceded = away_conceded * (1 - shrink) + league_home * shrink

    lam_home = home_scored * away_conceded / league_home
    lam_away = away_scored * home_conceded / league_away

    # H2H 只做温和修正（15%），避免小样本交锋记录盖过近期状态。
    h2h_matches = int(_num((h2h or {}).get("matches")))
    if h2h_matches >= 2:
        avg_total = _num((h2h or {}).get("avg_total"))
        if avg_total > 0:
            home_wins = _num((h2h or {}).get("home_wins"))
            away_wins = _num((h2h or {}).get("away_wins"))
            edge = (home_wins - away_wins) / max(1, h2h_matches)
            h2h_home = max(0.2, avg_total / 2 * (1 + 0.15 * edge))
            h2h_away = max(0.2, avg_total - h2h_home)
            lam_home = lam_home * 0.85 + h2h_home * 0.15
            lam_away = lam_away * 0.85 + h2h_away * 0.15

    lam_home = max(0.25, min(3.8, lam_home))
    lam_away = max(0.25, min(3.8, lam_away))

    matrix = score_matrix(lam_home, lam_away, rho=rho)
    probabilities = probabilities_from_matrix(matrix)
    return {
        "probabilities": probabilities,
        "lambda_home": round(lam_home, 4),
        "lambda_away": round(lam_away, 4),
        "rho": rho,
        "shrinkage": shrink,
        "h2h_matches": h2h_matches,
        "home_scored": round(home_scored, 4),
        "home_conceded": round(home_conceded, 4),
        "away_scored": round(away_scored, 4),
        "away_conceded": round(away_conceded, 4),
    }


def blend_probabilities(
    model: dict,
    market: dict,
    weight_model: float = MODEL_WEIGHT,
    weight_market: float = MARKET_WEIGHT,
) -> dict[str, float]:
    total_weight = weight_model + weight_market
    if total_weight <= 0:
        return {"home": 1 / 3, "draw": 1 / 3, "away": 1 / 3}
    weight_model /= total_weight
    weight_market /= total_weight
    blended = {
        key: weight_model * _num(model.get(key)) + weight_market * _num(market.get(key))
        for key in ("home", "draw", "away")
    }
    total = sum(blended.values())
    if total <= 0:
        return {"home": 1 / 3, "draw": 1 / 3, "away": 1 / 3}
    return {key: value / total for key, value in blended.items()}


def significant_edge(
    model: dict,
    market: dict,
    threshold: float = EDGE_THRESHOLD,
) -> dict[str, Any]:
    """返回最大偏差方向；abs(模型 - 市场) >= threshold 才算显著。"""
    best_key = "home"
    best_edge = 0.0
    for key in ("home", "draw", "away"):
        edge = _num(model.get(key)) - _num(market.get(key))
        if abs(edge) > abs(best_edge):
            best_key, best_edge = key, edge
    return {
        "key": best_key,
        "edge": best_edge,
        "significant": abs(best_edge) >= threshold,
    }


def value_pick(
    model: dict,
    market: dict,
    odds: dict,
    threshold: float = EDGE_THRESHOLD,
) -> dict[str, Any] | None:
    """只有在模型高于市场 >=5pp 且 EV >0 时，才返回高置信机会。"""
    best = None
    for key in ("home", "draw", "away"):
        edge = _num(model.get(key)) - _num(market.get(key))
        price = _num(odds.get(key))
        if edge < threshold or price <= 1:
            continue
        ev = _num(model.get(key)) * price - 1
        if ev <= 0:
            continue
        candidate = {"key": key, "edge": edge, "ev": ev, "probability": _num(model.get(key))}
        if best is None or candidate["ev"] > best["ev"]:
            best = candidate
    return best


def attach_predictions(
    rows: list[dict],
    fundamentals: dict,
    weight_model: float = MODEL_WEIGHT,
    weight_market: float = MARKET_WEIGHT,
    threshold: float = EDGE_THRESHOLD,
) -> list[dict]:
    """把 Dixon-Coles 概率、融合概率和显著 Edge 写进 probabilities.csv 行。"""
    matches = fundamentals.get("matches", fundamentals) if isinstance(fundamentals, dict) else {}
    output = []
    for row in rows:
        record = dict(row)
        match_id = str(record.get("match_id") or "")
        features = matches.get(match_id)
        if not features or not features.get("home") or not features.get("away"):
            output.append(record)
            continue
        prediction = predict_dixon_coles(features["home"], features["away"], h2h=features.get("h2h"))
        market = {
            "home": _num(record.get("home_win_prob")),
            "draw": _num(record.get("draw_prob")),
            "away": _num(record.get("away_win_prob")),
        }
        model = prediction["probabilities"]
        blended = blend_probabilities(model, market, weight_model, weight_market)
        edge = significant_edge(model, market, threshold)
        pick = value_pick(model, market, {
            "home": record.get("home_win"),
            "draw": record.get("draw"),
            "away": record.get("away_win"),
        }, threshold)
        record.update({
            "model_home_prob": round(model["home"], 6),
            "model_draw_prob": round(model["draw"], 6),
            "model_away_prob": round(model["away"], 6),
            "blend_home_prob": round(blended["home"], 6),
            "blend_draw_prob": round(blended["draw"], 6),
            "blend_away_prob": round(blended["away"], 6),
            "model_source": "dixon-coles",
            "model_edge": round(edge["edge"], 6),
            "model_edge_abs": round(abs(edge["edge"]), 6),
            "model_edge_key": edge["key"],
            "model_significant": "1" if edge["significant"] else "0",
            "model_pick": pick["key"] if pick else "",
            "model_pick_ev": round(pick["ev"], 6) if pick else "",
            "model_meta": json.dumps({
                "lambda_home": prediction["lambda_home"],
                "lambda_away": prediction["lambda_away"],
                "rho": prediction["rho"],
                "shrinkage": prediction["shrinkage"],
                "h2h_matches": prediction["h2h_matches"],
                "home_scored": prediction["home_scored"],
                "home_conceded": prediction["home_conceded"],
                "away_scored": prediction["away_scored"],
                "away_conceded": prediction["away_conceded"],
                "weight_model": weight_model,
                "weight_market": weight_market,
                "edge_threshold": threshold,
            }, ensure_ascii=False),
        })
        output.append(record)
    return output


def brier_score(probabilities: dict, outcome: str) -> float:
    return sum(
        (_num(probabilities.get(key)) - (1.0 if key == outcome else 0.0)) ** 2
        for key in ("home", "draw", "away")
    )


def log_loss(probabilities: dict, outcome: str) -> float:
    value = max(1e-9, _num(probabilities.get(outcome)))
    return -math.log(value)
