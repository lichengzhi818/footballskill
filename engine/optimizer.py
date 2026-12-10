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
    from engine.risk import RISK_PROFILES, circuit_breaker, get_profile
except ModuleNotFoundError:  # 支持从 engine/ 目录直接运行
    from risk import RISK_PROFILES, circuit_breaker, get_profile

OUTCOME_KEYS = ("home", "draw", "away")
OUTCOME_LABELS = {"home": "主胜", "draw": "平局", "away": "客胜"}
MIN_STAKE = 2
MAX_KELLY = 0.25
MIN_KELLY = 0.02
MAX_BETS = 3
DEFAULT_TOP_N = 5
MAX_MODEL_EV = 0.30
MAX_MODEL_EDGE = 0.15
HIGH_ODDS = 5.0
HIGH_ODDS_MIN_PROB = 0.30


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


def _legs_for_match(match: dict, min_ev: float = 0.0) -> list[dict]:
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
        # 防爆仓：异常高 EV / 过度偏离市场 / 高赔率低概率，直接过滤。
        if ev > MAX_MODEL_EV:
            continue
        if market_prob is not None and market_prob > 0 and prob - market_prob > MAX_MODEL_EDGE:
            continue
        if price > HIGH_ODDS and prob <= HIGH_ODDS_MIN_PROB:
            continue
        if ev <= min_ev:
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
            "odds": price,
            "expected_return": prob * price,
            "ev": ev,
            "kelly": kelly,
            "score": _score({"ev": ev, "probability": prob}),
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
        "note": "2 元起投；每注金额为 2 元整数倍；不强行花完预算。",
    }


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

    if not isinstance(matches, list):
        return _error("matches 必须是数组", normalized_mode, parlay_type, amount)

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
