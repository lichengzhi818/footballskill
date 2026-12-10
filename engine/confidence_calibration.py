"""AI 情报 confidence 校准。

当前使用保守分桶；积累 data/news_history.csv 且带有 actual_result 后，
可按 bucket 的命中率自动调整缩放。
"""

from __future__ import annotations

import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "data" / "news_history.csv"
OUT = ROOT / "data" / "confidence_calibration.json"
PUBLIC = ROOT / "web" / "public" / "data" / "confidence_calibration.json"
CN_TZ = timezone(timedelta(hours=8))

BANDS = [
    (0.0, 0.30, 0.0, "0-0.3"),
    (0.30, 0.50, 0.5, "0.3-0.5"),
    (0.50, 0.70, 0.8, "0.5-0.7"),
    (0.70, 1.01, 1.0, "0.7-1.0"),
]


def _scale(confidence: float) -> float:
    for low, high, scale, _ in BANDS:
        if low <= confidence < high:
            return scale
    return 1.0


def _read() -> list[dict]:
    if not HISTORY.is_file():
        return []
    with HISTORY.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _direction(row: dict) -> str:
    penalty = {0: 0.0, 1: 0.05, 2: 0.12, 3: 0.20}
    def delta(prefix: str) -> float:
        return (-penalty.get(int(row.get(f"{prefix}_injury") or 0), 0)
                + int(row.get(f"{prefix}_form") or 0) * 0.05
                + int(row.get(f"{prefix}_motivation") or 0) * 0.06
                + int(row.get(f"{prefix}_news") or 0) * 0.04)
    home, away = delta("home"), delta("away")
    if abs(home - away) < 0.01:
        return "draw"
    return "home" if home > away else "away"


def build(rows: list[dict]) -> dict:
    buckets = {}
    for low, high, default, label in BANDS:
        subset = []
        for row in rows:
            try:
                confidence = float(row.get("confidence") or 0)
            except (TypeError, ValueError):
                continue
            if low <= confidence < high and row.get("actual_result"):
                subset.append(row)
        hits = sum(1 for row in subset if _direction(row) == row.get("actual_result"))
        accuracy = hits / len(subset) if subset else None
        # 有足够样本时按命中率调整：低于 1/3 关闭，高于 55% 才接近满权。
        if len(subset) >= 20 and accuracy is not None:
            scale = 0.0 if accuracy < 0.34 else min(1.0, (accuracy - 0.33) / 0.22)
        else:
            scale = default
        buckets[label] = {
            "low": low, "high": high, "scale": round(scale, 3),
            "samples": len(subset), "accuracy": round(accuracy, 4) if accuracy is not None else None,
        }
    return {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "source": str(HISTORY),
        "buckets": buckets,
    }


def main() -> int:
    payload = build(_read())
    for path in (OUT, PUBLIC):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("置信度分桶：", {k: v["scale"] for k, v in payload["buckets"].items()})
    print(f"已写出：{OUT} / {PUBLIC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
