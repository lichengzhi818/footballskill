"""单关 / 串关资金优化器。

设计口径：
- 每场比赛只取模型 EV 最高的一个方向；
- 单关只保留 EV > 0 的场次；
- 串关要求同一场比赛不能重复，联合概率相乘、联合赔率相乘；
- 每注最低 2 元，预算按整数元分配；
- 先按凯利权重分配，再保证每注至少 2 元。

matches 元素至少包含：
    match_id, home_team, away_team, probabilities{home,draw,away},
    market_odds{home,draw,away}
EV 由 model probability × market odds − 1 计算，不直接信任外部 ev 字段。
"""

from __future__ import annotations

import itertools
import math
import re
from typing import Any

OUTCOME_KEYS = ("home", "draw", "away")
OUTCOME_LABELS = {"home": "主胜", "draw": "平局", "away": "客胜"}
MIN_STAKE = 2
MAX_KELLY = 0.25
DEFAULT_TOP_N = 5


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _best_leg(match: dict) -> dict | None:
    """从一场比赛里选模型 EV 最高且为正的方向。"""
    probabilities = match.get("probabilities") or {}
    odds = match.get("market_odds") or {}
    best = None
    for key in OUTCOME_KEYS:
        prob = _number(probabilities.get(key))
        price = _number(odds.get(key))
        if prob is None or price is None:
            continue
        if not (0 < prob < 1 and price > 1):
            continue
        ev = prob * price - 1
        if ev <= 0:
            continue
        kelly = min(MAX_KELLY, ev / (price - 1))
        if kelly <= 0:
            continue
        candidate = {
            "match_id": str(match.get("match_id", "")),
            "home_team": match.get("home_team", ""),
            "away_team": match.get("away_team", ""),
            "outcome": key,
            "outcome_label": OUTCOME_LABELS[key],
            "probability": prob,
            "odds": price,
            "expected_return": prob * price,
            "ev": ev,
            "kelly": kelly,
        }
        if best is None or candidate["ev"] > best["ev"]:
            best = candidate
    return best


def _parse_budget(budget: Any) -> int:
    value = _number(budget)
    if value is None:
        raise ValueError("投资金额必须是数字")
    amount = int(math.floor(value))
    if amount < MIN_STAKE:
        raise ValueError(f"投资金额至少 {MIN_STAKE} 元")
    return amount


def _parse_parlay(parlay_type: str | None) -> int:
    match = re.search(r"(\d+)\s*串\s*1", str(parlay_type or ""))
    if not match:
        raise ValueError("串关玩法应形如 2串1、3串1、4串1")
    size = int(match.group(1))
    if size < 2:
        raise ValueError("串关至少 2 场")
    return size


def _allocate(candidates: list[dict], budget: int) -> list[dict]:
    """按凯利权重分配整数预算，并保证每注 >= 2 元。"""
    if not candidates:
        return []
    max_count = min(len(candidates), budget // MIN_STAKE)
    if max_count <= 0:
        return []
    selected = candidates[:max_count]
    stakes = [MIN_STAKE] * len(selected)
    remaining = budget - MIN_STAKE * len(selected)

    if remaining > 0:
        weights = [max(0.0, item.get("kelly", 0.0)) for item in selected]
        total_weight = sum(weights)
        if total_weight <= 0:
            weights = [1.0] * len(selected)
            total_weight = float(len(selected))
        raw = [remaining * weight / total_weight for weight in weights]
        additions = [int(math.floor(value)) for value in raw]
        left = remaining - sum(additions)
        order = sorted(
            range(len(selected)),
            key=lambda index: (raw[index] - additions[index], selected[index]["ev"]),
            reverse=True,
        )
        for index in order[:left]:
            additions[index] += 1
        for index, addition in enumerate(additions):
            stakes[index] += addition

    for item, stake in zip(selected, stakes):
        item["stake"] = int(stake)
    return selected


def _result(
    mode: str,
    parlay_type: str,
    budget: int,
    bets: list[dict],
    note: str,
) -> dict:
    total_stake = sum(int(bet["stake"]) for bet in bets)
    expected_profit = sum(
        float(bet["stake"]) * float(bet["ev"]) for bet in bets
    )
    potential_return = sum(
        float(bet["stake"]) * float(bet["odds"]) for bet in bets
    )
    return {
        "ok": True,
        "mode": mode,
        "parlay_type": parlay_type,
        "budget": budget,
        "bets": bets,
        "total_stake": total_stake,
        "remaining": budget - total_stake,
        "expected_profit": round(expected_profit, 2),
        "potential_return": round(potential_return, 2),
        "note": note,
    }


def _error(message: str, mode: str = "", parlay_type: str = "", budget: int = 0) -> dict:
    return {
        "ok": False,
        "error": message,
        "mode": mode,
        "parlay_type": parlay_type,
        "budget": budget,
        "bets": [],
        "total_stake": 0,
        "remaining": budget,
        "expected_profit": 0,
        "potential_return": 0,
        "note": "2 元起投；预算不足时优先保留 EV 最高的方案。",
    }


def generate_portfolio(
    matches: list[dict],
    budget: Any,
    parlay_type: str = "2串1",
    mode: str = "单关",
    top_n: int = DEFAULT_TOP_N,
) -> dict:
    """生成单关或串关的资金分配方案。

    参数：
        matches: 比赛列表，包含模型概率与竞彩赔率
        budget: 总预算（元），最低 2 元
        parlay_type: 串关玩法，如 2串1 / 3串1 / 4串1
        mode: "单关" 或 "串关"
        top_n: 串关最多展示前 N 个组合
    """
    normalized_mode = str(mode or "单关").strip()
    if normalized_mode in {"single", "单关"}:
        normalized_mode = "单关"
    elif normalized_mode in {"parlay", "串关"}:
        normalized_mode = "串关"
    else:
        return _error("mode 只能是 单关 或 串关", str(mode), parlay_type)

    try:
        amount = _parse_budget(budget)
    except ValueError as exc:
        return _error(str(exc), normalized_mode, parlay_type)

    if not isinstance(matches, list):
        return _error("matches 必须是数组", normalized_mode, parlay_type, amount)

    candidates = []
    seen = set()
    for match in matches:
        if not isinstance(match, dict):
            continue
        leg = _best_leg(match)
        if not leg:
            continue
        if leg["match_id"] in seen:
            continue
        seen.add(leg["match_id"])
        candidates.append(leg)
    candidates.sort(key=lambda item: item["ev"], reverse=True)

    if not candidates:
        return _error("没有 EV > 0 的比赛，建议空仓", normalized_mode, parlay_type, amount)

    if normalized_mode == "单关":
        bets = _allocate(candidates, amount)
        if not bets:
            return _error("预算不足以覆盖最低 2 元投注", normalized_mode, parlay_type, amount)
        for bet in bets:
            bet["type"] = "单关"
        return _result(
            "单关",
            "单关",
            amount,
            bets,
            "单关每场只取 EV 最高方向；每注最低 2 元；按凯利权重分配整数预算。",
        )

    try:
        size = _parse_parlay(parlay_type)
    except ValueError as exc:
        return _error(str(exc), normalized_mode, parlay_type, amount)

    if len(candidates) < size:
        return _error(
            f"正 EV 比赛只有 {len(candidates)} 场，不足以组成 {size}串1",
            normalized_mode,
            parlay_type,
            amount,
        )

    combos = []
    for group in itertools.combinations(candidates, size):
        probability = 1.0
        odds = 1.0
        for leg in group:
            probability *= leg["probability"]
            odds *= leg["odds"]
        expected_return = probability * odds
        ev = expected_return - 1
        if ev <= 0:
            continue
        kelly = min(MAX_KELLY, ev / (odds - 1)) if odds > 1 else 0.0
        combos.append({
            "type": f"{size}串1",
            "legs": [
                {
                    "match_id": leg["match_id"],
                    "home_team": leg["home_team"],
                    "away_team": leg["away_team"],
                    "outcome": leg["outcome"],
                    "outcome_label": leg["outcome_label"],
                    "odds": round(leg["odds"], 4),
                    "probability": round(leg["probability"], 6),
                    "ev": round(leg["ev"], 6),
                }
                for leg in group
            ],
            "probability": round(probability, 8),
            "odds": round(odds, 4),
            "expected_return": round(expected_return, 6),
            "ev": round(ev, 6),
            "kelly": kelly,
        })

    if not combos:
        return _error("没有正 EV 的串关组合", normalized_mode, parlay_type, amount)

    combos.sort(key=lambda item: item["ev"], reverse=True)
    limit = max(1, min(int(top_n), amount // MIN_STAKE, len(combos)))
    chosen = combos[:limit]
    bets = _allocate(chosen, amount)
    if not bets:
        return _error("预算不足以覆盖最低 2 元投注", normalized_mode, parlay_type, amount)
    for bet in bets:
        bet["type"] = f"{size}串1"
        bet["legs"] = bet.pop("legs", [])
    return _result(
        "串关",
        f"{size}串1",
        amount,
        bets,
        f"{size}串1 不同比赛组合，联合概率/赔率相乘；展示 EV 最高的前 {limit} 组。",
    )
