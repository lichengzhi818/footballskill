"""XGBoost 模型与特征测试。"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine.ml_model import FEATURES, MODEL_PATH, _load, build_dataset  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    X, y, dates = build_dataset()
    check(X.shape[1] == len(FEATURES), "特征维度一致")
    check(len(X) >= 1000, "历史样本 >=1000")
    check(set(y) <= {0, 1, 2}, "标签为胜平负三分类")
    check(MODEL_PATH.is_file(), "model.pkl 已生成")
    payload = _load()
    check(payload is not None, "模型可加载")
    check("brier" in payload and "market_brier" in payload, "保存相对市场 Brier 指标")
    check("logloss" in payload and "market_logloss" in payload, "保存相对市场 LogLoss 指标")
    check("clv" in payload, "保存 CLV 指标")
    print(f"  accuracy {payload['accuracy']:.2%} / market {payload['market_accuracy']:.2%}")
    print("\nALL ML TESTS PASSED")


if __name__ == "__main__":
    main()
