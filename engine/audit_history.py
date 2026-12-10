"""用真实历史比赛生成过滤审计样本，评估候选/过滤的长期表现。"""

from __future__ import annotations

import csv
import json
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backtest_model import read_rows, team_features, outcome, _load_events
from predictor import blend_probabilities, predict_dixon_coles

ROOT = Path(__file__).resolve().parent.parent
OUT_CSV = ROOT / "data" / "filter_audit_history.csv"
OUT_JSON = ROOT / "data" / "filter_audit_summary.json"
PUBLIC_JSON = ROOT / "web" / "public" / "data" / "filter_audit_summary.json"
CN_TZ = timezone(timedelta(hours=8))
OUTCOMES = ("home", "draw", "away")
MAX_EV = 0.30
MAX_EDGE = 0.15
HIGH_ODDS = 5.0
HIGH_ODDS_MIN_PROB = 0.30
MIN_EDGE = 0.05
FIELDS = [
    "date", "league", "match_id", "home", "away", "outcome",
    "market_prob", "model_prob", "odds", "ev", "edge", "status", "reason",
    "actual_result", "closing_odds", "clv", "pnl",
]


def _reasons(model_prob: float, market_prob: float, odds: float, ev: float) -> list[str]:
    reasons = []
    if ev > MAX_EV:
        reasons.append("EV>30%")
    if model_prob - market_prob > MAX_EDGE:
        reasons.append("模型-市场>15pp")
    if odds > HIGH_ODDS and model_prob <= HIGH_ODDS_MIN_PROB:
        reasons.append("高赔率低概率")
    if model_prob - market_prob < MIN_EDGE:
        reasons.append("偏差<5pp")
    if ev <= 0:
        reasons.append("EV<=0")
    return reasons


def main() -> int:
    rows = read_rows()
    events = _load_events()
    history = []
    audit = []
    for row in rows:
        home_features = team_features(history, row["home"], row["date"], events)
        away_features = team_features(history, row["away"], row["date"], events)
        if home_features and away_features:
            model = predict_dixon_coles(home_features, away_features)["probabilities"]
            blended = blend_probabilities(model, row["market"])
            actual = outcome(row)
            for key in OUTCOMES:
                market_prob = row["market"].get(key, 0)
                model_prob = blended.get(key, 0)
                price = row["open_odds"].get(key, 0)
                if market_prob <= 0 or model_prob <= 0 or price <= 1:
                    continue
                ev = model_prob * price - 1
                edge = model_prob - market_prob
                reasons = _reasons(model_prob, market_prob, price, ev)
                close = row["close_odds"].get(key, 0)
                clv = price / close - 1 if close > 1 else None
                pnl = (price - 1) if actual == key else -1.0
                audit.append({
                    "date": row["date"], "league": row["league"], "match_id": row["event_id"],
                    "home": row["home"], "away": row["away"], "outcome": key,
                    "market_prob": round(market_prob, 6), "model_prob": round(model_prob, 6),
                    "odds": round(price, 4), "ev": round(ev, 6), "edge": round(edge, 6),
                    "status": "candidate" if not reasons else "filtered",
                    "reason": "；".join(reasons),
                    "actual_result": actual,
                    "closing_odds": round(close, 4) if close > 1 else "",
                    "clv": round(clv, 6) if clv is not None else "",
                    "pnl": round(pnl, 4),
                })
        history.append(row)

    OUT_CSV.parent.mkdir(parents=True, exist_ok=True)
    with OUT_CSV.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(audit)

    def summarize(label: str, subset: list[dict]) -> dict:
        clvs = [row["clv"] for row in subset if row["clv"] != ""]
        return {
            "name": label,
            "n": len(subset),
            "hit_rate": round(sum(1 for row in subset if row["outcome"] == row["actual_result"]) / len(subset), 6) if subset else 0,
            "roi": round(statistics.fmean(row["pnl"] for row in subset), 6) if subset else 0,
            "clv_mean": round(statistics.fmean(clvs), 6) if clvs else None,
            "positive_clv_rate": round(sum(1 for value in clvs if value > 0) / len(clvs), 6) if clvs else None,
        }

    candidates = [row for row in audit if row["status"] == "candidate"]
    filtered = [row for row in audit if row["status"] == "filtered"]
    by_league = {}
    for row in audit:
        by_league.setdefault(row["league"], []).append(row)
    payload = {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "total": len(audit),
        "candidate": summarize("candidate", candidates),
        "filtered": summarize("filtered", filtered),
        "by_league": {key: summarize(key, value) for key, value in sorted(by_league.items())},
    }
    OUT_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    PUBLIC_JSON.parent.mkdir(parents=True, exist_ok=True)
    PUBLIC_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"历史审计 {len(audit)} 个方向；候选 {len(candidates)}，过滤 {len(filtered)}")
    print(f"候选命中 {payload['candidate']['hit_rate']:.1%} ROI {payload['candidate']['roi']:+.1%} CLV {payload['candidate']['clv_mean']}")
    print(f"过滤命中 {payload['filtered']['hit_rate']:.1%} ROI {payload['filtered']['roi']:+.1%}")
    print(f"已写出：{OUT_CSV} / {OUT_JSON}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
