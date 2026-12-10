"""模型交易闸门：数据不达标时只展示，不生成资金方案。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VALIDATION = ROOT / "data" / "validation.json"
AUDIT_SUMMARY = ROOT / "data" / "filter_audit_summary.json"
OUT = ROOT / "data" / "gate.json"
PUBLIC = ROOT / "web" / "public" / "data" / "gate.json"
CN_TZ = timezone(timedelta(hours=8))
MIN_SAMPLES = 100
MIN_POSITIVE_CLV = 0.55
MAX_BRIER_GAP = 0.005


def _load(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def evaluate(validation: dict | None = None, audit: dict | None = None) -> dict:
    validation = validation or _load(VALIDATION)
    audit = audit or _load(AUDIT_SUMMARY)
    overall = (validation.get("overall") or {})
    candidate = audit.get("candidate") or {}
    metrics = {
        "samples": int(overall.get("n") or 0),
        "candidate_n": int(candidate.get("n") or 0),
        "candidate_roi": candidate.get("roi"),
        "positive_clv_rate": candidate.get("positive_clv_rate"),
        "blend_brier": (overall.get("blended") or {}).get("brier"),
        "market_brier": (overall.get("market") or {}).get("brier"),
    }
    reasons = []
    if metrics["samples"] < MIN_SAMPLES:
        reasons.append(f"验证样本只有 {metrics['samples']} 场，少于 {MIN_SAMPLES}")
    if metrics["candidate_n"] < MIN_SAMPLES:
        reasons.append(f"候选审计样本只有 {metrics['candidate_n']} 个，少于 {MIN_SAMPLES}")
    if metrics["candidate_roi"] is None or metrics["candidate_roi"] <= 0:
        reasons.append(f"候选审计 ROI {metrics['candidate_roi']} 未转正")
    if metrics["positive_clv_rate"] is None or metrics["positive_clv_rate"] < MIN_POSITIVE_CLV:
        reasons.append(
            f"正 CLV 比例 {metrics['positive_clv_rate']} 低于 {MIN_POSITIVE_CLV:.0%}"
        )
    if (
        metrics["blend_brier"] is not None
        and metrics["market_brier"] is not None
        and metrics["blend_brier"] > metrics["market_brier"] + MAX_BRIER_GAP
    ):
        reasons.append(
            f"融合 Brier {metrics['blend_brier']:.4f} 明显差于市场 "
            f"{metrics['market_brier']:.4f}"
        )
    return {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "active": bool(reasons),
        "mode": "observation" if reasons else "live",
        "reasons": reasons,
        "metrics": metrics,
        "thresholds": {
            "min_samples": MIN_SAMPLES,
            "min_positive_clv": MIN_POSITIVE_CLV,
            "max_brier_gap": MAX_BRIER_GAP,
        },
    }


def main() -> int:
    payload = evaluate()
    for path in (OUT, PUBLIC):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(("观察模式" if payload["active"] else "实盘模式") + "：" + "；".join(payload["reasons"]))
    print(f"已写出：{OUT} / {PUBLIC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
