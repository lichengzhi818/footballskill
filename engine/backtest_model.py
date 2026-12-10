"""Dixon-Coles 本地回测：滚动使用赛前历史，不泄漏未来赛果。

运行：
    python engine/backtest_model.py

数据：
    data/backtest_matches.csv
    列为 date,home,away,home_goals,away_goals,market_home,market_draw,market_away
    这是用于验证管线的小样本，市场概率为示例值；替换成真实历史数据即可复用。
"""

from __future__ import annotations

import csv
import statistics
from pathlib import Path

from predictor import (
    DEFAULT_LEAGUE_AWAY,
    DEFAULT_LEAGUE_HOME,
    brier_score,
    blend_probabilities,
    log_loss,
    predict_dixon_coles,
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "data" / "backtest_matches.csv"
OUTCOMES = ("home", "draw", "away")


def team_features(history: list[dict], team: str) -> dict | None:
    games = []
    for row in history:
        if row["home"] == team:
            games.append({"gf": row["home_goals"], "ga": row["away_goals"], "venue": "home"})
        elif row["away"] == team:
            games.append({"gf": row["away_goals"], "ga": row["home_goals"], "venue": "away"})
    if not games:
        return None
    last = games[-5:]
    gf = sum(g["gf"] for g in last) / len(last)
    ga = sum(g["ga"] for g in last) / len(last)
    home = [g for g in last if g["venue"] == "home"]
    away = [g for g in last if g["venue"] == "away"]
    features = {
        "matches": len(last),
        "gf_pg": gf,
        "ga_pg": ga,
    }
    if home:
        features["home_gf_pg"] = sum(g["gf"] for g in home) / len(home)
        features["home_ga_pg"] = sum(g["ga"] for g in home) / len(home)
    if away:
        features["away_gf_pg"] = sum(g["gf"] for g in away) / len(away)
        features["away_ga_pg"] = sum(g["ga"] for g in away) / len(away)
    return features


def outcome(row: dict) -> str:
    if row["home_goals"] > row["away_goals"]:
        return "home"
    if row["home_goals"] == row["away_goals"]:
        return "draw"
    return "away"


def read_rows() -> list[dict]:
    with SAMPLE.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = []
        for row in csv.DictReader(fh):
            rows.append({
                "date": row["date"],
                "home": row["home"],
                "away": row["away"],
                "home_goals": int(row["home_goals"]),
                "away_goals": int(row["away_goals"]),
                "market": {
                    "home": float(row["market_home"]),
                    "draw": float(row["market_draw"]),
                    "away": float(row["market_away"]),
                },
            })
    return sorted(rows, key=lambda item: item["date"])


def main() -> None:
    rows = read_rows()
    history: list[dict] = []
    records = []
    for row in rows:
        home_features = team_features(history, row["home"])
        away_features = team_features(history, row["away"])
        if home_features and away_features:
            prediction = predict_dixon_coles(home_features, away_features)
            model = prediction["probabilities"]
            blended = blend_probabilities(model, row["market"])
            actual = outcome(row)
            records.append({
                "date": row["date"],
                "match": row["home"] + " vs " + row["away"],
                "actual": actual,
                "model": model,
                "blended": blended,
                "market": row["market"],
                "lambda": (prediction["lambda_home"], prediction["lambda_away"]),
            })
        history.append(row)

    if not records:
        print("样本不足，无法回测；至少需要同一支球队出现过两次。")
        return

    print("=" * 78)
    print("Dixon-Coles / 60-40 融合 vs 市场（滚动样本，不含未来赛果）")
    print("=" * 78)
    print(f"{'日期':<12}{'比赛':<28}{'赛果':<7}{'模型':<8}{'融合':<8}{'市场':<8}")
    for record in records:
        def pick(prob):
            return max(OUTCOMES, key=lambda key: prob[key])
        print(
            f"{record['date']:<12}{record['match'][:26]:<28}"
            f"{record['actual']:<7}{pick(record['model']):<8}"
            f"{pick(record['blended']):<8}{pick(record['market']):<8}"
        )

    def metrics(key: str) -> tuple[float, float, float]:
        brier = statistics.fmean(
            brier_score(record[key], record["actual"]) for record in records
        )
        loss = statistics.fmean(
            log_loss(record[key], record["actual"]) for record in records
        )
        accuracy = statistics.fmean(
            1.0 if max(OUTCOMES, key=lambda k: record[key][k]) == record["actual"] else 0.0
            for record in records
        )
        return brier, loss, accuracy

    print("-" * 78)
    print(f"有效回测场次: {len(records)}")
    for label, key in (("Dixon-Coles", "model"), ("60/40 融合", "blended"), ("市场", "market")):
        brier, loss, accuracy = metrics(key)
        print(f"{label:<12} Brier {brier:.4f}   LogLoss {loss:.4f}   Acc {accuracy:.1%}")
    print("-" * 78)
    print("注：这是小样本示例数据，结论只用于验证管线；真实结论需要完整历史赛季。")


if __name__ == "__main__":
    main()
