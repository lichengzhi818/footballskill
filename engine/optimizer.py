"""单关 / 串关 / 混合资金优化器（集中资金版）。

核心口径：
- 每场比赛只取模型 EV 最高的方向；
- 单关按 “EV × 模型概率” 排序，只取前 1~3 场，不平均铺满；
- 用凯利权重决定相对仓位，单注金额必须是 2 元的整数倍；
- 不强行花完预算，剩余资金保留；
- 若推荐全部是平局，平局总仓位最多占总预算 50%；
- 串关要求同一场比赛不能重复，联合概率/赔率相乘；
- 混合 = 70% 单关 + 30% 串关。
"""

from __future__ import annotations

import itertools
import math
import re
from typing import Any

try:
    from engine.risk import OPTIMIZER_CONFIG, RISK_PROFILES, circuit_breaker, get_profile
except ModuleNotFoundError:  # 支持从 engine/ 目录直接运行
    from risk import OPTIMIZER_CONFIG, RISK_PROFILES, circuit_breaker, get_profile

OUTCOME_KEYS = ("home", "draw", "away")
OUTCOME_LABELS = {"home": "主胜", "draw": "平局", "away": "客胜"}
TOTALS_KEYS = ("over25", "under25")
TOTALS_LABELS = {"over25": "大 2.5 球", "under25": "小 2.5 球"}
MIN_STAKE = 2
SMALL_BUDGET_LIMIT = 50
MAX_KELLY = 0.25
MIN_KELLY = 0.02
MAX_BETS = 3
DEFAULT_TOP_N = 5
MAX_MODEL_EV = float(OPTIMIZER_CONFIG.get("max_model_ev", 0.30))
MAX_MODEL_EDGE = float(OPTIMIZER_CONFIG.get("max_model_edge", 0.15))
HIGH_ODDS = float(OPTIMIZER_CONFIG.get("high_odds", 5.0))
HIGH_ODDS_MIN_PROB = float(OPTIMIZER_CONFIG.get("high_odds_min_probability", 0.30))
MIN_RECOMMEND_EDGE = float(OPTIMIZER_CONFIG.get("min_edge", 0.03))
MIN_RECOMMEND_PROB = float(OPTIMIZER_CONFIG.get("min_probability", 0.40))
MIN_COMBINED_PROB = float(OPTIMIZER_CONFIG.get("min_combined_probability", 0.30))
MIN_COMBINED_EV = float(OPTIMIZER_CONFIG.get("min_combined_ev", -0.10))


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _even_floor(value: float) -> int:
    """向下取到 2 元的整数倍。"""
    return max(0, int(math.floor(value / 2)) * 2)


def _score(leg: dict) -> float:
    """排序分：EV 与模型概率共同决定，避免只看赔率。"""
    return float(leg["ev"]) * (0.5 + float(leg["probability"]))


def _guard_reasons(prob: float, market_prob: float, price: float, ev: float) -> list[str]:
    reasons = []
    if ev > MAX_MODEL_EV:
        reasons.append("EV>30%")
    if market_prob > 0 and prob - market_prob > MAX_MODEL_EDGE:
        reasons.append("模型-市场>15pp")
    if price > HIGH_ODDS and prob <= HIGH_ODDS_MIN_PROB:
        reasons.append("高赔率低概率")
    return reasons


def _legs_for_match(
    match: dict,
    min_ev: float = 0.0,
    include_risky: bool = False,
) -> list[dict]:
    """一场比赛里所有 EV 超过档位阈值的可考虑方向。"""
    model_probs = (
        match.get("news_adjusted_probabilities")
        or match.get("blended_probabilities")
        or match.get("model_probabilities")
        or match.get("probabilities")
        or {}
    )
    market_probs = match.get("market_probabilities") or match.get("probabilities") or {}
    odds = match.get("market_odds") or {}
    legs = []
    for key in OUTCOME_KEYS:
        prob = _number(model_probs.get(key))
        market_prob = _number(market_probs.get(key))
        price = _number(odds.get(key))
        if prob is None or price is None:
            continue
        if not (0 < prob < 1 and price > 1):
            continue
        ev = prob * price - 1
        if ev <= min_ev:
            continue
        reasons = _guard_reasons(prob, market_prob or 0.0, price, ev)
        if reasons and not include_risky:
            continue
        kelly = min(MAX_KELLY, ev / (price - 1))
        if kelly < MIN_KELLY:
            continue
        legs.append({
            "match_id": str(match.get("match_id", "")),
            "home_team": match.get("home_team", ""),
            "away_team": match.get("away_team", ""),
            "outcome": key,
            "outcome_label": OUTCOME_LABELS[key],
            "probability": prob,
            "market_probability": market_prob or 0.0,
            "odds": price,
            "expected_return": prob * price,
            "ev": ev,
            "kelly": kelly,
            "score": _score({"ev": ev, "probability": prob}),
            "high_risk": bool(reasons),
            "risk_reasons": reasons,
        })
    legs.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    return legs


def _best_leg(match: dict) -> dict | None:
    legs = _legs_for_match(match)
    return legs[0] if legs else None

def _parse_budget(budget: Any) -> int:
    value = _number(budget)
    if value is None:
        raise ValueError("投资金额必须是数字")
    amount = int(math.floor(value))
    if amount < MIN_STAKE:
        raise ValueError(f"投资金额至少 {MIN_STAKE} 元")
    if amount % MIN_STAKE:
        raise ValueError("投资金额必须是 2 元的整数倍")
    return amount


def _parse_parlay(parlay_type: str | None) -> int:
    match = re.search(r"(\d+)\s*串\s*1", str(parlay_type or ""))
    if not match:
        raise ValueError("串关玩法应形如 2串1、3串1、4串1")
    size = int(match.group(1))
    if size < 2:
        raise ValueError("串关至少 2 场")
    return size


def _max_bets(budget: int, risk_cfg: dict | None = None) -> int:
    """预算越大，允许的精品注数越多；档位决定硬上限。"""
    cfg = risk_cfg or get_profile("balanced")
    return min(int(cfg["max_bets"]), max(1, budget // 4))


def _per_bet_cap(budget: int, count: int, risk_cfg: dict | None = None) -> int:
    cfg = risk_cfg or get_profile("balanced")
    fractions = cfg.get("caps") or {1: 0.8, 2: 0.6, 3: 0.5}
    fraction = fractions.get(min(count, 3), 0.5)
    return max(MIN_STAKE, _even_floor(budget * fraction))


def _select_single(
    candidates: list[dict],
    budget: int,
    max_bets: int | None = None,
    risk_cfg: dict | None = None,
) -> list[dict]:
    """按分数选前 N 场，并尽量让主胜/平局/客胜分散；同场只取一个方向。"""
    limit = (
        _max_bets(budget, risk_cfg)
        if max_bets is None
        else max(1, min(int(max_bets), MAX_BETS))
    )
    if limit <= 1:
        return candidates[:1]

    max_same = 1 if limit == 2 else 2
    selected: list[dict] = []
    used_matches: set[str] = set()
    counts: dict[str, int] = {}

    for leg in candidates:
        if len(selected) >= limit:
            break
        if leg["match_id"] in used_matches:
            continue
        if counts.get(leg["outcome"], 0) >= max_same:
            continue
        selected.append(leg)
        used_matches.add(leg["match_id"])
        counts[leg["outcome"]] = counts.get(leg["outcome"], 0) + 1

    # 如果正 EV 只有一种玩法，允许补足到 N 注，后面再执行平局 50% 限制。
    for leg in candidates:
        if len(selected) >= limit:
            break
        if leg["match_id"] in used_matches:
            continue
        selected.append(leg)
        used_matches.add(leg["match_id"])

    selected.sort(key=_score, reverse=True)
    return selected


def _allocate_concentrated(
    selected: list[dict],
    budget: int,
    cap_budget: int | None = None,
    risk_cfg: dict | None = None,
) -> list[dict]:
    """凯利加权 + 上限 + 2 元单位，不强制花完。"""
    count = len(selected)
    if count == 0:
        return []

    cfg = risk_cfg or get_profile("balanced")
    cap_budget = budget if cap_budget is None else cap_budget
    per_bet_cap = _per_bet_cap(cap_budget, count, cfg)
    if count == 1 and selected[0].get("outcome") == "draw":
        per_bet_cap = max(
            MIN_STAKE, _even_floor(cap_budget * float(cfg.get("draw_cap", 0.5)))
        )

    weights = [max(0.0, float(item.get("kelly", 0.0))) for item in selected]
    total_weight = sum(weights)
    if total_weight <= 0:
        weights = [1.0] * count
        total_weight = float(count)

    targets = [
        min(budget * weight / total_weight, per_bet_cap)
        for weight in weights
    ]
    cap_units = max(1, per_bet_cap // 2)
    units = [max(1, int(target // 2)) for target in targets]
    units = [min(value, cap_units) for value in units]
    max_units = budget // 2

    # 极端情况下先压到预算内（按分数低的优先减）。
    while sum(units) > max_units:
        index = min(
            range(count),
            key=lambda i: (selected[i]["score"], units[i]),
        )
        if units[index] <= 1:
            break
        units[index] -= 1

    # 剩余 2 元单位按“目标小数部分 + 分数”继续分配，而不是硬铺满。
    used = sum(units)
    while used < max_units:
        choices = [
            index for index in range(count)
            if units[index] < cap_units
        ]
        if not choices:
            break
        index = max(
            choices,
            key=lambda i: (targets[i] - units[i] * 2, selected[i]["score"]),
        )
        units[index] += 1
        used += 1

    result = []
    for item, unit in zip(selected, units):
        stake = unit * 2
        if stake < MIN_STAKE:
            continue
        result.append(dict(item, stake=stake))
    return result


def _cap_draw_exposure(
    bets: list[dict],
    budget: int,
    cap_budget: int | None = None,
    risk_cfg: dict | None = None,
) -> list[dict]:
    """平局总仓位受档位上限约束，释放出的钱优先转去主胜/客胜。"""
    if not bets:
        return bets
    cfg = risk_cfg or get_profile("balanced")
    cap_budget = budget if cap_budget is None else cap_budget
    limit = max(
        MIN_STAKE, _even_floor(cap_budget * float(cfg.get("draw_cap", 0.5)))
    )
    draw_bets = [bet for bet in bets if bet.get("outcome") == "draw"]
    draw_total = sum(int(bet["stake"]) for bet in draw_bets)
    if draw_total <= limit:
        return bets

    freed = 0
    for bet in sorted(draw_bets, key=_score):
        while draw_total > limit and int(bet["stake"]) > MIN_STAKE:
            bet["stake"] -= 2
            draw_total -= 2
            freed += 2
        if draw_total > limit and int(bet["stake"]) == MIN_STAKE:
            bet["stake"] = 0
            draw_total -= MIN_STAKE
            freed += MIN_STAKE

    cap = _per_bet_cap(
        cap_budget,
        len([b for b in bets if b["stake"] > 0]),
        cfg,
    )
    others = sorted(
        [bet for bet in bets if bet.get("outcome") != "draw" and bet["stake"] > 0],
        key=_score,
        reverse=True,
    )
    for bet in others:
        while freed >= 2 and int(bet["stake"]) + 2 <= cap:
            bet["stake"] += 2
            freed -= 2

    return [bet for bet in bets if int(bet["stake"]) > 0]


def _single_bets(
    candidates: list[dict],
    budget: int,
    max_bets: int | None = None,
    cap_budget: int | None = None,
    risk_cfg: dict | None = None,
) -> list[dict]:
    selected = _select_single(
        candidates, budget, max_bets=max_bets, risk_cfg=risk_cfg
    )
    bets = _allocate_concentrated(
        selected, budget, cap_budget=cap_budget, risk_cfg=risk_cfg
    )
    bets = _cap_draw_exposure(
        bets, budget, cap_budget=cap_budget, risk_cfg=risk_cfg
    )
    for bet in bets:
        bet["type"] = "单关"
    return bets


def _parlay_bets(
    candidates: list[dict],
    budget: int,
    size: int,
    top_n: int,
    cap_budget: int | None = None,
    risk_cfg: dict | None = None,
) -> list[dict]:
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
        all_draw = all(leg["outcome"] == "draw" for leg in group)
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
            "probability": probability,
            "odds": odds,
            "expected_return": expected_return,
            "ev": ev,
            "kelly": min(MAX_KELLY, ev / (odds - 1)),
            "score": ev * (0.8 if all_draw else 1.0),
            "all_draw": all_draw,
        })

    if not combos:
        return []
    combos.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    limit = max(1, min(top_n, _max_bets(budget, risk_cfg), len(combos)))
    selected = combos[:limit]
    return _allocate_concentrated(
        selected, budget, cap_budget=cap_budget, risk_cfg=risk_cfg
    )


def _cap_bankroll_stakes(bets: list[dict], bankroll: float | None, cfg: dict) -> list[dict]:
    """按档位单场上限（本金比例）二次压缩。"""
    if not bets or not bankroll or bankroll <= 0:
        return bets
    max_stake = _even_floor(bankroll * float(cfg["max_single"]))
    if max_stake < MIN_STAKE:
        return bets
    for bet in bets:
        bet["stake"] = min(int(bet["stake"]), max_stake)
    return [bet for bet in bets if int(bet["stake"]) >= MIN_STAKE]


def _result(mode: str, parlay_type: str, budget: int, bets: list[dict], note: str) -> dict:
    total_stake = sum(int(bet["stake"]) for bet in bets)
    expected_profit = sum(float(bet["stake"]) * float(bet["ev"]) for bet in bets)
    potential_return = sum(float(bet["stake"]) * float(bet["odds"]) for bet in bets)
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
        "note": "预算必须为 2 元的整数倍；单注 2 元起；在单注不超过 40% 的前提下必须全部花完。",
    }


def evaluate_exact_goals(
    probabilities: dict,
    odds: dict,
    bankroll: float = 1000.0,
    risk: str = "balanced",
) -> dict:
    """手动录入 TTG 赔率后的真实 EV 与建议投入。"""
    cfg = get_profile(risk)
    outcomes = []
    for key in ("0", "1", "2", "3", "4", "5", "6", "7+"):
        probability = _number(probabilities.get(key))
        price = _number(odds.get(key))
        if probability is None or price is None or probability <= 0 or price <= 1:
            continue
        ev = probability * price - 1
        kelly = max(0.0, ev / (price - 1))
        stake = min(
            max(0.0, bankroll * float(cfg["max_single"])),
            max(0.0, bankroll * kelly * float(cfg["fraction"])),
        )
        stake = math.floor(stake / 2) * 2
        outcomes.append({
            "goals": key,
            "probability": probability,
            "odds": price,
            "ev": ev,
            "stake": stake,
            "value": ev > 0,
        })
    outcomes.sort(key=lambda item: (item["ev"], item["probability"]), reverse=True)
    return {
        "risk": risk,
        "outcomes": outcomes,
        "best": outcomes[0] if outcomes else None,
        "has_value": bool(outcomes and outcomes[0]["ev"] > 0),
    }


def _leg_label(leg: dict) -> str:
    label = (
        f"{leg['home_team']} vs {leg['away_team']}：{leg['outcome_label']}"
        if leg.get("is_totals") else f"{leg['home_team']} {leg['outcome_label']}"
    )
    return label + str(leg.get("bet_note") or "")


def _ticket(kind: str, legs: list[dict], high_risk: bool = False) -> dict:
    probability = 1.0
    odds = 1.0
    for leg in legs:
        probability *= leg["probability"]
        odds *= leg["odds"]
    ev = probability * odds - 1
    risk_reasons = []
    for leg in legs:
        risk_reasons.extend(leg.get("risk_reasons") or [])
    ticket = {
        "type": kind,
        "legs": legs,
        "match_ids": [leg["match_id"] for leg in legs],
        "label": " + ".join(_leg_label(leg) for leg in legs),
        "probability": probability,
        "odds": odds,
        "ev": ev,
        "high_risk": high_risk,
        "risk_reasons": sorted(set(risk_reasons)),
        "reasons": [leg.get("reason", "") for leg in legs if leg.get("reason")],
    }
    if kind == "单关" and legs:
        leg = legs[0]
        ticket.update({
            "match_id": leg["match_id"],
            "home_team": leg["home_team"],
            "away_team": leg["away_team"],
            "outcome": leg["outcome"],
            "outcome_label": leg["outcome_label"],
            "kelly": leg["kelly"],
            "market_probability": leg["market_probability"],
        })
    return ticket


def _build_tickets(matches: list[dict], cfg: dict, size: int, mode: str) -> tuple[list[dict], list[dict]]:
    """返回 (安全票, 高风险兜底票)。票面只含 t>=40% 的候选腿。"""
    safe_legs = []
    risky_legs = []
    for match in matches:
        if not isinstance(match, dict):
            continue
        safe = [
            leg for leg in _legs_for_match(match, float(cfg["min_ev"]))
            if leg["probability"] >= 0.40
        ]
        if safe:
            safe_legs.append(safe[0])
        risky = [
            leg for leg in _legs_for_match(match, 0.0, include_risky=True)
            if leg["probability"] >= 0.40 and leg["high_risk"]
        ]
        if risky:
            risky_legs.append(risky[0])
    safe_legs.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    risky_legs.sort(key=lambda item: (item["probability"], item["ev"]), reverse=True)

    safe_tickets = []
    if mode in {"单关", "混合"}:
        safe_tickets.extend(_ticket("单关", [leg]) for leg in safe_legs)
    if mode in {"串关", "混合"} and len(safe_legs) >= size:
        combos = []
        for combo in itertools.combinations(safe_legs, size):
            ticket = _ticket(f"{size}串1", list(combo))
            if ticket["ev"] > 0:
                combos.append(ticket)
        combos.sort(key=lambda item: item["ev"], reverse=True)
        safe_tickets.extend(combos[:80])

    risky_tickets = [
        _ticket("单关", [leg], high_risk=True) for leg in risky_legs
    ]
    # 兜底时也允许“安全腿 + 异常腿”的 2串1，否则两个单关最多只能花 80%。
    fallback_legs = safe_legs + risky_legs
    for combo in itertools.combinations(fallback_legs, size):
        if len({leg["match_id"] for leg in combo}) < size:
            continue
        if not any(leg["high_risk"] for leg in combo):
            continue
        ticket = _ticket(f"{size}串1", list(combo), high_risk=True)
        if ticket["ev"] > 0:
            risky_tickets.append(ticket)
    return safe_tickets, risky_tickets


def _solve_exact(tickets: list[dict], units: int) -> list[tuple[dict, int]] | None:
    """0/1 变额背包：每张票只能选一次，投入 1~cap 个单位，恰好 units。"""
    if units <= 0:
        return []
    count = len(tickets)
    dp: list[list[float | None]] = [[None] * (units + 1) for _ in range(count + 1)]
    take: list[list[int]] = [[0] * (units + 1) for _ in range(count + 1)]
    dp[0][0] = 0.0
    for index, ticket in enumerate(tickets):
        cap = max(1, int(ticket["max_units"]))
        for used in range(units + 1):
            if dp[index][used] is None:
                continue
            if dp[index + 1][used] is None or dp[index][used] > dp[index + 1][used] + 1e-12:
                dp[index + 1][used] = dp[index][used]
            for stake_units in range(1, min(cap, units - used) + 1):
                value = dp[index][used] + stake_units * float(ticket["ev"])
                target = used + stake_units
                if dp[index + 1][target] is None or value > dp[index + 1][target] + 1e-12:
                    dp[index + 1][target] = value
                    take[index + 1][target] = stake_units
    if dp[count][units] is None:
        return None
    selected = []
    used = units
    for index in range(count, 0, -1):
        stake_units = take[index][used]
        if stake_units:
            selected.append((tickets[index - 1], stake_units))
            used -= stake_units
    return selected


def _small_allocation(matches: list[dict], amount: int, cfg: dict) -> dict:
    """<=50 元：取消单注限额，集中到 1~3 场，必须正好花完。"""
    candidates = []
    for match in matches:
        options = [
            leg for leg in _legs_for_match(match, float(cfg["min_ev"]))
            if leg["probability"] >= 0.40
        ]
        if options:
            candidates.append(options[0])
    used_fallback = False
    if not candidates:
        used_fallback = True
        for match in matches:
            options = [
                leg for leg in _legs_for_match(match, 0.0, include_risky=True)
                if leg["probability"] >= 0.40 and leg["high_risk"]
            ]
            if options:
                candidates.append(options[0])
    candidates.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    units = amount // MIN_STAKE
    if not candidates:
        return _error("没有胜率≥40%且正 EV 的比赛，无法集中资金", "单关", "单关", amount)
    count = min(3, len(candidates), units)
    chosen = candidates[:count]
    if count == 1:
        stakes = [amount]
    else:
        base = [MIN_STAKE] * count
        remaining_units = units - count
        weights = [max(0.01, leg["ev"]) for leg in chosen]
        total_weight = sum(weights)
        shares = [remaining_units * weight / total_weight for weight in weights]
        extra = [int(math.floor(share)) for share in shares]
        left = remaining_units - sum(extra)
        order = sorted(range(count), key=lambda index: shares[index] - extra[index], reverse=True)
        for index in order[:left]:
            extra[index] += 1
        stakes = [base[index] + extra[index] * MIN_STAKE for index in range(count)]
    bets = []
    for leg, stake in zip(chosen, stakes):
        bet = dict(leg)
        bet.update({
            "type": "单关", "stake": stake, "high_risk": bool(leg.get("high_risk")),
            "risk_label": "高风险凑单" if leg.get("high_risk") else "",
            "label": f"{leg['home_team']} {leg['outcome_label']}",
        })
        bets.append(bet)
    result = _result(
        "单关",
        "单关",
        amount,
        bets,
        "小资金模式：已关闭单注限额，集中资金打 1~3 场精品；预算全部花完。",
    )
    result["small_mode"] = True
    result["usage_rate"] = 1.0
    result["high_risk_stake"] = sum(bet["stake"] for bet in bets if bet["high_risk"])
    result["fallback_used"] = used_fallback
    return result


def _cash_allocation(
    matches: list[dict],
    amount: int,
    cfg: dict,
    bankroll_cap: int | None = None,
) -> dict:
    """按凯利相对权重分配，最多 3 场；不强行花完，剩余保留现金。"""
    candidates = []
    for match in matches:
        if not isinstance(match, dict):
            continue
        options = [
            leg for leg in _legs_for_match(match, float(cfg["min_ev"]))
            if leg["probability"] >= 0.40
        ]
        if options:
            best = options[0]
            best["single_supported"] = _supports_single(match)
            candidates.append(best)
    candidates.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    single_candidates = [leg for leg in candidates if leg.get("single_supported")]
    if not single_candidates and len(candidates) >= 2:
        bets, remaining = _parlay_cash(candidates, amount, cfg, bankroll_cap, size=2)
        result = _result(
            "单关", "2串1", amount, bets,
            "今日无可单关赛事，已自动切换 2串1；单注≤40%；不强行花完。",
        )
        result.update({
            "small_mode": False,
            "usage_rate": round(result["total_stake"] / amount, 6) if amount else 0,
            "high_risk_stake": 0,
            "fallback_used": False,
            "auto_switch_parlay": True,
            "cash_reason": (
                "无可单关赛事，剩余资金保留。" if remaining > 0 else ""
            ),
        })
        return result
    candidates = single_candidates

    max_stake = max(MIN_STAKE, _even_floor(amount * 0.40))
    if bankroll_cap is not None:
        max_stake = min(max_stake, max(MIN_STAKE, bankroll_cap))
    chosen = candidates[:3]
    bets = []
    if chosen:
        weights = [max(0.01, float(leg.get("kelly") or 0.0)) for leg in chosen]
        total_weight = sum(weights)
        for leg, weight in zip(chosen, weights):
            target = amount * weight / total_weight
            stake = min(max_stake, _even_floor(target))
            if stake < MIN_STAKE:
                continue
            bet = dict(leg)
            bet.update({
                "type": "单关", "stake": stake, "high_risk": False, "risk_label": "",
                "label": f"{leg['home_team']} {leg['outcome_label']}",
            })
            bets.append(bet)

    total = sum(bet["stake"] for bet in bets)
    remaining = amount - total
    if remaining > 0:
        reason = (
            "基于当前风控限制（单注≤40%）与可选优质比赛数量，"
            "剩余资金无法分配。建议留作明日本金。"
        )
    else:
        reason = ""
    result = _result(
        "单关",
        "单关",
        amount,
        bets,
        "资金按凯利相对权重分配；单注≤40%；不强行凑单，剩余保留现金。",
    )
    result["small_mode"] = False
    result["usage_rate"] = round(total / amount, 6) if amount else 0.0
    result["high_risk_stake"] = 0
    result["fallback_used"] = False
    result["cash_reason"] = reason
    if not bets:
        result["cash_reason"] = "当前没有胜率≥40%且正 EV 的优质比赛，建议保留全部资金。"
        result["note"] = "当前没有胜率≥40%且正 EV 的优质比赛；建议保留全部资金。"
    return result


def _supports_single(match: dict) -> bool:
    value = match.get("single_supported")
    if value is None:
        value = match.get("single")
    if value is None:
        return True
    return str(value).strip().lower() not in {"0", "false", ""}


def _parlay_cash(
    candidates: list[dict],
    amount: int,
    cfg: dict,
    bankroll_cap: int | None = None,
    size: int = 2,
) -> tuple[list[dict], int]:
    tickets = []
    for combo in itertools.combinations(candidates, size):
        if len({leg["match_id"] for leg in combo}) < size:
            continue
        ticket = _ticket(f"{size}串1", list(combo), high_risk=any(leg.get("high_risk") for leg in combo))
        if ticket["ev"] > 0:
            tickets.append(ticket)
    tickets.sort(key=lambda item: item["ev"], reverse=True)
    tickets = tickets[:80]
    max_stake = max(MIN_STAKE, _even_floor(amount * 0.40))
    if bankroll_cap is not None:
        max_stake = min(max_stake, max(MIN_STAKE, bankroll_cap))
    for ticket in tickets:
        ticket["max_units"] = max(1, max_stake // MIN_STAKE)
    chosen = _solve_up_to(tickets, amount // MIN_STAKE, require_single=False)
    bets = []
    for ticket, stake_units in chosen:
        bet = dict(ticket)
        bet["stake"] = stake_units * MIN_STAKE
        bet["high_risk"] = bool(ticket["high_risk"])
        bet["risk_label"] = "高风险" if bet["high_risk"] else ""
        bets.append(bet)
    bets.sort(key=lambda item: (-item["stake"], -item["ev"]))
    return bets, amount - sum(bet["stake"] for bet in bets)


def _cash_from_candidates(
    candidates: list[dict],
    amount: int,
    cfg: dict,
    bankroll_cap: int | None = None,
    max_bets: int = 3,
) -> tuple[list[dict], int]:
    max_stake = max(MIN_STAKE, _even_floor(amount * 0.40))
    if bankroll_cap is not None:
        max_stake = min(max_stake, max(MIN_STAKE, bankroll_cap))
    chosen = candidates[:max_bets]
    if not chosen:
        return [], amount
    weights = [max(0.01, float(leg.get("kelly") or 0.0)) for leg in chosen]
    total_weight = sum(weights)
    bets = []
    for leg, weight in zip(chosen, weights):
        target = amount * weight / total_weight if total_weight else 0
        stake = min(max_stake, _even_floor(target))
        if stake < MIN_STAKE:
            continue
        bet = dict(leg)
        bet.update({
            "type": "单关", "stake": stake,
            "high_risk": bool(leg.get("high_risk")),
            "risk_label": "高风险" if leg.get("high_risk") else "",
            "label": f"{leg['home_team']} {leg['outcome_label']}",
        })
        bets.append(bet)
    return bets, amount - sum(bet["stake"] for bet in bets)


def _scheme_result(
    key: str,
    name: str,
    level: str,
    amount: int,
    bets: list[dict],
    note: str,
    cash_reason: str,
) -> dict:
    types = {bet.get("type") for bet in bets}
    if types and types <= {"2串1", "3串1", "4串1"}:
        mode, parlay_type = "串关", next(iter(types))
    elif types and "单关" in types and len(types) > 1:
        mode, parlay_type = "混合", "混合"
    else:
        mode, parlay_type = "单关", "单关"
    result = _result(mode, parlay_type, amount, bets, note)
    result.update({
        "key": key,
        "name": name,
        "level": level,
        "usage_rate": round(result["total_stake"] / amount, 6) if amount else 0,
        "cash_reason": cash_reason if result["remaining"] > 0 else "",
        "high_risk_stake": sum(bet["stake"] for bet in bets if bet.get("high_risk")),
    })
    if not bets:
        result["cash_reason"] = "当前没有符合该策略的优质比赛，建议保留全部资金。"
    return result


def _solve_up_to(tickets: list[dict], units: int, require_single: bool = False):
    """每张票最多一次，投入不要求花完，返回最大 EV 的选择。"""
    if units <= 0 or not tickets:
        return []
    count = len(tickets)
    dp = [[[None, None] for _ in range(units + 1)] for _ in range(count + 1)]
    take = [[[0, 0] for _ in range(units + 1)] for _ in range(count + 1)]
    prev_flag = [[[0, 0] for _ in range(units + 1)] for _ in range(count + 1)]
    dp[0][0][0] = 0.0
    for index, ticket in enumerate(tickets):
        cap = max(1, int(ticket["max_units"]))
        is_single = 1 if ticket["type"] == "单关" else 0
        for used in range(units + 1):
            for flag in (0, 1):
                value = dp[index][used][flag]
                if value is None:
                    continue
                if dp[index + 1][used][flag] is None or value > dp[index + 1][used][flag] + 1e-12:
                    dp[index + 1][used][flag] = value
                    take[index + 1][used][flag] = 0
                for stake in range(1, min(cap, units - used) + 1):
                    target = used + stake
                    new_flag = flag | is_single
                    candidate = value + stake * float(ticket["ev"])
                    if (dp[index + 1][target][new_flag] is None
                            or candidate > dp[index + 1][target][new_flag] + 1e-12):
                        dp[index + 1][target][new_flag] = candidate
                        take[index + 1][target][new_flag] = stake
                        prev_flag[index + 1][target][new_flag] = flag
    best_used = None
    best_flag = 0 if require_single else 0
    best_value = None
    for used in range(units + 1):
        for flag in ((1,) if require_single else (0, 1)):
            value = dp[count][used][flag]
            if value is None:
                continue
            if best_value is None or value > best_value + 1e-12:
                best_value = value
                best_used = used
                best_flag = flag
    if best_used is None:
        return []
    selected = []
    used, flag = best_used, best_flag
    for index in range(count, 0, -1):
        stake = take[index][used][flag]
        if stake:
            selected.append((tickets[index - 1], stake))
            used -= stake
            flag = prev_flag[index][used + stake][flag]
    return selected


def _balanced_scheme(matches: list[dict], amount: int, cfg: dict, bankroll_cap: int | None):
    safe = []
    for match in matches:
        legs = [
            leg for leg in _legs_for_match(match, float(cfg["min_ev"]))
            if leg["probability"] >= 0.40
        ]
        if legs:
            best = legs[0]
            best["single_supported"] = _supports_single(match)
            safe.append(best)
    safe.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    singles = [leg for leg in safe if leg.get("single_supported")]
    tickets = [_ticket("单关", [leg]) for leg in singles]
    for combo in itertools.combinations(safe, 2):
        if len({leg["match_id"] for leg in combo}) < 2:
            continue
        ticket = _ticket("2串1", list(combo))
        if ticket["ev"] > 0:
            tickets.append(ticket)
    tickets.sort(key=lambda item: item["ev"], reverse=True)
    tickets = tickets[:80]
    max_stake = max(MIN_STAKE, _even_floor(amount * 0.40))
    if bankroll_cap is not None:
        max_stake = min(max_stake, max(MIN_STAKE, bankroll_cap))
    for ticket in tickets:
        ticket["max_units"] = max(1, max_stake // MIN_STAKE)
    selected = _solve_up_to(tickets, amount // MIN_STAKE, require_single=bool(singles))
    bets = []
    for ticket, stake_units in selected:
        bet = dict(ticket)
        bet["stake"] = stake_units * MIN_STAKE
        bet["high_risk"] = False
        bet["risk_label"] = ""
        bets.append(bet)
    bets.sort(key=lambda item: (-item["stake"], -item["ev"]))
    used = sum(bet["stake"] for bet in bets)
    note = "均衡型：胜率≥40%；单关保底 + 2串1；单注≤40%；不强行花完。"
    if not singles:
        note = "均衡型：今日无单关，已自动切换 2串1；胜率≥40%，单注≤40%。"
    cash = "基于单注≤40%与可选比赛数量，剩余资金保留。" if used < amount else ""
    result = _scheme_result("balanced", "⚖️ 均衡型", "medium", amount, bets, note, cash)
    result["auto_switch_parlay"] = not bool(singles)
    return result


def _form_text(stats: dict | None) -> str:
    if not isinstance(stats, dict) or not int(_number(stats.get("matches")) or 0):
        return ""
    return f"{int(_number(stats.get('w')) or 0)}胜{int(_number(stats.get('d')) or 0)}平{int(_number(stats.get('l')) or 0)}负"


def _leg_reason(leg: dict) -> str:
    label = leg.get("outcome_label", "")
    probability = float(leg.get("probability") or 0)
    market = float(leg.get("market_probability") or 0)
    edge = float(leg.get("edge") or 0)
    odds = float(leg.get("odds") or 0)
    parts = []
    if market > 0:
        parts.append(
            f"模型{label}概率 {probability:.1%}，比市场高 {edge:.1%}，存在低估"
        )
    last5 = leg.get("last5")
    form_text = _form_text(last5)
    factor = float(leg.get("form_factor") or 1.0)
    if form_text:
        tone = "状态火热" if factor >= 1.03 else "状态低迷" if factor <= 0.95 else "状态平稳"
        parts.append(f"近5场 {form_text}，{tone}")
    if odds > 1:
        implied = 1.0 / odds
        parts.append(f"赔率 {odds:.2f}（市场隐含 {implied:.1%}），价值区间充分")
    return "；".join(parts) + "。"


def _edge_legs(
    matches: list[dict],
    cfg: dict,
    min_edge: float = 0.03,
    min_prob: float = 0.40,
) -> list[dict]:
    """模型概率显著高于市场，且非异常；允许微负 EV。"""
    legs = []
    for match in matches:
        if not isinstance(match, dict):
            continue
        model = (
            match.get("news_adjusted_probabilities")
            or match.get("blended_probabilities")
            or match.get("model_probabilities")
            or match.get("probabilities")
            or {}
        )
        market = match.get("market_probabilities") or match.get("probabilities") or {}
        odds = match.get("market_odds") or {}
        best = None
        for key in OUTCOME_KEYS:
            prob = _number(model.get(key))
            price = _number(odds.get(key))
            market_prob = _number(market.get(key)) or 0.0
            if prob is None or price is None or not (0 < prob < 1 and price > 1):
                continue
            if prob < min_prob or market_prob <= 0:
                continue
            edge = prob - market_prob
            if edge < min_edge:
                continue
            ev = prob * price - 1
            reasons = _guard_reasons(prob, market_prob, price, ev)
            if reasons:
                continue
            leg = {
                "match_id": str(match.get("match_id", "")),
                "home_team": match.get("home_team", ""),
                "away_team": match.get("away_team", ""),
                "outcome": key,
                "outcome_label": OUTCOME_LABELS[key],
                "probability": prob,
                "market_probability": market_prob,
                "edge": edge,
                "odds": price,
                "expected_return": prob * price,
                "ev": ev,
                "kelly": min(MAX_KELLY, ev / (price - 1)) if price > 1 else 0,
                "score": prob + edge,
                "single_supported": _supports_single(match),
                "is_home": key == "home",
                "form_factor": _number(
                    match.get("home_form_factor") if key == "home"
                    else match.get("away_form_factor") if key == "away"
                    else None
                ) or 1.0,
                "last5": (
                    match.get("home_form") if key == "home"
                    else match.get("away_form") if key == "away"
                    else None
                ),
                "venue_form": (
                    match.get("home_venue_form") if key == "home"
                    else match.get("away_venue_form") if key == "away"
                    else None
                ),
                "high_risk": False,
                "risk_reasons": [],
            }
            leg["reason"] = _leg_reason(leg)
            if best is None or (leg["score"], leg["edge"]) > (best["score"], best["edge"]):
                best = leg
        totals_model = match.get("totals_probabilities") or {}
        totals_market = match.get("totals_market_probabilities") or {}
        totals_odds = match.get("totals_odds") or {}
        for key in TOTALS_KEYS:
            prob = _number(totals_model.get(key))
            market_prob = _number(totals_market.get(key))
            price = _number(totals_odds.get(key))
            if prob is None or market_prob is None or price is None:
                continue
            if not (0 < prob < 1 and 0 < market_prob < 1 and price > 1):
                continue
            if prob < min_prob:
                continue
            edge = prob - market_prob
            if edge < min_edge:
                continue
            ev = prob * price - 1
            if _guard_reasons(prob, market_prob, price, ev):
                continue
            leg = {
                "match_id": str(match.get("match_id", "")),
                "home_team": match.get("home_team", ""),
                "away_team": match.get("away_team", ""),
                "outcome": key,
                "outcome_label": TOTALS_LABELS[key],
                "probability": prob,
                "market_probability": market_prob,
                "edge": edge,
                "odds": price,
                "expected_return": prob * price,
                "ev": ev,
                "kelly": min(MAX_KELLY, ev / (price - 1)),
                "score": prob + edge,
                "single_supported": False,
                "is_home": False,
                "is_totals": True,
                "form_factor": 1.0,
                "last5": None,
                "venue_form": None,
                "high_risk": False,
                "risk_reasons": [],
            }
            leg["bet_note"] = (
                "（体彩对应：买总进球数 3、4、5、6、7+）" if key == "over25"
                else "（体彩对应：买总进球数 0、1、2）"
            )
            leg["reason"] = _leg_reason(leg)
            if best is None or (leg["score"], leg["edge"]) > (best["score"], best["edge"]):
                best = leg
        exact_key = str(match.get("best_exact_goals") or "")
        exact_prob = _number(match.get("best_exact_goals_prob"))
        exact_odds = _number(match.get("best_exact_goals_odds"))
        if exact_key and exact_prob and exact_odds and exact_odds > 1:
            exact_ev = exact_prob * exact_odds - 1
            exact_market = 1.0 / exact_odds
            if exact_ev > 0 and exact_prob >= 0.08:
                leg = {
                    "match_id": str(match.get("match_id", "")),
                    "home_team": match.get("home_team", ""),
                    "away_team": match.get("away_team", ""),
                    "outcome": f"exact_{exact_key}",
                    "outcome_label": f"总进球数 {exact_key} 球",
                    "probability": exact_prob,
                    "market_probability": exact_market,
                    "edge": exact_prob - exact_market,
                    "odds": exact_odds,
                    "expected_return": exact_prob * exact_odds,
                    "ev": exact_ev,
                    "kelly": min(MAX_KELLY, exact_ev / (exact_odds - 1)),
                    "score": exact_prob + exact_ev,
                    "single_supported": False,
                    "is_home": False,
                    "is_totals": True,
                    "is_exact": True,
                    "form_factor": 1.0,
                    "last5": None,
                    "venue_form": None,
                    "bet_note": f"（体彩直接买总进球数 {exact_key}）",
                    "high_risk": False,
                    "risk_reasons": [],
                }
                leg["reason"] = _leg_reason(leg)
                if best is None or (leg["score"], leg["edge"]) > (best["score"], best["edge"]):
                    best = leg
        if best:
            legs.append(best)
    legs.sort(key=lambda item: (item["score"], item["edge"]), reverse=True)
    return legs


def _high_prob_legs(
    matches: list[dict],
    cfg: dict,
    min_prob: float = 0.45,
    min_ev: float = -0.10,
) -> list[dict]:
    """只保留非异常、模型概率达标的腿；允许 EV 为 0/微负。"""
    legs = []
    for match in matches:
        if not isinstance(match, dict):
            continue
        model = (
            match.get("news_adjusted_probabilities")
            or match.get("blended_probabilities")
            or match.get("model_probabilities")
            or match.get("probabilities")
            or {}
        )
        market = match.get("market_probabilities") or match.get("probabilities") or {}
        odds = match.get("market_odds") or {}
        best = None
        for key in OUTCOME_KEYS:
            prob = _number(model.get(key))
            price = _number(odds.get(key))
            if prob is None or price is None or not (0 < prob < 1 and price > 1):
                continue
            if prob < min_prob:
                continue
            market_prob = _number(market.get(key)) or 0.0
            ev = prob * price - 1
            if ev < min_ev:
                continue
            reasons = _guard_reasons(prob, market_prob, price, ev)
            if reasons:
                continue
            leg = {
                "match_id": str(match.get("match_id", "")),
                "home_team": match.get("home_team", ""),
                "away_team": match.get("away_team", ""),
                "outcome": key,
                "outcome_label": OUTCOME_LABELS[key],
                "probability": prob,
                "market_probability": market_prob,
                "odds": price,
                "expected_return": prob * price,
                "ev": ev,
                "kelly": min(MAX_KELLY, ev / (price - 1)) if price > 1 else 0,
                "score": ev * (0.5 + prob),
                "single_supported": _supports_single(match),
                "high_risk": False,
                "risk_reasons": [],
            }
            if best is None or (leg["probability"], leg["ev"]) > (best["probability"], best["ev"]):
                best = leg
        if best:
            legs.append(best)
    legs.sort(key=lambda item: (item["probability"], item["ev"]), reverse=True)
    return legs


def _best_legs(
    matches: list[dict],
    cfg: dict,
    min_prob: float,
    include_risky: bool = False,
) -> list[dict]:
    legs = []
    for match in matches:
        if not isinstance(match, dict):
            continue
        options = [
            leg for leg in _legs_for_match(
                match, float(cfg["min_ev"]), include_risky=include_risky
            )
            if leg["probability"] >= min_prob
            and (include_risky or not leg.get("high_risk"))
        ]
        if options:
            best = options[0]
            best["single_supported"] = _supports_single(match)
            legs.append(best)
    legs.sort(key=lambda item: (item["probability"], item["ev"]), reverse=True)
    return legs


def _ticket_bet(ticket: dict, stake: int) -> dict:
    bet = dict(ticket)
    bet.update({
        "stake": stake,
        "high_risk": bool(ticket.get("high_risk")),
        "risk_label": "高风险" if ticket.get("high_risk") else "",
    })
    return bet


def _stable_cover(matches: list[dict], amount: int, cfg: dict) -> dict:
    legs = _edge_legs(matches, cfg, MIN_RECOMMEND_EDGE, MIN_RECOMMEND_PROB)
    # 客场避坑：状态低于平均线的客队不进入稳健型。
    legs = [
        leg for leg in legs
        if leg.get("is_home") or float(leg.get("form_factor") or 1.0) >= 0.95
    ]
    # 同等 Edge 下，主场龙优先。
    legs.sort(
        key=lambda item: (
            item["score"],
            bool(item.get("is_home")),
            float(item.get("form_factor") or 1.0),
        ),
        reverse=True,
    )
    combos = []
    top = legs[:3]
    for i in range(len(top)):
        for j in range(i + 1, len(top)):
            ticket = _ticket("2串1", [top[i], top[j]])
            if ticket["ev"] >= MIN_COMBINED_EV and ticket["probability"] > MIN_COMBINED_PROB:
                combos.append(ticket)
    if not combos:
        result = _scheme_result(
            "conservative", "🛡️ 稳健型", "low", amount, [],
            "稳健型：需要至少 2 场模型优势≥3pp且联合 EV≥-10% 的比赛；今日空仓。",
            "今日赛事质量差，建议空仓。",
        )
        result["no_quality"] = True
        return result
    bets = [_ticket_bet(ticket, 2) for ticket in combos]
    result = _scheme_result(
        "conservative", "🛡️ 稳健型", "low", amount, bets,
        "稳健型：模型优势最大的 3 场做 2串1 容错覆盖，每注 2 元。",
        "稳健型保留剩余现金。",
    )
    result["auto_switch_parlay"] = True
    return result


def _balanced_cover(matches: list[dict], amount: int, cfg: dict) -> dict:
    legs = _edge_legs(matches, cfg, MIN_RECOMMEND_EDGE, MIN_RECOMMEND_PROB)
    ticket = None
    for i in range(len(legs)):
        for j in range(i + 1, len(legs)):
            candidate = _ticket("2串1", [legs[i], legs[j]])
            if candidate["ev"] >= MIN_COMBINED_EV and candidate["probability"] > MIN_COMBINED_PROB:
                ticket = candidate
                break
        if ticket:
            break
    if not ticket:
        result = _scheme_result(
            "balanced", "⚖️ 均衡型", "medium", amount, [],
            "均衡型：没有联合 EV≥-10% 的优势组合；今日空仓。",
            "联合 EV 低于 -10%，建议空仓。",
        )
        result["no_quality"] = True
        return result
    result = _scheme_result(
        "balanced", "⚖️ 均衡型", "medium", amount,
        [_ticket_bet(ticket, amount)],
        "均衡型：选模型优势最大的 2 场，直接全仓 2串1。",
        "",
    )
    result["auto_switch_parlay"] = True
    return result


def _aggressive_cover(matches: list[dict], amount: int, cfg: dict) -> dict:
    legs = _edge_legs(matches, cfg, MIN_RECOMMEND_EDGE, MIN_RECOMMEND_PROB)
    high_odds = sorted(legs, key=lambda item: item["odds"], reverse=True)
    parlay = None
    for i in range(len(high_odds)):
        for j in range(i + 1, len(high_odds)):
            candidate = _ticket("2串1", [high_odds[i], high_odds[j]])
            if candidate["ev"] >= MIN_COMBINED_EV and candidate["probability"] > MIN_COMBINED_PROB:
                parlay = candidate
                break
        if parlay:
            break
    if not parlay:
        result = _scheme_result(
            "aggressive", "🎲 激进型", "high", amount, [],
            "激进型：没有联合 EV≥-10% 的高赔组合；今日空仓。",
            "联合 EV 低于 -10%，建议空仓。",
        )
        result["no_quality"] = True
        return result
    single_leg = next((leg for leg in high_odds if leg.get("single_supported")), None)
    bets = []
    if single_leg and amount >= 4:
        bets.append(_ticket_bet(_ticket("单关", [single_leg]), 2))
        bets.append(_ticket_bet(parlay, amount - 2))
    else:
        bets.append(_ticket_bet(parlay, amount))
    result = _scheme_result(
        "aggressive", "🎲 激进型", "high", amount, bets,
        "激进型：非异常高赔单场 2 元博冷，剩余资金用 2串1 兜底；高风险。",
        "激进型保留现金。" if sum(b["stake"] for b in bets) < amount else "",
    )
    result["auto_switch_parlay"] = single_leg is None
    return result


def _generate_cover(
    matches: list[dict],
    amount: int,
    requested: int,
    capped: bool,
    risk: str,
    cfg: dict,
    circuit: dict,
) -> dict:
    pool = _edge_legs(matches, cfg, MIN_RECOMMEND_EDGE, MIN_RECOMMEND_PROB)
    valid_pair = False
    for i in range(len(pool)):
        for j in range(i + 1, len(pool)):
            ticket = _ticket("2串1", [pool[i], pool[j]])
            if ticket["ev"] >= MIN_COMBINED_EV and ticket["probability"] > MIN_COMBINED_PROB:
                valid_pair = True
                break
        if valid_pair:
            break
    no_quality = len(pool) < 2 or not valid_pair
    if no_quality:
        empty = [
            _scheme_result(key, name, level, amount, [],
                           "今日赛事质量差，建议空仓。",
                           "今日赛事质量差，建议空仓。")
            for key, name, level in (
                ("conservative", "🛡️ 稳健型", "low"),
                ("balanced", "⚖️ 均衡型", "medium"),
                ("aggressive", "🎲 激进型", "high"),
            )
        ]
        for item in empty:
            item["no_quality"] = True
        return {
            "ok": True, "budget": amount, "budget_requested": requested,
            "budget_capped": capped, "risk": risk, "circuit": circuit,
            "no_quality": True, "auto_switch_parlay": True,
            "single_supported_count": sum(
                1 for match in matches if isinstance(match, dict) and _supports_single(match)
            ),
            "portfolios": empty,
        }
    stable = _stable_cover(matches, amount, cfg)
    balanced = _balanced_cover(matches, amount, cfg)
    aggressive = _aggressive_cover(matches, amount, cfg)
    return {
        "ok": True, "budget": amount, "budget_requested": requested,
        "budget_capped": capped, "risk": risk, "circuit": circuit,
        "no_quality": False,
        "auto_switch_parlay": sum(
            1 for match in matches if isinstance(match, dict) and _supports_single(match)
        ) == 0,
        "single_supported_count": sum(
            1 for match in matches if isinstance(match, dict) and _supports_single(match)
        ),
        "portfolios": [stable, balanced, aggressive],
    }


def generate_portfolios(
    matches: list[dict],
    budget: Any,
    risk: str = "balanced",
    bankroll: Any = None,
    ledger: dict | None = None,
) -> dict:
    cfg = get_profile(risk)
    try:
        requested = _parse_budget(budget)
    except ValueError as exc:
        return {"ok": False, "error": str(exc), "portfolios": [], "budget": 0}
    bankroll_value = _number(bankroll)
    if bankroll_value is not None and bankroll_value <= 0:
        bankroll_value = None
    amount = requested
    capped = False
    if bankroll_value:
        cap = _even_floor(bankroll_value * float(cfg["max_total"]))
        if cap >= MIN_STAKE and amount > cap:
            amount = cap
            capped = True
    circuit = circuit_breaker(ledger, bankroll_value or 0.0, risk)
    if circuit["active"]:
        return {
            "ok": False,
            "error": "风险熔断已触发：" + "；".join(circuit["reasons"]),
            "portfolios": [],
            "budget": amount,
            "circuit": circuit,
        }
    if not isinstance(matches, list):
        return {"ok": False, "error": "matches 必须是数组", "portfolios": [], "budget": amount}
    bankroll_cap = (
        _even_floor(bankroll_value * float(cfg["max_single"]))
        if bankroll_value else None
    )
    return _generate_cover(
        matches, amount, requested, capped, risk, cfg, circuit
    )

    safe_high = []
    safe_mid = []
    aggressive = []
    single_supported_count = 0
    for match in matches:
        if not isinstance(match, dict):
            continue
        supports_single = _supports_single(match)
        if supports_single:
            single_supported_count += 1
        legs = _legs_for_match(match, float(cfg["min_ev"]))
        for leg in legs:
            leg["single_supported"] = supports_single
        aggressive.extend(
            leg for leg in _legs_for_match(match, 0.0, include_risky=True)
            if leg["probability"] >= 0.35
        )
        for leg in aggressive:
            if leg.get("match_id") == str(match.get("match_id")):
                leg["single_supported"] = supports_single
        if not legs:
            continue
        best = legs[0]
        if best["probability"] >= 0.50:
            safe_high.append(best)
        if best["probability"] >= 0.40:
            safe_mid.append(best)
    safe_high.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    safe_mid.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    aggressive.sort(
        key=lambda item: (bool(item.get("high_risk")), item["score"], item["ev"]),
        reverse=True,
    )

    stable_single = [leg for leg in safe_high if leg.get("single_supported")]
    if stable_single:
        stable_bets, stable_remaining = _cash_from_candidates(
            stable_single, amount, cfg, bankroll_cap, max_bets=3
        )
        stable_note = "稳健型：仅胜率≥50%、无异常过滤；单注≤40%；不足则保留现金。"
    else:
        stable_bets, stable_remaining = _parlay_cash(
            safe_high, amount, cfg, bankroll_cap, size=2
        )
        stable_note = "稳健型：今日无单关，已自动切换 2串1；胜率≥50%，单注≤40%。"
    stable = _scheme_result(
        "conservative", "🛡️ 稳健型", "low", amount, stable_bets,
        stable_note,
        "优质比赛不足，保留资金。",
    )
    stable["auto_switch_parlay"] = not bool(stable_single)
    balanced = _balanced_scheme(matches, amount, cfg, bankroll_cap)
    balanced["auto_switch_parlay"] = balanced.get("auto_switch_parlay", False)
    aggressive_single = [leg for leg in aggressive if leg.get("single_supported")]
    if aggressive_single:
        aggr_bets, aggr_remaining = _cash_from_candidates(
            aggressive_single, amount, cfg, bankroll_cap, max_bets=3
        )
    else:
        aggr_bets, aggr_remaining = _parlay_cash(
            aggressive, amount, cfg, bankroll_cap, size=2
        )
    aggressive_result = _scheme_result(
        "aggressive", "🎲 激进型", "high", amount, aggr_bets,
        "激进型：允许异常过滤/高赔率方向，风险更高；单注≤40%。",
        "高风险机会不足，保留资金。",
    )
    aggressive_result["auto_switch_parlay"] = not bool(aggressive_single)
    return {
        "ok": True,
        "budget": amount,
        "budget_requested": requested,
        "budget_capped": capped,
        "risk": risk,
        "circuit": circuit,
        "single_supported_count": single_supported_count,
        "auto_switch_parlay": single_supported_count == 0,
        "portfolios": [stable, balanced, aggressive_result],
    }


def _hard_allocation(
    matches: list[dict],
    amount: int,
    size: int,
    mode: str,
    cfg: dict,
    bankroll_cap: int | None = None,
    small_mode: bool = False,
) -> dict:
    if small_mode:
        return _small_allocation(matches, amount, cfg)
    units = amount // MIN_STAKE
    max_stake = max(MIN_STAKE, _even_floor(amount * 0.40))
    if bankroll_cap is not None:
        max_stake = min(max_stake, max(MIN_STAKE, bankroll_cap))
    safe_tickets, risky_tickets = _build_tickets(matches, cfg, size, mode)
    for ticket in safe_tickets + risky_tickets:
        ticket["max_units"] = max(1, max_stake // MIN_STAKE)
    selected = _solve_exact(safe_tickets, units) if safe_tickets else None
    used_risk = False
    if selected is None:
        selected = _solve_exact(safe_tickets + risky_tickets, units)
        used_risk = True
    if selected is not None:
        distinct = {
            leg["match_id"] for ticket, _ in selected for leg in ticket["legs"]
        }
        if len(distinct) < 3:
            # 只使用单关重试，保证风控模式至少 3 场不同比赛。
            singles = [
                ticket for ticket in safe_tickets + risky_tickets
                if ticket["type"] == "单关"
            ]
            retry = _solve_exact(singles, units) if singles else None
            if retry is not None:
                selected = retry
    if selected is None:
        return _error(
            f"在单注不超过 {max_stake} 元的前提下，无法把 {amount} 元全部花完",
            mode,
            f"{size}串1" if mode != "单关" else "单关",
            amount,
        )
    bets = []
    for ticket, stake_units in selected:
        bet = dict(ticket)
        bet["stake"] = stake_units * MIN_STAKE
        bet["high_risk"] = bool(ticket["high_risk"])
        bet["risk_label"] = "高风险凑单" if bet["high_risk"] else ""
        bets.append(bet)
    distinct_matches = {
        leg["match_id"] for bet in bets for leg in bet.get("legs", [])
    }
    if len(distinct_matches) < 3:
        return _error(
            "风控模式要求至少分散到 3 场不同比赛；当前候选不足",
            mode,
            f"{size}串1" if mode != "单关" else "单关",
            amount,
        )
    bets.sort(key=lambda item: (item["high_risk"], -item["stake"], -item["ev"]))
    result = _result(
        mode,
        f"{size}串1" if mode != "单关" else "单关",
        amount,
        bets,
        "硬约束凑单：预算必须全部用完；单注不超过 40%；"
        + ("部分资金使用异常过滤比赛兜底。" if any(b["high_risk"] for b in bets) else "全部为正 EV 候选。"),
    )
    result["mode"] = mode
    result["high_risk_stake"] = sum(b["stake"] for b in bets if b["high_risk"])
    result["usage_rate"] = 1.0
    result["fallback_used"] = any(b["high_risk"] for b in bets)
    return result


def generate_portfolio(
    matches: list[dict],
    budget: Any,
    parlay_type: str = "2串1",
    mode: str = "单关",
    top_n: int = DEFAULT_TOP_N,
    risk: str = "balanced",
    bankroll: Any = None,
    ledger: dict | None = None,
) -> dict:
    normalized_mode = str(mode or "单关").strip()
    if normalized_mode in {"single", "单关"}:
        normalized_mode = "单关"
    elif normalized_mode in {"parlay", "串关"}:
        normalized_mode = "串关"
    elif normalized_mode in {"mixed", "混合"}:
        normalized_mode = "混合"
    else:
        return _error("mode 只能是 单关、串关 或 混合", str(mode), parlay_type)

    cfg = get_profile(risk)
    try:
        requested = _parse_budget(budget)
    except ValueError as exc:
        return _error(str(exc), normalized_mode, parlay_type)

    bankroll_value = _number(bankroll)
    if bankroll_value is not None and bankroll_value <= 0:
        bankroll_value = None
    amount = requested
    budget_capped = False
    if bankroll_value:
        risk_cap = _even_floor(bankroll_value * float(cfg["max_total"]))
        if risk_cap >= MIN_STAKE and amount > risk_cap:
            amount = risk_cap
            budget_capped = True

    circuit = circuit_breaker(ledger, bankroll_value or 0.0, risk)
    if circuit["active"]:
        result = _error(
            "风险熔断已触发：" + "；".join(circuit["reasons"]),
            normalized_mode,
            parlay_type,
            amount,
        )
        result.update({"risk": risk, "circuit": circuit})
        return result

    bankroll_cap = (
        _even_floor(bankroll_value * float(cfg["max_single"]))
        if bankroll_value else None
    )

    if not isinstance(matches, list):
        return _error("matches 必须是数组", normalized_mode, parlay_type, amount)

    try:
        size = 2 if normalized_mode == "单关" else _parse_parlay(parlay_type)
    except ValueError as exc:
        return _error(str(exc), normalized_mode, parlay_type, amount)

    result = _cash_allocation(matches, amount, cfg, bankroll_cap)
    result.update({
        "risk": risk,
        "circuit": circuit,
        "budget_requested": requested,
        "budget_capped": budget_capped,
        "mode": normalized_mode,
        "parlay_type": "单关",
    })
    return result

    all_legs = []
    primary = []
    seen = set()
    for match in matches:
        if not isinstance(match, dict):
            continue
        legs = _legs_for_match(match, float(cfg["min_ev"]))
        if not legs:
            continue
        match_id = legs[0]["match_id"]
        if not match_id or match_id in seen:
            continue
        seen.add(match_id)
        all_legs.extend(legs)
        primary.append(legs[0])
    all_legs.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)
    primary.sort(key=lambda item: (item["score"], item["ev"]), reverse=True)

    if not primary:
        result = _error(
            "没有达到本档最低 EV 的比赛，建议空仓",
            normalized_mode,
            parlay_type,
            amount,
        )
        result.update({"risk": risk, "circuit": circuit})
        return result

    if normalized_mode == "单关":
        bets = _single_bets(all_legs, amount, risk_cfg=cfg)
        bets = _cap_bankroll_stakes(bets, bankroll_value, cfg)
        if not bets:
            result = _error(
                "预算不足以形成 2 元起的精品单关", "单关", "单关", amount
            )
        else:
            result = _result(
                "单关",
                "单关",
                amount,
                bets,
                "只取前 1~3 场精品；同场只选一个方向；凯利加权 + 单注 2 元整数倍；不强行花完预算。",
            )
        result.update({
            "risk": risk,
            "circuit": circuit,
            "budget_requested": requested,
            "budget_capped": budget_capped,
        })
        return result

    try:
        size = _parse_parlay(parlay_type)
    except ValueError as exc:
        return _error(str(exc), normalized_mode, parlay_type, amount)

    if len(primary) < size:
        result = _error(
            f"正 EV 比赛只有 {len(primary)} 场，不足以组成 {size}串1",
            normalized_mode,
            parlay_type,
            amount,
        )
        result.update({"risk": risk, "circuit": circuit})
        return result

    if normalized_mode == "串关":
        bets = _parlay_bets(primary, amount, size, int(top_n), risk_cfg=cfg)
        bets = _cap_bankroll_stakes(bets, bankroll_value, cfg)
        if not bets:
            result = _error("没有可分配的正 EV 串关", "串关", f"{size}串1", amount)
        else:
            result = _result(
                "串关",
                f"{size}串1",
                amount,
                bets,
                "串关要求不同比赛；按组合 EV 排序后集中前几组，不强行花完预算。",
            )
        result.update({
            "risk": risk,
            "circuit": circuit,
            "budget_requested": requested,
            "budget_capped": budget_capped,
        })
        return result

    # 混合：70% 精品单关 + 30% 串关博弈。
    single_budget = _even_floor(amount * 0.7)
    parlay_budget = amount - single_budget
    mixed_bets = []
    single_max = 1 if single_budget < 8 else 2
    if single_budget >= MIN_STAKE:
        mixed_bets.extend(
            _single_bets(
                all_legs,
                single_budget,
                max_bets=single_max,
                cap_budget=amount,
                risk_cfg=cfg,
            )
        )
    if parlay_budget >= MIN_STAKE:
        mixed_bets.extend(
            _parlay_bets(
                primary,
                parlay_budget,
                size,
                int(top_n),
                cap_budget=amount,
                risk_cfg=cfg,
            )
        )
    if not mixed_bets:
        result = _error("单关与串关都没有形成可投注方案", "混合", f"{size}串1", amount)
    else:
        mixed_bets = _cap_bankroll_stakes(mixed_bets, bankroll_value, cfg)
        if not mixed_bets:
            result = _error("档位单场上限压缩后没有可投注方案", "混合", f"{size}串1", amount)
        else:
            result = _result(
                "混合",
                f"{size}串1",
                amount,
                mixed_bets,
                f"70% 单关（约 {single_budget} 元）+ 30% {size}串1（约 {parlay_budget} 元）；"
                "不强行花完预算。",
            )
    result.update({
        "risk": risk,
        "circuit": circuit,
        "budget_requested": requested,
        "budget_capped": budget_capped,
    })
    return result
