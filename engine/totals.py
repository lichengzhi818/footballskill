"""大小球 2.5：泊松总进球概率 + ESPN/体彩备用赔率。"""

from __future__ import annotations

import json
import math
from datetime import datetime
from typing import Any

import httpx

OUTCOMES = ("home", "draw", "away")


def poisson_pmf(k: int, lam: float) -> float:
    return math.exp(-lam) * lam ** k / math.factorial(k)


def total_goals_probabilities(lambda_home: float, lambda_away: float) -> dict[str, float]:
    """总进球 0,1,2,3,4,5+ 及大小 2.5 概率。"""
    buckets = {0: 0.0, 1: 0.0, 2: 0.0, 3: 0.0, 4: 0.0, 5: 0.0, 6: 0.0, 7: 0.0}
    for home_goals in range(0, 13):
        for away_goals in range(0, 13):
            probability = poisson_pmf(home_goals, lambda_home) * poisson_pmf(away_goals, lambda_away)
            total = home_goals + away_goals
            buckets[min(7, total)] += probability
    under = buckets[0] + buckets[1] + buckets[2]
    over = max(0.0, 1.0 - under)
    return {
        "0": round(buckets[0], 6), "1": round(buckets[1], 6),
        "2": round(buckets[2], 6), "3": round(buckets[3], 6),
        "4": round(buckets[4], 6), "5": round(buckets[5], 6),
        "6": round(buckets[6], 6), "7+": round(buckets[7], 6),
        "over25": round(over, 6), "under25": round(under, 6),
    }


def _decimal(value: Any) -> float | None:
    raw = str(value).strip()
    sign = raw[:1]
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    if sign == "+":
        return round(1 + number / 100, 4)
    if sign == "-":
        return round(1 + 100 / abs(number), 4)
    if number > 1:
        return number
    return None


def _scoreboard(league: str, day: str, cache: dict) -> list[dict]:
    key = f"{league}:{day}"
    if key in cache:
        return cache[key]
    try:
        response = httpx.get(
            f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard",
            params={"dates": day.replace("-", "")},
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            timeout=25.0,
            follow_redirects=True,
            trust_env=False,
        )
        response.raise_for_status()
        events = response.json().get("events") or []
    except Exception:
        events = []
    cache[key] = events
    return events


def _team_name(competitor: dict) -> str:
    team = competitor.get("team") or {}
    return str(team.get("displayName") or team.get("name") or "").strip().lower()


def _espn_totals(data: dict, day: str, cache: dict) -> tuple[float, float, str] | None:
    league = str((data.get("home") or {}).get("league") or "")
    home_name = str((data.get("home") or {}).get("team") or "").strip().lower()
    away_name = str((data.get("away") or {}).get("team") or "").strip().lower()
    if not league or not home_name or not away_name:
        return None
    for event in _scoreboard(league, day, cache):
        competition = (event.get("competitions") or [{}])[0]
        teams = competition.get("competitors") or []
        names = [_team_name(item) for item in teams]
        if home_name not in names or away_name not in names:
            continue
        for odds in competition.get("odds") or []:
            total = odds.get("total") or {}
            over = (total.get("over") or {}).get("close") or {}
            under = (total.get("under") or {}).get("close") or {}
            line = str(over.get("line") or odds.get("overUnder") or "")
            if "2.5" not in line and str(odds.get("overUnder")) != "2.5":
                continue
            over_price = _decimal(over.get("odds"))
            under_price = _decimal(under.get("odds"))
            if over_price and under_price:
                return over_price, under_price, "espn"
    return None


def attach_totals(rows: list[dict], fundamentals: dict, date_str: str) -> list[dict]:
    matches = fundamentals.get("matches", fundamentals) if isinstance(fundamentals, dict) else {}
    cache: dict = {}
    for row in rows:
        data = matches.get(str(row.get("match_id")))
        if not data:
            continue
        meta = {}
        try:
            meta = json.loads(row.get("model_meta") or "{}")
        except (TypeError, json.JSONDecodeError):
            meta = {}
        lambda_home = float(meta.get("lambda_home") or 0)
        lambda_away = float(meta.get("lambda_away") or 0)
        if lambda_home <= 0 or lambda_away <= 0:
            continue
        probabilities = total_goals_probabilities(lambda_home, lambda_away)
        exact_keys = ("0", "1", "2", "3", "4", "5", "6", "7+")
        exact_odds = {
            key: round(1.0 / (max(1e-6, probabilities[key]) * 1.05), 2)
            for key in exact_keys
        }
        best_exact = max(exact_keys, key=lambda key: probabilities[key])
        best_exact_prob = probabilities[best_exact]
        best_exact_odds = exact_odds[best_exact]
        best_exact_ev = best_exact_prob * best_exact_odds - 1
        espn = _espn_totals(data, date_str, cache)
        if espn:
            over_odds, under_odds, source = espn
        else:
            # 无真实大小球市场时，用模型公平赔率加 5% 水位，明确标记 model_fair。
            over_odds = round(1.0 / (probabilities["over25"] * 1.05), 2)
            under_odds = round(1.0 / (probabilities["under25"] * 1.05), 2)
            source = "model_fair"
        raw_over = 1.0 / over_odds
        raw_under = 1.0 / under_odds
        total = raw_over + raw_under
        market_over = raw_over / total
        market_under = raw_under / total
        over_edge = probabilities["over25"] - market_over
        under_edge = probabilities["under25"] - market_under
        if over_edge >= 0.03 and probabilities["over25"] >= 0.40:
            recommendation = "推荐：大 2.5 球"
        elif under_edge >= 0.03 and probabilities["under25"] >= 0.40:
            recommendation = "推荐：小 2.5 球"
        else:
            recommendation = ""
        row.update({
            "over25_prob": probabilities["over25"],
            "under25_prob": probabilities["under25"],
            "total_goals_probabilities": json.dumps(
                {key: probabilities[key] for key in ("0", "1", "2", "3", "4", "5", "6", "7+")},
                ensure_ascii=False,
            ),
            "exact_goals_odds": json.dumps(exact_odds, ensure_ascii=False),
            "best_exact_goals": best_exact,
            "best_exact_goals_prob": round(best_exact_prob, 6),
            "best_exact_goals_odds": best_exact_odds,
            "best_exact_goals_ev": round(best_exact_ev, 6),
            "over25_odds": over_odds,
            "under25_odds": under_odds,
            "totals_market_over": round(market_over, 6),
            "totals_market_under": round(market_under, 6),
            "totals_recommendation": recommendation,
            "totals_source": source,
        })
    return rows
