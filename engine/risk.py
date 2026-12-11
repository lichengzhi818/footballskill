"""风险档位、下注上限与资金熔断。

风险档位同时被 Python 优化器和前端使用（前端是镜像实现，数值需保持一致）。
熔断读取 settlement.py 生成的 ledger.json 汇总；没有已结算记录时不会触发。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "web" / "public" / "data" / "risk_config.json"

RISK_PROFILES: dict[str, dict[str, Any]] = {
    "conservative": {
        "label": "保守",
        "fraction": 0.25,
        "max_single": 0.03,
        "max_total": 0.15,
        "min_ev": 0.02,
        "max_bets": 2,
        "caps": {1: 0.50, 2: 0.35, 3: 0.30},
        "draw_cap": 0.40,
        "max_daily_loss": 0.03,
        "max_drawdown": 0.08,
        "max_losing_streak": 2,
    },
    "balanced": {
        "label": "均衡",
        "fraction": 0.50,
        "max_single": 0.05,
        "max_total": 0.30,
        "min_ev": 0.015,
        "max_bets": 3,
        "caps": {1: 0.80, 2: 0.60, 3: 0.50},
        "draw_cap": 0.50,
        "max_daily_loss": 0.05,
        "max_drawdown": 0.12,
        "max_losing_streak": 3,
    },
    "aggressive": {
        "label": "激进",
        "fraction": 1.0,
        "max_single": 0.10,
        "max_total": 0.50,
        "min_ev": 0.01,
        "max_bets": 3,
        "caps": {1: 0.80, 2: 0.60, 3: 0.50},
        "draw_cap": 0.50,
        "max_daily_loss": 0.08,
        "max_drawdown": 0.20,
        "max_losing_streak": 4,
    },
}

OPTIMIZER_CONFIG: dict[str, Any] = {}


def _load_config() -> None:
    global OPTIMIZER_CONFIG
    if not CONFIG_PATH.is_file():
        return
    try:
        payload = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return
    profiles = payload.get("profiles") or {}
    for name, profile in profiles.items():
        if not isinstance(profile, dict):
            continue
        current = RISK_PROFILES.setdefault(name, {})
        current.update(profile)
        caps = profile.get("caps") or {}
        current["caps"] = {int(key): float(value) for key, value in caps.items()} or current.get("caps")
    OPTIMIZER_CONFIG = payload.get("optimizer") or {}


_load_config()


def get_profile(name: str | None) -> dict[str, Any]:
    return RISK_PROFILES.get(str(name or "balanced"), RISK_PROFILES["balanced"])


def circuit_breaker(
    ledger: dict | None,
    bankroll: float,
    risk: str | None = "balanced",
) -> dict[str, Any]:
    """根据已结算记录判断是否熔断。

    返回 {active, reasons, profile, daily_pnl, drawdown, losing_streak}。
    bankroll <= 0 或没有 ledger summary 时不触发。
    """
    cfg = get_profile(risk)
    summary = (ledger or {}).get("summary") or {}
    daily_pnl = float(summary.get("today_pnl") or 0.0)
    drawdown = float(summary.get("current_drawdown") or 0.0)
    streak = int(summary.get("consecutive_losses") or 0)

    reasons: list[str] = []
    if bankroll > 0:
        if daily_pnl <= -bankroll * float(cfg["max_daily_loss"]):
            reasons.append(
                f"今日已亏损 {daily_pnl:.2f}，超过档位上限 "
                f"{bankroll * float(cfg['max_daily_loss']):.2f}"
            )
        if drawdown >= bankroll * float(cfg["max_drawdown"]):
            reasons.append(
                f"当前回撤 {drawdown:.2f}，超过档位上限 "
                f"{bankroll * float(cfg['max_drawdown']):.2f}"
            )
        if streak >= int(cfg["max_losing_streak"]):
            reasons.append(f"连续亏损 {streak} 场，达到熔断阈值")

    return {
        "active": bool(reasons),
        "reasons": reasons,
        "profile": risk or "balanced",
        "daily_pnl": daily_pnl,
        "drawdown": drawdown,
        "losing_streak": streak,
    }
