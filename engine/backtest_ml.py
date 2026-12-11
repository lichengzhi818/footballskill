"""XGBoost 走样本外回测：只用训练集训练，测试集模拟资金曲线。"""

from __future__ import annotations

import json
import statistics
from collections import defaultdict
from datetime import date
from pathlib import Path

import joblib
import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
from sklearn.metrics import accuracy_score, log_loss

try:
    from ml_model import MODEL_PATH, _load, build_dataset
except ModuleNotFoundError:
    from engine.ml_model import MODEL_PATH, _load, build_dataset

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "output" / "backtest_ml_curve.png"
INITIAL = 10_000.0
MAX_STAKE_PCT = 0.04
MIN_EDGE = 0.03
MIN_PROB = 0.40
OUTCOMES = ("home", "draw", "away")


def _ticket(label: str, legs: list[dict], stake: float) -> dict:
    odds = 1.0
    for leg in legs:
        odds *= leg["odds"]
    return {"label": label, "legs": legs, "odds": odds, "stake": stake}


def _settle(ticket: dict) -> float:
    return ticket["stake"] * (ticket["odds"] - 1) if all(
        leg["actual"] == leg["key"] for leg in ticket["legs"]
    ) else -ticket["stake"]


def _brier(probs: np.ndarray, labels: np.ndarray) -> float:
    onehot = np.zeros_like(probs)
    onehot[np.arange(len(labels)), labels] = 1
    return float(np.mean(np.sum((probs - onehot) ** 2, axis=1)))


def _metrics(probs: np.ndarray, labels: np.ndarray) -> dict:
    if not len(labels):
        return {}
    pred = np.argmax(probs, axis=1)
    return {
        "n": int(len(labels)),
        "accuracy": round(float(accuracy_score(labels, pred)), 6),
        "brier": round(_brier(probs, labels), 6),
        "logloss": round(float(log_loss(labels, probs, labels=[0, 1, 2])), 6),
    }


def _strata(records: list[dict], proba: np.ndarray, key_fn) -> dict:
    groups: dict[str, list[int]] = defaultdict(list)
    for index, record in enumerate(records):
        groups[str(key_fn(record, proba[index]))].append(index)
    result = {}
    for name in sorted(groups):
        indices = groups[name]
        result[name] = _metrics(proba[indices], np.asarray(
            [records[index]["actual"] for index in indices]
        ))
    return result


def _calibration(records: list[dict], proba: np.ndarray) -> list[dict]:
    buckets = [(0.33, 0.40), (0.40, 0.50), (0.50, 0.60), (0.60, 1.01)]
    output = []
    for low, high in buckets:
        indices = []
        for index, record in enumerate(records):
            confidence = float(np.max(proba[index]))
            if low <= confidence < high:
                indices.append(index)
        if not indices:
            continue
        labels = np.asarray([records[index]["actual"] for index in indices])
        pred = np.argmax(proba[indices], axis=1)
        output.append({
            "range": f"{low:.2f}-{high:.2f}",
            "n": len(indices),
            "avg_confidence": round(float(np.mean(np.max(proba[indices], axis=1))), 4),
            "accuracy": round(float(accuracy_score(labels, pred)), 4),
        })
    return output


def main() -> int:
    payload = joblib.load(MODEL_PATH) if MODEL_PATH.is_file() else None
    if not payload:
        print("缺少 output/model.pkl，请先运行 python engine/ml_model.py")
        return 1
    X, y, records = build_dataset(return_records=True)
    split = int(payload.get("train_size") or int(len(X) * 0.8))
    test_x, test_y, test_records = X[split:], y[split:], records[split:]
    model = payload["model"]
    proba = model.predict_proba(test_x)
    pred = np.argmax(proba, axis=1)
    accuracy = accuracy_score(test_y, pred)
    loss = log_loss(test_y, proba, labels=[0, 1, 2])
    market = np.asarray([
        [record["market"]["home"], record["market"]["draw"], record["market"]["away"]]
        for record in test_records
    ])
    market_pred = np.argmax(market, axis=1)
    market_accuracy = accuracy_score(test_y, market_pred)
    market_loss = log_loss(test_y, market, labels=[0, 1, 2])
    market_brier = _brier(market, test_y)

    def odds_band(record, probs):
        price = float(record["odds"][OUTCOMES[int(np.argmax(probs))]])
        if price <= 1.5:
            return "<=1.50"
        if price <= 2.5:
            return "1.50-2.50"
        if price <= 4.0:
            return "2.50-4.00"
        return ">4.00"

    def edge_band(record, probs):
        edge = max(
            float(probs[index]) - float(record["market"][key])
            for index, key in enumerate(OUTCOMES)
        )
        if edge < 0.05:
            return "<5pp"
        if edge < 0.10:
            return "5-10pp"
        return ">=10pp"

    def season(record, probs):
        year, month = int(record["date"][:4]), int(record["date"][5:7])
        start = year if month >= 7 else year - 1
        return f"{start}-{start + 1}"

    strata = {
        "league": _strata(test_records, proba, lambda record, probs: record["league"]),
        "odds": _strata(test_records, proba, odds_band),
        "edge": _strata(test_records, proba, edge_band),
        "month": _strata(test_records, proba, lambda record, probs: record["date"][:7]),
        "season": _strata(test_records, proba, season),
    }
    calibration = _calibration(test_records, proba)
    report = {
        "training": split,
        "test": len(test_records),
        "accuracy": round(float(accuracy), 6),
        "market_accuracy": round(float(market_accuracy), 6),
        "brier": round(_brier(proba, test_y), 6),
        "market_brier": round(market_brier, 6),
        "logloss": round(float(loss), 6),
        "market_logloss": round(float(market_loss), 6),
        "strata": strata,
        "calibration": calibration,
    }
    report_path = ROOT / "data" / "ml_backtest.json"
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    bankroll = INITIAL
    peak = bankroll
    max_drawdown = 0.0
    total_staked = 0.0
    total_pnl = 0.0
    wins = 0
    tickets = []
    curve = [{"date": "", "equity": bankroll}]

    by_date: dict[str, list[dict]] = {}
    for index, record in enumerate(test_records):
        candidates = []
        for key_index, key in enumerate(OUTCOMES):
            prob = float(proba[index][key_index])
            market_prob = float(record["market"][key])
            price = float(record["odds"][key])
            edge = prob - market_prob
            ev = prob * price - 1
            if prob < MIN_PROB or edge < MIN_EDGE:
                continue
            if ev > 0.30 or edge > 0.15 or (price > 5.0 and prob <= 0.30):
                continue
            candidates.append({
                "key": key, "prob": prob, "market": market_prob,
                "edge": edge, "odds": price, "actual": OUTCOMES[int(record["actual"])],
                "match": f"{record['home']} vs {record['away']}",
            })
        if candidates:
            best = max(candidates, key=lambda item: (item["edge"], item["prob"]))
            by_date.setdefault(record["date"], []).append(best)

    for day in sorted(by_date):
        top = sorted(
            by_date[day], key=lambda item: (item["edge"], item["prob"]), reverse=True
        )[:3]
        if len(top) >= 3:
            pairs = [(top[0], top[1]), (top[0], top[2]), (top[1], top[2])]
            day_tickets = [
                _ticket(f"{a['match']} + {b['match']}", [a, b],
                        min(bankroll * MAX_STAKE_PCT, bankroll / 3))
                for a, b in pairs
            ]
        elif len(top) == 2:
            day_tickets = [_ticket(f"{top[0]['match']} + {top[1]['match']}", top,
                                   min(bankroll * MAX_STAKE_PCT, bankroll))]
        else:
            day_tickets = [_ticket(top[0]["match"], top,
                                   min(bankroll * MAX_STAKE_PCT, bankroll))]
        day_pnl = 0.0
        for ticket in day_tickets:
            pnl = _settle(ticket)
            day_pnl += pnl
            total_staked += ticket["stake"]
            total_pnl += pnl
            if pnl > 0:
                wins += 1
            tickets.append(ticket)
        bankroll += day_pnl
        peak = max(peak, bankroll)
        max_drawdown = max(max_drawdown, peak - bankroll)
        curve.append({"date": day, "equity": round(bankroll, 2)})

    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    fig, ax = plt.subplots(figsize=(12, 5))
    xs = list(range(len(curve)))
    ys = [item["equity"] for item in curve]
    ax.plot(xs, ys, color="#d62728", linewidth=1.8)
    ax.axhline(INITIAL, color="#888888", linestyle="--", linewidth=1)
    ax.fill_between(xs, INITIAL, ys, alpha=0.12, color="#d62728")
    ax.set_title("XGBoost Out-of-Sample Equity Curve")
    ax.set_xlabel("Settled day")
    ax.set_ylabel("Bankroll (CNY)")
    ax.grid(alpha=0.25)
    if len(curve) > 1:
        step = max(1, len(curve) // 10)
        ax.set_xticks(xs[::step])
        ax.set_xticklabels([curve[i]["date"] for i in range(0, len(curve), step)],
                           rotation=30, ha="right", fontsize=7)
    fig.tight_layout()
    fig.savefig(OUTPUT, dpi=140)
    plt.close(fig)

    bets = len(tickets)
    win_rate = wins / bets if bets else 0.0
    roi = total_pnl / total_staked if total_staked else 0.0
    print("=" * 64)
    print("XGBoost 样本外回测")
    print("=" * 64)
    print(f"训练样本      : {split}")
    print(f"测试样本      : {len(test_records)}")
    print(f"测试 Accuracy : {accuracy:.2%}")
    print(f"市场 Accuracy : {market_accuracy:.2%}")
    print(f"XGBoost Brier : {_brier(proba, test_y):.4f}")
    print(f"市场 Brier    : {market_brier:.4f}")
    print(f"XGBoost LogLoss: {loss:.4f}")
    print(f"市场 LogLoss  : {market_loss:.4f}")
    print(f"下注张数      : {bets}")
    print(f"票胜率        : {win_rate:.1%}")
    print(f"总投入        : {total_staked:.2f} 元")
    print(f"总盈亏        : {total_pnl:+.2f} 元")
    print(f"总 ROI        : {roi:+.2%}")
    print(f"最大回撤      : {max_drawdown:.2f} 元")
    print(f"最终本金      : {bankroll:.2f} 元")
    print(f"资金曲线      : {OUTPUT}")
    print(f"分层报告      : {report_path}")
    print("-" * 64)
    for name in ("league", "odds", "edge", "season"):
        print(f"[{name}]")
        for key, value in report["strata"][name].items():
            print(f"  {key:<14} n={value['n']:<4} Acc {value['accuracy']:.1%} "
                  f"Brier {value['brier']:.4f}")
    print("[calibration]")
    for row in calibration:
        print(f"  {row['range']} n={row['n']:<4} "
              f"confidence {row['avg_confidence']:.1%} accuracy {row['accuracy']:.1%}")
    if bankroll < INITIAL:
        print("警告：XGBoost 样本外仍无法战胜抽水，严禁实盘。")
    else:
        print("提示：样本外为正收益，仍需 walk-forward 重训复核。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
