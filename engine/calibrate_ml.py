"""XGBoost 概率温度校准：用样本外校准集拟合温度，避免过度自信。"""

from __future__ import annotations

import json
from pathlib import Path

import joblib
import numpy as np
from sklearn.metrics import accuracy_score, log_loss

try:
    from ml_model import MODEL_PATH, build_dataset
except ModuleNotFoundError:
    from engine.ml_model import MODEL_PATH, build_dataset

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "output" / "model_calibrated.pkl"
REPORT = ROOT / "data" / "ml_calibration.json"


def _brier(probs: np.ndarray, labels: np.ndarray) -> float:
    onehot = np.zeros_like(probs)
    onehot[np.arange(len(labels)), labels] = 1
    return float(np.mean(np.sum((probs - onehot) ** 2, axis=1)))


def _temperature(probs: np.ndarray, temperature: float) -> np.ndarray:
    logits = np.log(np.clip(probs, 1e-9, 1.0)) / max(0.05, temperature)
    logits -= logits.max(axis=1, keepdims=True)
    exp = np.exp(logits)
    return exp / exp.sum(axis=1, keepdims=True)


def main() -> int:
    payload = joblib.load(MODEL_PATH)
    X, y, _ = build_dataset()
    split = int(payload.get("train_size") or int(len(X) * 0.8))
    calibration_end = split + (len(X) - split) // 2
    cal_x, cal_y = X[split:calibration_end], y[split:calibration_end]
    test_x, test_y = X[calibration_end:], y[calibration_end:]
    model = payload["model"]
    cal_probs = model.predict_proba(cal_x)
    eval_probs = model.predict_proba(test_x)

    best_t, best_loss = 1.0, float("inf")
    for step in range(40, 301):
        temperature = step / 100.0
        loss = log_loss(cal_y, _temperature(cal_probs, temperature), labels=[0, 1, 2])
        if loss < best_loss:
            best_t, best_loss = temperature, float(loss)

    calibrated = _temperature(eval_probs, best_t)
    report = {
        "temperature": best_t,
        "calibration_n": len(cal_y),
        "test_n": len(test_y),
        "base": {
            "accuracy": round(float(accuracy_score(test_y, np.argmax(eval_probs, axis=1))), 6),
            "brier": round(_brier(eval_probs, test_y), 6),
            "logloss": round(float(log_loss(test_y, eval_probs, labels=[0, 1, 2])), 6),
        },
        "calibrated": {
            "accuracy": round(float(accuracy_score(test_y, np.argmax(calibrated, axis=1))), 6),
            "brier": round(_brier(calibrated, test_y), 6),
            "logloss": round(float(log_loss(test_y, calibrated, labels=[0, 1, 2])), 6),
        },
    }
    improved = (
        report["calibrated"]["brier"] <= report["base"]["brier"]
        and report["calibrated"]["logloss"] <= report["base"]["logloss"]
    )
    report["improved"] = improved
    REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if improved:
        joblib.dump({
            "model": model,
            "features": payload.get("features"),
            "temperature": best_t,
            "accuracy": payload.get("accuracy"),
            "market_accuracy": payload.get("market_accuracy"),
            "brier": payload.get("brier"),
            "market_brier": payload.get("market_brier"),
            "logloss": payload.get("logloss"),
            "market_logloss": payload.get("market_logloss"),
            "clv": payload.get("clv"),
            "calibration": report,
        }, OUTPUT)
        print(f"校准改善，已保存 {OUTPUT}")
    else:
        print("校准未改善 Brier/LogLoss，不覆盖实时模型")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
