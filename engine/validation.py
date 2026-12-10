"""Bootstrap 置信区间 + 分层验证。

运行：
    python engine/validation.py

输出：
    data/validation.json
    web/public/data/validation.json
"""

from __future__ import annotations

import json
import random
import statistics
from datetime import datetime, timedelta, timezone
from pathlib import Path

from backtest_model import read_rows, team_features, outcome, _load_events
from predictor import blend_probabilities, brier_score, log_loss, predict_dixon_coles, value_pick

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "validation.json"
PUBLIC = ROOT / "web" / "public" / "data" / "validation.json"
CN_TZ = timezone(timedelta(hours=8))
OUTCOMES = ("home", "draw", "away")
RNG = random.Random(20261210)


def _metrics(records: list[dict], key: str) -> dict:
    brier = statistics.fmean(brier_score(row[key], row["actual"]) for row in records)
    loss = statistics.fmean(log_loss(row[key], row["actual"]) for row in records)
    accuracy = statistics.fmean(
        1.0 if max(OUTCOMES, key=lambda k: row[key][k]) == row["actual"] else 0.0
        for row in records
    )
    return {"brier": round(brier, 6), "logloss": round(loss, 6), "accuracy": round(accuracy, 6)}


def _bootstrap(records: list[dict], samples: int = 2000) -> dict:
    diffs = []
    clvs = []
    for _ in range(samples):
        subset = [records[RNG.randrange(len(records))] for _ in range(len(records))]
        blend_brier = statistics.fmean(brier_score(row["blended"], row["actual"]) for row in subset)
        market_brier = statistics.fmean(brier_score(row["market"], row["actual"]) for row in subset)
        diffs.append(blend_brier - market_brier)
        pick_clvs = [row["clv"] for row in subset if row.get("clv") is not None]
        if pick_clvs:
            clvs.append(statistics.fmean(pick_clvs))
    diffs.sort()
    clvs.sort()
    return {
        "brier_diff_mean": round(statistics.fmean(diffs), 6),
        "brier_diff_ci95": [round(diffs[int(len(diffs) * 0.025)], 6), round(diffs[int(len(diffs) * 0.975)], 6)],
        "clv_mean": round(statistics.fmean(clvs), 6) if clvs else None,
        "clv_ci95": [round(clvs[int(len(clvs) * 0.025)], 6), round(clvs[int(len(clvs) * 0.975)], 6)] if clvs else None,
    }


def _strata(records: list[dict], key_fn) -> list[dict]:
    groups: dict[str, list[dict]] = {}
    for row in records:
        groups.setdefault(str(key_fn(row)), []).append(row)
    output = []
    for name, subset in sorted(groups.items()):
        blend = _metrics(subset, "blended")
        market = _metrics(subset, "market")
        clvs = [row["clv"] for row in subset if row.get("clv") is not None]
        output.append({
            "name": name,
            "n": len(subset),
            "blend_brier": blend["brier"],
            "market_brier": market["brier"],
            "blend_accuracy": blend["accuracy"],
            "market_accuracy": market["accuracy"],
            "clv_mean": round(statistics.fmean(clvs), 6) if clvs else None,
            "positive_clv_rate": round(sum(1 for value in clvs if value > 0) / len(clvs), 6) if clvs else None,
        })
    return output


def _odds_band(odds: float) -> str:
    if odds <= 1.5:
        return "<=1.50"
    if odds <= 2.5:
        return "1.50-2.50"
    if odds <= 4.0:
        return "2.50-4.00"
    return ">4.00"


def _edge_band(edge: float) -> str:
    if edge < 0.05:
        return "<5pp"
    if edge < 0.10:
        return "5-10pp"
    return ">=10pp"


def main() -> int:
    rows = read_rows()
    events = _load_events()
    history = []
    records = []
    for row in rows:
        home_features = team_features(history, row["home"], row["date"], events)
        away_features = team_features(history, row["away"], row["date"], events)
        if home_features and away_features:
            prediction = predict_dixon_coles(home_features, away_features)
            model = prediction["probabilities"]
            blended = blend_probabilities(model, row["market"])
            pick = value_pick(blended, row["market"], row["open_odds"])
            clv = None
            edge = 0.0
            if pick:
                edge = pick["edge"]
                close = row["close_odds"].get(pick["key"], 0)
                if close > 1:
                    clv = row["open_odds"][pick["key"]] / close - 1
            records.append({
                "date": row["date"],
                "league": row["league"],
                "market": row["market"],
                "model": model,
                "blended": blended,
                "actual": outcome(row),
                "open_odds": row["open_odds"],
                "pick": pick,
                "clv": clv,
                "edge": edge,
            })
        history.append(row)

    if not records:
        print("没有可验证记录。")
        return 1
    overall = {
        "n": len(records),
        "model": _metrics(records, "model"),
        "blended": _metrics(records, "blended"),
        "market": _metrics(records, "market"),
        "bootstrap": _bootstrap(records),
        "by_league": _strata(records, lambda row: row["league"]),
        "by_odds_band": _strata(records, lambda row: _odds_band(row["open_odds"][row["pick"]["key"]] if row["pick"] else 3.0)),
        "by_edge_band": _strata(records, lambda row: _edge_band(row["edge"])),
        "by_month": _strata(records, lambda row: row["date"][:7]),
    }
    payload = {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "source": "data/history_matches.csv",
        "overall": overall,
    }
    for path in (OUT, PUBLIC):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"验证 {len(records)} 场")
    for label in ("model", "blended", "market"):
        metrics = overall[label]
        print(f"{label:<10} Brier {metrics['brier']:.4f} LogLoss {metrics['logloss']:.4f} Acc {metrics['accuracy']:.1%}")
    boot = overall["bootstrap"]
    print(f"Brier 差（融合-市场）{boot['brier_diff_mean']:+.5f} CI {boot['brier_diff_ci95']}")
    print(f"CLV 平均 {boot['clv_mean']} CI {boot['clv_ci95']}")
    print(f"已写出：{OUT} / {PUBLIC}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
