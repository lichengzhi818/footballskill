"""XGBoost 三分类模型：历史特征工程、训练、保存与实时预测。"""

from __future__ import annotations

import csv
import json
from datetime import date
from pathlib import Path
from typing import Any

import joblib
import numpy as np

try:
    from xgboost import XGBClassifier
    from sklearn.metrics import accuracy_score, log_loss

    ML_AVAILABLE = True
except Exception:  # 训练环境未安装时，主流程自动回退 Dixon-Coles
    XGBClassifier = None
    accuracy_score = log_loss = None
    ML_AVAILABLE = False

try:
    from predictor import blend_probabilities, form_factor, significant_edge, value_pick
except ModuleNotFoundError:
    from engine.predictor import blend_probabilities, form_factor, significant_edge, value_pick

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "data" / "history_matches.csv"
MODEL_PATH = ROOT / "output" / "model.pkl"
CALIBRATED_PATH = ROOT / "output" / "model_calibrated.pkl"
GATE_PATHS = [ROOT / "data" / "gate.json", ROOT / "web" / "public" / "data" / "gate.json"]
FEATURES = [
    "home_gf5", "home_ga5", "home_ppg5",
    "away_gf5", "away_ga5", "away_ppg5",
    "home_home_gf5", "home_home_ga5", "home_home_ppg5",
    "away_away_gf5", "away_away_ga5", "away_away_ppg5",
    "h2h_home_rate", "h2h_count",
    "home_rest", "away_rest",
    "market_home", "market_draw", "market_away", "overround",
]
# 准入判定使用相对市场 Brier/LogLoss/CLV，不再使用绝对 Accuracy 阈值。


def _num(value: Any, default: float = 0.0) -> float:
    try:
        out = float(value)
        return out if out == out else default
    except (TypeError, ValueError):
        return default


def _brier(probs: np.ndarray, labels: np.ndarray) -> float:
    onehot = np.zeros_like(probs)
    onehot[np.arange(len(labels)), labels] = 1
    return float(np.mean(np.sum((probs - onehot) ** 2, axis=1)))


def _clv(probs: np.ndarray, records: list[dict]) -> float:
    values = []
    for index, record in enumerate(records):
        best = None
        for key_index, key in enumerate(("home", "draw", "away")):
            prob = float(probs[index][key_index])
            market = float(record["market"][key])
            price = float(record["odds"][key])
            edge = prob - market
            if prob >= 0.40 and edge >= 0.03 and price > 1:
                candidate = (edge, prob, key)
                if best is None or candidate > best:
                    best = candidate
        if not best:
            continue
        key = best[2]
        close = float(record.get("close_odds", {}).get(key) or 0)
        if close > 1:
            values.append(float(record["odds"][key]) / close - 1)
    return round(sum(values) / len(values), 6) if values else 0.0


def _summary(games: list[dict], venue: str | None = None) -> dict:
    selected = [game for game in games if venue is None or game["venue"] == venue][-5:]
    if not selected:
        return {"gf": 0.0, "ga": 0.0, "ppg": 1.0, "n": 0}
    gf = sum(game["gf"] for game in selected) / len(selected)
    ga = sum(game["ga"] for game in selected) / len(selected)
    ppg = sum(3 if game["gf"] > game["ga"] else 1 if game["gf"] == game["ga"] else 0
              for game in selected) / len(selected)
    return {"gf": round(gf, 4), "ga": round(ga, 4), "ppg": round(ppg, 4), "n": len(selected)}


def _market(odds: dict) -> tuple[dict, float]:
    raw = {key: 1.0 / odds[key] for key in ("home", "draw", "away")}
    total = sum(raw.values())
    return {key: raw[key] / total for key in raw}, total - 1


def _row_features(
    home_games: list[dict],
    away_games: list[dict],
    h2h: list[dict],
    rest_home: int,
    rest_away: int,
    market: dict,
    overround: float,
) -> list[float]:
    home = _summary(home_games)
    away = _summary(away_games)
    home_venue = _summary(home_games, "home")
    away_venue = _summary(away_games, "away")
    h2h_home_wins = sum(1 for result in h2h if result == "home")
    h2h_rate = h2h_home_wins / len(h2h) if h2h else 0.5
    return [
        home["gf"], home["ga"], home["ppg"],
        away["gf"], away["ga"], away["ppg"],
        home_venue["gf"], home_venue["ga"], home_venue["ppg"],
        away_venue["gf"], away_venue["ga"], away_venue["ppg"],
        h2h_rate, len(h2h),
        rest_home, rest_away,
        market["home"], market["draw"], market["away"], overround,
    ]


def build_dataset(
    path: Path = HISTORY,
    return_records: bool = False,
) -> tuple[np.ndarray, np.ndarray, list]:
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        rows = [row for row in csv.DictReader(fh) if row.get("date")]
    rows.sort(key=lambda row: (row["date"], row.get("event_id") or ""))
    team_games: dict[str, list[dict]] = {}
    last_date: dict[str, date] = {}
    h2h: dict[tuple[str, str], list[str]] = {}
    X, y, dates = [], [], []
    records = []
    for row in rows:
        home, away = row["home"], row["away"]
        try:
            home_goals, away_goals = int(float(row["home_goals"])), int(float(row["away_goals"]))
            odds = {
                "home": float(row["open_home"]), "draw": float(row["open_draw"]),
                "away": float(row["open_away"]),
            }
            day = date.fromisoformat(row["date"])
        except (TypeError, ValueError, KeyError):
            continue
        market, overround = _market(odds)
        rest_home = (day - last_date[home]).days if home in last_date else 7
        rest_away = (day - last_date[away]).days if away in last_date else 7
        pair = (home, away)
        features = _row_features(
            team_games.get(home, []), team_games.get(away, []),
            h2h.get(pair, []), max(1, min(30, rest_home)), max(1, min(30, rest_away)),
            market, overround,
        )
        label = 0 if home_goals > away_goals else 1 if home_goals == away_goals else 2
        X.append(features)
        y.append(label)
        dates.append(row["date"])
        records.append({
            "date": row["date"], "home": home, "away": away,
            "league": row.get("league") or "",
            "home_goals": home_goals, "away_goals": away_goals,
            "odds": odds, "market": market, "actual": label,
            "close_odds": {
                "home": float(row.get("close_home") or row["open_home"]),
                "draw": float(row.get("close_draw") or row["open_draw"]),
                "away": float(row.get("close_away") or row["open_away"]),
            },
        })
        team_games.setdefault(home, []).append({"date": row["date"], "venue": "home",
                                                "gf": home_goals, "ga": away_goals})
        team_games.setdefault(away, []).append({"date": row["date"], "venue": "away",
                                                "gf": away_goals, "ga": home_goals})
        last_date[home] = last_date[away] = day
        h2h.setdefault(pair, []).append(
            "home" if label == 0 else "draw" if label == 1 else "away"
        )
        # 反向交锋也记录，供下一次主客互换使用
        h2h.setdefault((away, home), []).append(
            "away" if label == 0 else "draw" if label == 1 else "home"
        )
    if return_records:
        return np.asarray(X, dtype=float), np.asarray(y, dtype=int), records
    return np.asarray(X, dtype=float), np.asarray(y, dtype=int), dates


def train(path: Path = HISTORY, output: Path = MODEL_PATH) -> dict:
    if not ML_AVAILABLE:
        raise RuntimeError("xgboost / scikit-learn 未安装")
    X, y, records = build_dataset(path, return_records=True)
    if len(X) < 200:
        raise RuntimeError(f"样本不足：{len(X)}")
    split = int(len(X) * 0.8)
    model = XGBClassifier(
        n_estimators=300, max_depth=4, learning_rate=0.05,
        subsample=0.85, colsample_bytree=0.85,
        objective="multi:softprob", num_class=3,
        eval_metric="mlogloss", n_jobs=4, random_state=42,
    )
    model.fit(X[:split], y[:split])
    predicted = model.predict(X[split:])
    accuracy = float(accuracy_score(y[split:], predicted))
    proba = model.predict_proba(X[split:])
    loss = float(log_loss(y[split:], proba, labels=[0, 1, 2]))
    market = X[split:][:, 16:19]
    market_pred = np.argmax(market, axis=1)
    market_accuracy = float(accuracy_score(y[split:], market_pred))
    market_loss = float(log_loss(y[split:], market, labels=[0, 1, 2]))
    brier = _brier(proba, y[split:])
    market_brier = _brier(market, y[split:])
    clv = _clv(proba, records[split:])
    payload = {
        "model": model,
        "features": FEATURES,
        "accuracy": accuracy,
        "brier": brier,
        "market_brier": market_brier,
        "logloss": loss,
        "market_logloss": market_loss,
        "clv": clv,
        "market_accuracy": market_accuracy,
        "train_size": split,
        "test_size": len(X) - split,
        "trained_at": str(date.today()),
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    joblib.dump(payload, output)
    print(f"样本 {len(X)}，训练 {split}，测试 {len(X)-split}")
    print(f"XGBoost Accuracy {accuracy:.2%}  LogLoss {loss:.4f}")
    print(f"市场基准 Accuracy {market_accuracy:.2%}")
    print(f"模型已保存：{output}")
    return {key: value for key, value in payload.items() if key != "model"}


def _load() -> dict | None:
    path = CALIBRATED_PATH if CALIBRATED_PATH.is_file() else MODEL_PATH
    if not path.is_file():
        return None
    try:
        return joblib.load(path)
    except Exception:
        return None


def _gate_allows_ml() -> tuple[bool, str]:
    path = next((item for item in GATE_PATHS if item.is_file()), None)
    if not path:
        return False, "缺少 gate.json，按 fail-closed 处理"
    try:
        gate = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return False, f"gate.json 读取失败：{exc}"
    if gate.get("mode") != "live" or gate.get("active") is not False:
        return False, "闸门为 observation/fail，禁止 ML 预测"
    return True, ""


def _live_features(row: dict, data: dict) -> list[float]:
    home = data.get("home") or {}
    away = data.get("away") or {}
    home_stats = home.get("last5") or {}
    away_stats = away.get("last5") or {}
    home_venue = home.get("venue_last5") or {}
    away_venue = away.get("venue_last5") or {}
    h2h = data.get("h2h") or {}
    h2h_count = int(h2h.get("matches") or 0)
    h2h_rate = (float(h2h.get("home_wins") or 0) / h2h_count) if h2h_count else 0.5

    def ppg(stats):
        matches = float(stats.get("matches") or 0)
        if not matches:
            return 1.0
        return (float(stats.get("w") or 0) * 3 + float(stats.get("d") or 0)) / matches

    def avg(stats, key):
        return float(stats.get(key) or 0.0)

    market = {
        "home": float(row.get("home_win_prob") or 0),
        "draw": float(row.get("draw_prob") or 0),
        "away": float(row.get("away_win_prob") or 0),
    }
    total = sum(market.values()) or 1.0
    market = {key: value / total for key, value in market.items()}
    overround = sum(1.0 / float(row[key]) for key in ("home_win", "draw", "away_win")) - 1
    return [
        avg(home_stats, "gf_pg"), avg(home_stats, "ga_pg"), ppg(home_stats),
        avg(away_stats, "gf_pg"), avg(away_stats, "ga_pg"), ppg(away_stats),
        avg(home_venue, "gf_pg"), avg(home_venue, "ga_pg"), ppg(home_venue),
        avg(away_venue, "gf_pg"), avg(away_venue, "ga_pg"), ppg(away_venue),
        h2h_rate, h2h_count,
        float(home.get("rest_days") or 7), float(away.get("rest_days") or 7),
        market["home"], market["draw"], market["away"], overround,
    ]


def apply_ml_predictions(rows: list[dict], fundamentals: dict) -> list[dict]:
    payload = _load()
    if not payload:
        print("ML：未找到模型，继续使用 Dixon-Coles")
        return rows
    allowed, reason = _gate_allows_ml()
    if not allowed:
        print(f"ML：{reason}，回退 Dixon-Coles")
        return rows
    brier = payload.get("brier")
    market_brier = payload.get("market_brier")
    logloss = payload.get("logloss")
    market_logloss = payload.get("market_logloss")
    clv = payload.get("clv")
    if None in (brier, market_brier, logloss, market_logloss, clv):
        print("ML：模型缺少相对市场/CLV指标，回退 Dixon-Coles")
        return rows
    if (float(brier) > float(market_brier) + 0.005
            or float(logloss) > float(market_logloss)
            or float(clv) <= 0):
        print(
            "ML：未通过相对市场准入 "
            f"(Brier {brier:.4f} vs {market_brier:.4f}, "
            f"LogLoss {logloss:.4f} vs {market_logloss:.4f}, CLV {clv:+.2%})，"
            "回退 Dixon-Coles"
        )
        return rows
    model = payload["model"]
    matches = fundamentals.get("matches", fundamentals) if isinstance(fundamentals, dict) else {}
    updated = 0
    for row in rows:
        data = matches.get(str(row.get("match_id")))
        if not data:
            continue
        try:
            features = np.asarray([_live_features(row, data)], dtype=float)
            proba = model.predict_proba(features)[0]
            temperature = float(payload.get("temperature") or 1.0)
            if temperature != 1.0:
                logits = np.log(np.clip(proba, 1e-9, 1.0)) / temperature
                logits -= logits.max()
                exp = np.exp(logits)
                proba = exp / exp.sum()
        except Exception:
            continue
        model_probs = {"home": float(proba[0]), "draw": float(proba[1]), "away": float(proba[2])}
        market = {
            "home": float(row.get("home_win_prob") or 0),
            "draw": float(row.get("draw_prob") or 0),
            "away": float(row.get("away_win_prob") or 0),
        }
        total = sum(market.values()) or 1.0
        market = {key: value / total for key, value in market.items()}
        blended = blend_probabilities(model_probs, market)
        edge = significant_edge(model_probs, market)
        pick = value_pick(model_probs, market, {
            "home": float(row.get("home_win") or 0),
            "draw": float(row.get("draw") or 0),
            "away": float(row.get("away_win") or 0),
        })
        row.update({
            "model_home_prob": round(model_probs["home"], 6),
            "model_draw_prob": round(model_probs["draw"], 6),
            "model_away_prob": round(model_probs["away"], 6),
            "blend_home_prob": round(blended["home"], 6),
            "blend_draw_prob": round(blended["draw"], 6),
            "blend_away_prob": round(blended["away"], 6),
            "model_source": "xgboost",
            "model_edge": round(edge["edge"], 6),
            "model_edge_abs": round(abs(edge["edge"]), 6),
            "model_edge_key": edge["key"],
            "model_significant": "1" if edge["significant"] else "0",
            "model_pick": pick["key"] if pick else "",
            "model_pick_ev": round(pick["ev"], 6) if pick else "",
            "model_meta": json.dumps({
                "ml_accuracy": payload.get("accuracy"),
                "temperature": payload.get("temperature", 1.0),
                "features": FEATURES,
                "form": {
                    "home_last5": data.get("home", {}).get("last5"),
                    "away_last5": data.get("away", {}).get("last5"),
                    "home_venue_last5": data.get("home", {}).get("venue_last5"),
                    "away_venue_last5": data.get("away", {}).get("venue_last5"),
                    "home_factor": form_factor(data.get("home", {}).get("last5")),
                    "away_factor": form_factor(data.get("away", {}).get("last5")),
                },
            }, ensure_ascii=False),
        })
        updated += 1
    print(f"ML：XGBoost 已接入 {updated}/{len(rows)} 场")
    return rows


if __name__ == "__main__":
    train()
