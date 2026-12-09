"""结算账本、ROI 与风险熔断测试（不依赖网络）。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.risk import circuit_breaker  # noqa: E402
from engine.settlement import build_ledger  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


ROWS = [
    {"date": "2026-12-01", "match_id": "A", "outcome": "home", "odds": "2.00",
     "stake": "10", "result": "win"},
    {"date": "2026-12-01", "match_id": "B", "outcome": "draw", "odds": "3.20",
     "stake": "5", "result": "loss"},
    {"date": "2026-12-02", "match_id": "C", "outcome": "away", "odds": "2.50",
     "stake": "6", "result": "void"},
    {"date": "2026-12-02", "match_id": "D", "outcome": "home", "odds": "2.10",
     "stake": "4", "result": "pending"},
    {"date": "2026-12-03", "match_id": "E", "outcome": "away", "odds": "2.00",
     "stake": "10", "result": "loss"},
]


def main() -> None:
    print("[结算] ROI / 连败 / 回撤")
    ledger = build_ledger(ROWS)
    summary = ledger["summary"]
    check(summary["settled"] == 3, "3 笔已结算")
    check(summary["wins"] == 1 and summary["losses"] == 2, "1 胜 2 负")
    check(abs(summary["total_stake"] - 25) < 1e-6, "总投入 25")
    check(abs(summary["total_pnl"] + 5) < 1e-6, "总盈亏 -5")
    check(abs(summary["roi"] + 0.2) < 1e-6, "ROI -20%")
    check(summary["consecutive_losses"] == 2, "末尾连败 2")
    check(summary["current_drawdown"] == 15, "当前回撤 15")
    check(summary["max_drawdown"] == 15, "最大回撤 15")

    print("[熔断] 连败 / 日亏 / 回撤")
    risky = {
        "summary": {
            "today_pnl": -60,
            "current_drawdown": 130,
            "consecutive_losses": 3,
        }
    }
    gate = circuit_breaker(risky, bankroll=1000, risk="balanced")
    check(gate["active"], "均衡档 1000 本金触发熔断")
    check(len(gate["reasons"]) == 3, "三个原因都记录")

    calm = {"summary": {"today_pnl": -1, "current_drawdown": 5, "consecutive_losses": 1}}
    check(not circuit_breaker(calm, 1000, "balanced")["active"], "小额波动不熔断")
    check(not circuit_breaker(None, 1000, "balanced")["active"], "无账本不熔断")

    print("\nALL SETTLEMENT TESTS PASSED")


if __name__ == "__main__":
    main()
