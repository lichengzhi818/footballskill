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
from datetime import date, timedelta
from pathlib import Path

from predictor import (
    DEFAULT_LEAGUE_AWAY,
    DEFAULT_LEAGUE_HOME,
    brier_score,
    blend_probabilities,
    log_loss,
    predict_dixon_coles,
    value_pick,
    weighted_team_features,
)

ROOT = Path(__file__).resolve().parent.parent
SAMPLE = ROOT / "data" / "backtest_matches.csv"
HISTORY = ROOT / "data" / "history_matches.csv"
EVENTS = ROOT / "data" / "team_events.csv"
OUTCOMES = ("home", "draw", "away")
HALF_LIFE_DAYS = 90.0


def _probabilities(odds: dict) -> dict:
    raw = {key: 1.0 / float(odds[key]) for key in OUTCOMES}
    total = sum(raw.values())
    return {key: raw[key] / total for key in OUTCOMES}


def _load_events() -> list[dict]:
    if not EVENTS.is_file():
        return []
    events = []
    with EVENTS.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if not row.get("date") or str(row["date"]).startswith("#"):
                continue
            events.append({
                "date": row["date"].strip(),
                "team": (row.get("team") or "").strip(),
                "event_type": (row.get("event_type") or "").strip().lower(),
                "detail": (row.get("detail") or "").strip(),
            })
    return events


def _team_games(history: list[dict], team: str) -> list[dict]:
    games = []
    for row in history:
        if row["home"] == team:
            games.append({"date": row["date"], "venue": "home",
                          "gf": row["home_goals"], "ga": row["away_goals"]})
        elif row["away"] == team:
            games.append({"date": row["date"], "venue": "away",
                          "gf": row["away_goals"], "ga": row["home_goals"]})
    return games


def team_features(history: list[dict], team: str, as_of: str, events: list[dict]) -> dict | None:
    return weighted_team_features(
        _team_games(history, team),
        as_of,
        team=team,
        events=events,
        half_life_days=HALF_LIFE_DAYS,
    )


def outcome(row: dict) -> str:
    if row["home_goals"] > row["away_goals"]:
        return "home"
    if row["home_goals"] == row["away_goals"]:
        return "draw"
    return "away"


def read_rows() -> list[dict]:
    path = HISTORY if HISTORY.is_file() else SAMPLE
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = []
        for row in csv.DictReader(fh):
            if not row.get("date"):
                continue
            history = "open_home" in row
            if history:
                open_odds = {
                    "home": float(row["open_home"]),
                    "draw": float(row["open_draw"]),
                    "away": float(row["open_away"]),
                }
                close_odds = {
                    "home": float(row["close_home"]),
                    "draw": float(row["close_draw"]),
                    "away": float(row["close_away"]),
                }
                market = _probabilities(open_odds)
            else:
                market = {
                    "home": float(row["market_home"]),
                    "draw": float(row["market_draw"]),
                    "away": float(row["market_away"]),
                }
                open_odds = {key: 1.0 / market[key] for key in OUTCOMES}
                close_odds = dict(open_odds)
            rows.append({
                "date": row["date"],
                "home": row["home"],
                "away": row["away"],
                "home_goals": int(row["home_goals"]),
                "away_goals": int(row["away_goals"]),
                "market": market,
                "open_odds": open_odds,
                "close_odds": close_odds,
                "event_id": row.get("event_id") or "",
                "league": row.get("league") or "",
            })
    return sorted(rows, key=lambda item: (item["date"], item["event_id"]))


def main() -> None:
    rows = read_rows()
    events = _load_events()
    history: list[dict] = []
    records = []
    for row in rows:
        home_features = team_features(history, row["home"], row["date"], events)
        away_features = team_features(history, row["away"], row["date"], events)
        if home_features and away_features:
            prediction = predict_dixon_coles(home_features, away_features)
            model = prediction["probabilities"]
            blended = blend_probabilities(model, row["market"])
            actual = outcome(row)
            pick = value_pick(blended, row["market"], row["open_odds"])
            clv = None
            if pick:
                bet_odds = row["open_odds"][pick["key"]]
                close_odds = row["close_odds"][pick["key"]]
                if close_odds > 1:
                    clv = bet_odds / close_odds - 1
            records.append({
                "date": row["date"],
                "match": row["home"] + " vs " + row["away"],
                "actual": actual,
                "model": model,
                "blended": blended,
                "market": row["market"],
                "lambda": (prediction["lambda_home"], prediction["lambda_away"]),
                "effective": min(
                    home_features.get("effective_matches", 0),
                    away_features.get("effective_matches", 0),
                ),
                "pick": pick["key"] if pick else None,
                "clv": clv,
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

    def metrics(key: str, subset: list[dict] | None = None) -> tuple[float, float, float]:
        data = subset if subset is not None else records
        brier = statistics.fmean(
            brier_score(record[key], record["actual"]) for record in data
        )
        loss = statistics.fmean(
            log_loss(record[key], record["actual"]) for record in data
        )
        accuracy = statistics.fmean(
            1.0 if max(OUTCOMES, key=lambda k: record[key][k]) == record["actual"] else 0.0
            for record in data
        )
        return brier, loss, accuracy

    print("-" * 78)
    print(f"有效回测场次: {len(records)} · 时间半衰期 {HALF_LIFE_DAYS:.0f} 天 · 事件 {len(events)} 条")
    for label, key in (("Dixon-Coles", "model"), ("60/40 融合", "blended"), ("市场", "market")):
        brier, loss, accuracy = metrics(key)
        print(f"{label:<12} Brier {brier:.4f}   LogLoss {loss:.4f}   Acc {accuracy:.1%}")

    clvs = [record["clv"] for record in records if record["clv"] is not None]
    if clvs:
        print(f"CLV        平均 {statistics.fmean(clvs) * 100:+.2f}%   "
              f"正 CLV {sum(1 for value in clvs if value > 0) / len(clvs):.1%}   "
              f"样本 {len(clvs)}")

    if records:
        latest = max(date.fromisoformat(record["date"]) for record in records)
        recent = [
            record for record in records
            if date.fromisoformat(record["date"]) >= latest - timedelta(days=90)
        ]
        if recent:
            print("-" * 78)
            print(f"最近 90 天验证（{len(recent)} 场）")
            for label, key in (("Dixon-Coles", "model"), ("60/40 融合", "blended"), ("市场", "market")):
                brier, loss, accuracy = metrics(key, recent)
                print(f"{label:<12} Brier {brier:.4f}   LogLoss {loss:.4f}   Acc {accuracy:.1%}")
    print("-" * 78)
    print("注：使用 football-data.co.uk 真实赛果与开盘/收盘赔率；跨五大联赛三赛季，仍需按联赛分层验证。")


if __name__ == "__main__":
    main()
