"""过滤单审计：记录所有模型方向，区分候选/过滤，并保留原因。

输出：
    data/filter_audit.csv
    web/public/data/filter_audit.json

每条记录包含下注时赔率、收盘赔率（后续由 settle_results.py 回填）、
实际赛果和 CLV，用于判断过滤阈值是否误杀。
"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
TODAY_JSON = ROOT / "web" / "public" / "data" / "today.json"
OUT_CSV = ROOT / "data" / "filter_audit.csv"
OUT_JSON = ROOT / "web" / "public" / "data" / "filter_audit.json"
CN_TZ = timezone(timedelta(hours=8))
OUTCOMES = ("home", "draw", "away")
MAX_MODEL_EV = 0.30
MAX_MODEL_EDGE = 0.15
HIGH_ODDS = 5.0
HIGH_ODDS_MIN_PROB = 0.30
MIN_EDGE = 0.05
FIELDS = [
    "date", "match_id", "home", "away", "outcome",
    "market_prob", "model_prob", "raw_model_prob", "odds", "ev", "edge",
    "status", "reason", "bet_odds", "closing_odds", "actual_result", "clv",
]


def _num(value: Any, default: float = 0.0) -> float:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return default
    return result


def build_audit(matches: list[dict], match_date: str | None = None) -> list[dict]:
    rows = []
    for match in matches:
        market = match.get("probabilities") or {}
        model = (
            match.get("news_adjusted_probabilities")
            or match.get("blended_probabilities")
            or match.get("model_probabilities")
            or market
        )
        odds = match.get("market_odds") or {}
        date = str(match.get("match_date") or match_date or "")
        for key in OUTCOMES:
            market_prob = _num(market.get(key))
            model_prob = _num(model.get(key))
            price = _num(odds.get(key))
            if market_prob <= 0 or model_prob <= 0 or price <= 1:
                continue
            ev = model_prob * price - 1
            edge = model_prob - market_prob
            reasons = []
            if ev > MAX_MODEL_EV:
                reasons.append("EV>30%")
            if edge > MAX_MODEL_EDGE:
                reasons.append("模型-市场>15pp")
            if price > HIGH_ODDS and model_prob <= HIGH_ODDS_MIN_PROB:
                reasons.append("高赔率低概率")
            if edge < MIN_EDGE:
                reasons.append("偏差<5pp")
            if ev <= 0:
                reasons.append("EV<=0")
            status = "candidate" if not reasons else "filtered"
            rows.append({
                "date": date,
                "match_id": str(match.get("match_id") or ""),
                "home": match.get("home_team") or "",
                "away": match.get("away_team") or "",
                "outcome": key,
                "market_prob": round(market_prob, 6),
                "model_prob": round(model_prob, 6),
                "raw_model_prob": round(_num((match.get("model_probabilities") or {}).get(key), model_prob), 6),
                "odds": round(price, 4),
                "ev": round(ev, 6),
                "edge": round(edge, 6),
                "status": status,
                "reason": "；".join(reasons),
                "bet_odds": round(price, 4),
                "closing_odds": "",
                "actual_result": "",
                "clv": "",
            })
    return rows


def write_csv(rows: list[dict], path: Path = OUT_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def _merge_existing(rows: list[dict], path: Path) -> list[dict]:
    if not path.is_file():
        return rows
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        existing = list(csv.DictReader(fh))
    merged = {
        (row.get("date", ""), row.get("match_id", ""), row.get("outcome", "")): row
        for row in existing
    }
    for row in rows:
        key = (row["date"], row["match_id"], row["outcome"])
        old = merged.get(key)
        if old and old.get("actual_result"):
            # 保留已结算结果和 CLV，不要被新快照清空。
            for field in ("actual_result", "closing_odds", "clv"):
                row[field] = old.get(field, "")
        merged[key] = row
    return sorted(merged.values(), key=lambda row: (row.get("date", ""), row.get("match_id", ""), row.get("outcome", "")))


def main() -> int:
    parser = argparse.ArgumentParser(description="模型方向与过滤审计")
    parser.add_argument("--input", default=str(TODAY_JSON))
    parser.add_argument("--output", default=str(OUT_CSV))
    args = parser.parse_args()
    data = json.loads(Path(args.input).read_text(encoding="utf-8"))
    rows = build_audit(data)
    output = Path(args.output)
    rows = _merge_existing(rows, output)
    write_csv(rows, output)
    payload = {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "source": args.input,
        "rows": rows,
    }
    OUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    candidates = sum(1 for row in rows if row["status"] == "candidate")
    print(f"审计 {len(rows)} 个方向：候选 {candidates}，过滤 {len(rows) - candidates}")
    print(f"已写出：{args.output} / {OUT_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
