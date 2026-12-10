"""交易闸门测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.gate import evaluate  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    bad_validation = {"overall": {
        "n": 1000,
        "blended": {"brier": 0.60},
        "market": {"brier": 0.58},
    }}
    bad_audit = {"candidate": {"n": 500, "roi": -0.05, "positive_clv_rate": 0.40}}
    gate = evaluate(bad_validation, bad_audit)
    check(gate["active"] is True, "ROI/CLV/Brier 不达标时进入观察模式")
    check(len(gate["reasons"]) >= 3, "记录多个原因")

    good_validation = {"overall": {
        "n": 1000,
        "blended": {"brier": 0.57},
        "market": {"brier": 0.58},
    }}
    good_audit = {"candidate": {"n": 500, "roi": 0.03, "positive_clv_rate": 0.60}}
    check(not evaluate(good_validation, good_audit)["active"], "达标时允许实盘")

    insufficient = evaluate({"overall": {"n": 20}}, {"candidate": {"n": 2}})
    check(insufficient["active"], "样本不足也进入观察模式")
    print("\nALL GATE TESTS PASSED")


if __name__ == "__main__":
    main()
