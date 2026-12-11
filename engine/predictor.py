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
from datetime import date, datetime, timedelta, timezone
from typing import Any

MAX_GOALS = 10
DEFAULT_LEAGUE_HOME = 1.35
DEFAULT_LEAGUE_AWAY = 1.10
DEFAULT_RHO = -0.08
DEFAULT_SHRINKAGE = 0.55
DEFAULT_HALF_LIFE_DAYS = 90.0
MODEL_WEIGHT = 0.60
MARKET_WEIGHT = 0.40
EDGE_THRESHOLD = 0.05
CN_TZ = timezone(timedelta(hours=8))
RESET_EVENTS = {"manager_change", "squad_reset", "promotion", "relegation"}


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


def as_date(value: Any) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    if not text:
        return None
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        return None


def decay_weight(days_ago: float, half_life_days: float = DEFAULT_HALF_LIFE_DAYS) -> float:
    """指数时间衰减：half_life 天后权重减半。"""
    if half_life_days <= 0:
        return 1.0
    return 0.5 ** (max(0.0, days_ago) / half_life_days)


def latest_team_reset(events: list[dict], team: str) -> dict | None:
    """返回球队最近一次结构性变化（换帅/阵容重置/升降级）。"""
    latest = None
    team_norm = str(team or "").strip().lower()
    for event in events or []:
        if str(event.get("team") or "").strip().lower() != team_norm:
            continue
        event_type = str(event.get("event_type") or "").strip().lower()
        if event_type not in RESET_EVENTS:
            continue
        event_date = as_date(event.get("date"))
        if event_date is None:
            continue
        if latest is None or event_date > latest["date"]:
            latest = {
                "date": event_date,
                "event_type": event_type,
                "detail": event.get("detail") or "",
            }
    return latest


def weighted_stats(
    games: list[dict],
    as_of: str | date | datetime,
    venue: str | None = None,
    limit: int = 30,
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
    reset: dict | None = None,
) -> dict | None:
    """按时间衰减计算球队近期攻防，而不是简单平均最近 5 场。"""
    cutoff = as_date(as_of)
    reset_date = reset["date"] if reset else None
    selected = []
    for game in games or []:
        game_date = as_date(game.get("date"))
        if game_date is None or cutoff is None or game_date > cutoff:
            continue
        if reset_date is not None and game_date <= reset_date:
            continue
        if venue is not None and game.get("venue") != venue:
            continue
        selected.append((game_date, game))
    selected.sort(key=lambda item: item[0], reverse=True)
    selected = selected[:limit]
    if not selected:
        return None

    weighted_gf = weighted_ga = 0.0
    total_weight = 0.0
    wins = draws = losses = 0
    for game_date, game in selected:
        days_ago = max(0, (cutoff - game_date).days) if cutoff else 0
        weight = decay_weight(days_ago, half_life_days)
        weighted_gf += weight * _num(game.get("gf"))
        weighted_ga += weight * _num(game.get("ga"))
        total_weight += weight
        if _num(game.get("gf")) > _num(game.get("ga")):
            wins += 1
        elif _num(game.get("gf")) == _num(game.get("ga")):
            draws += 1
        else:
            losses += 1
    if total_weight <= 0:
        return None
    return {
        "matches": len(selected),
        "effective_matches": round(total_weight, 2),
        "w": wins,
        "d": draws,
        "l": losses,
        "gf": round(weighted_gf, 3),
        "ga": round(weighted_ga, 3),
        "gf_pg": round(weighted_gf / total_weight, 4),
        "ga_pg": round(weighted_ga / total_weight, 4),
        "half_life_days": half_life_days,
        "reset_date": reset_date.isoformat() if reset_date else None,
        "reset_type": reset["event_type"] if reset else None,
    }


def weighted_team_features(
    games: list[dict],
    as_of: str | date | datetime,
    team: str | None = None,
    events: list[dict] | None = None,
    half_life_days: float = DEFAULT_HALF_LIFE_DAYS,
) -> dict | None:
    reset = latest_team_reset(events or [], team or "") if team else None
    overall = weighted_stats(games, as_of, half_life_days=half_life_days, reset=reset)
    if not overall:
        return None
    home = weighted_stats(games, as_of, "home", half_life_days=half_life_days, reset=reset)
    away = weighted_stats(games, as_of, "away", half_life_days=half_life_days, reset=reset)
    if home:
        overall["home_gf_pg"] = home["gf_pg"]
        overall["home_ga_pg"] = home["ga_pg"]
    if away:
        overall["away_gf_pg"] = away["gf_pg"]
        overall["away_ga_pg"] = away["ga_pg"]
    return overall


def form_factor(stats: dict | None) -> float:
    """近 5 场胜率 + 净胜球 -> 0.85~1.10 的攻防修正。"""
    if not isinstance(stats, dict):
        return 1.0
    count = int(_num(stats.get("matches"), 0))
    if count <= 0:
        return 1.0
    wins = _num(stats.get("w"))
    draws = _num(stats.get("d"))
    goals_for = _num(stats.get("gf"))
    goals_against = _num(stats.get("ga"))
    points_per_game = (wins * 3 + draws) / count
    goal_diff = (goals_for - goals_against) / count
    factor = 0.88 + 0.12 * (points_per_game / 3.0) + 0.03 * goal_diff
    return max(0.85, min(1.10, factor))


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
    effective_home = _num(home.get("effective_matches"), _num(home.get("matches"), 0.0))
    effective_away = _num(away.get("effective_matches"), _num(away.get("matches"), 0.0))
    effective = min(effective_home, effective_away) if effective_home and effective_away else 0.0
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

    # 近期状态与主客场特质：4胜1平上修，5连败下修。
    home_form = form_factor(home.get("last5"))
    away_form = form_factor(away.get("last5"))
    home_venue = form_factor(home.get("venue_last5"))
    away_venue = form_factor(away.get("venue_last5"))
    home_factor = 0.6 * home_form + 0.4 * home_venue
    away_factor = 0.6 * away_form + 0.4 * away_venue
    lam_home *= home_factor
    lam_away *= away_factor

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
        "effective_matches": round(effective, 2),
        "h2h_matches": h2h_matches,
        "home_scored": round(home_scored, 4),
        "home_conceded": round(home_conceded, 4),
        "away_scored": round(away_scored, 4),
        "away_conceded": round(away_conceded, 4),
        "form": {
            "home_last5": home.get("last5"),
            "away_last5": away.get("last5"),
            "home_venue_last5": home.get("venue_last5"),
            "away_venue_last5": away.get("venue_last5"),
            "home_factor": round(home_factor, 4),
            "away_factor": round(away_factor, 4),
        },
    }


def confidence_scale(confidence: float) -> float:
    """置信度分桶缩放：低置信度不放大模型。"""
    value = max(0.0, min(1.0, _num(confidence, 0.0)))
    if value < 0.30:
        return 0.0
    if value < 0.50:
        return 0.5
    if value < 0.70:
        return 0.8
    return 1.0


def adjust_for_news(
    probabilities: dict,
    home: dict,
    away: dict,
    confidence: float = 1.0,
) -> dict[str, float]:
    """按网页约定权重调整 AI 情报后的概率。

    伤停：none/minor/core/multiple -> 0/5/12/20%
    近况：up/stable/down -> +5/0/-5%
    动机：high/medium/low -> +6/0/-6%
    新闻：positive/neutral/negative -> +4/0/-4%
    """
    injury_penalty = {"none": 0.0, "minor": 0.05, "core": 0.12, "multiple": 0.20}
    form_delta = {"up": 0.05, "stable": 0.0, "down": -0.05}
    motivation_delta = {"high": 0.06, "medium": 0.0, "low": -0.06}
    news_delta = {"positive": 0.04, "neutral": 0.0, "negative": -0.04}

    def delta(item: dict) -> float:
        return (
            -injury_penalty.get(str(item.get("injury_impact") or "none"), 0.0)
            + form_delta.get(str(item.get("form_trend") or "stable"), 0.0)
            + motivation_delta.get(str(item.get("motivation") or "medium"), 0.0)
            + news_delta.get(str(item.get("news_sentiment") or "neutral"), 0.0)
        )

    dh, da = delta(home), delta(away)
    scale = confidence_scale(confidence)
    dh *= scale
    da *= scale
    if dh < 0 and da < 0:
        common = (dh + da) / 2
        dh -= common
        da -= common
    values = {key: max(1e-6, _num(probabilities.get(key))) for key in ("home", "draw", "away")}
    logs = {"home": math.log(values["home"]) + dh,
            "draw": math.log(values["draw"]),
            "away": math.log(values["away"]) + da}
    top = max(logs.values())
    exp = {key: math.exp(value - top) for key, value in logs.items()}
    total = sum(exp.values())
    return {key: exp[key] / total for key in ("home", "draw", "away")}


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
                "effective_matches": prediction["effective_matches"],
                "h2h_matches": prediction["h2h_matches"],
                "home_scored": prediction["home_scored"],
                "home_conceded": prediction["home_conceded"],
                "away_scored": prediction["away_scored"],
                "away_conceded": prediction["away_conceded"],
                "form": prediction.get("form"),
                "home_reset": features["home"].get("reset_date"),
                "away_reset": features["away"].get("reset_date"),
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
