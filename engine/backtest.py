"""真实历史回测：Dixon-Coles + 模型优势过滤 + 资金曲线。

运行：
    python engine/backtest.py

数据：
    data/history_matches.csv
    football-data.co.uk 五大联赛真实赛果与开盘/收盘赔率

策略：
    - 初始本金 10000
    - 单注最高 4%
    - 每个比赛日取出模型优势最大的 1~3 场
    - 3 场时打 AB/AC/BC 三注 2串1；2 场打一注；1 场打单关
    - 模型优势 >= 3pp，概率 >= 40%，异常高 EV/偏离过滤
    - 用开盘赔率结算，不使用未来信息
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from datetime import date
from pathlib import Path

import matplotlib

matplotlib.use("Agg")
import matplotlib.pyplot as plt

try:
    from backtest_model import _load_events, _team_games, read_rows, team_features
    from predictor import blend_probabilities, predict_dixon_coles, weighted_team_features
except ModuleNotFoundError:
    from engine.backtest_model import _load_events, _team_games, read_rows, team_features
    from engine.predictor import blend_probabilities, predict_dixon_coles, weighted_team_features

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "data" / "history_matches.csv"
OUTPUT = ROOT / "output" / "backtest_curve.png"
INITIAL_BANKROLL = 10_000.0
MAX_STAKE_PCT = 0.04
MIN_EDGE = 0.03
MIN_PROB = 0.40
OUTCOMES = ("home", "draw", "away")
HALF_LIFE_DAYS = 90.0


def _stats(games: list[dict]) -> dict | None:
    if not games:
        return None
    wins = draws = losses = 0
    gf = ga = 0.0
    for game in games:
        gf += game["gf"]
        ga += game["ga"]
        if game["gf"] > game["ga"]:
            wins += 1
        elif game["gf"] == game["ga"]:
            draws += 1
        else:
            losses += 1
    return {
        "matches": len(games), "w": wins, "d": draws, "l": losses,
        "gf": round(gf, 2), "ga": round(ga, 2),
        "gf_pg": round(gf / len(games), 4), "ga_pg": round(ga / len(games), 4),
    }


def _features(history: list[dict], team: str, as_of: str, events: list[dict]) -> dict | None:
    """滚动特征，附加近5场与主/客场近5场，避免未来数据。"""
    games = _team_games(history, team)
    games.sort(key=lambda row: row["date"], reverse=True)
    features = weighted_team_features(
        games, as_of, team=team, events=events, half_life_days=HALF_LIFE_DAYS
    )
    if not features:
        return None
    features["last5"] = _stats(games[:5])
    venue = "home" if team == "" else None
    features["venue_last5"] = _stats([game for game in games if game["venue"] == "home"][:5])
    # 客队由调用方替换为 away_last5；先保留一个通用字段。
    features["away_last5"] = _stats([game for game in games if game["venue"] == "away"][:5])
    return features


def _candidate(record: dict) -> dict | None:
    model = record["blended"]
    market = record["market"]
    best = None
    for key in OUTCOMES:
        prob = float(model[key])
        market_prob = float(market[key])
        price = float(record["open_odds"][key])
        edge = prob - market_prob
        ev = prob * price - 1
        if prob < MIN_PROB or edge < MIN_EDGE:
            continue
        # 防异常：异常高 EV / 过度偏离市场 / 高赔率低概率。
        if ev > 0.30 or edge > 0.15 or (price > 5.0 and prob <= 0.30):
            continue
        candidate = {
            "key": key, "prob": prob, "market": market_prob,
            "edge": edge, "odds": price, "ev": ev,
        }
        if best is None or (candidate["edge"], candidate["prob"]) > (best["edge"], best["prob"]):
            best = candidate
    return best


def _ensure_history() -> int:
    if HISTORY.is_file():
        with HISTORY.open("r", encoding="utf-8-sig", newline="") as fh:
            count = sum(1 for _ in csv.DictReader(fh))
        if count >= 1000:
            return count
    print("历史数据不足 1000 场，尝试从 football-data.co.uk 下载 ...")
    try:
        from fetch_history_csv import FIELDS, fetch_csv
    except ModuleNotFoundError:
        from engine.fetch_history_csv import FIELDS, fetch_csv
    rows = []
    for season in ("2324", "2425"):
        for code in ("E0", "D1", "SP1", "I1", "F1"):
            try:
                rows.extend(fetch_csv(season, code))
            except Exception as exc:
                print(f"  {season}/{code} 失败：{exc}")
    HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(sorted(rows, key=lambda row: (row["date"], row["event_id"])))
    print(f"已下载 {len(rows)} 场 -> {HISTORY}")
    return len(rows)


def _ticket(label: str, legs: list[dict], stake: float) -> dict:
    odds = 1.0
    for leg in legs:
        odds *= leg["odds"]
    return {"label": label, "legs": legs, "odds": odds, "stake": stake}


def _settle(ticket: dict) -> float:
    return ticket["stake"] * (ticket["odds"] - 1) if all(
        leg["key"] == leg["actual"] for leg in ticket["legs"]
    ) else -ticket["stake"]


def main() -> int:
    total = _ensure_history()
    rows = read_rows()
    events = _load_events()
    history = []
    records = []
    for row in rows:
        home = _features(history, row["home"], row["date"], events)
        away = _features(history, row["away"], row["date"], events)
        if home and away:
            away["last5"] = away.get("away_last5")
            away["venue_last5"] = away.get("away_last5")
            prediction = predict_dixon_coles(home, away)
            model = prediction["probabilities"]
            blended = blend_probabilities(model, row["market"])
            actual = "home" if row["home_goals"] > row["away_goals"] else (
                "draw" if row["home_goals"] == row["away_goals"] else "away"
            )
            record = {
                "date": row["date"], "home": row["home"], "away": row["away"],
                "actual": actual, "model": model, "blended": blended,
                "market": row["market"], "open_odds": row["open_odds"],
            }
            candidate = _candidate(record)
            if candidate:
                candidate["actual"] = actual
                candidate["match"] = f"{row['home']} vs {row['away']}"
                record["candidate"] = candidate
                records.append(record)
        history.append(row)

    bankroll = INITIAL_BANKROLL
    peak = bankroll
    max_drawdown = 0.0
    curve = [{"date": "", "equity": bankroll}]
    tickets = []
    total_staked = 0.0
    total_pnl = 0.0
    wins = 0

    by_date: dict[str, list[dict]] = {}
    for record in records:
        by_date.setdefault(record["date"], []).append(record)

    for day in sorted(by_date):
        candidates = [
            record["candidate"] for record in by_date[day]
            if record.get("candidate")
        ]
        candidates.sort(key=lambda item: (item["edge"], item["prob"]), reverse=True)
        top = candidates[:3]
        if not top:
            continue
        if len(top) >= 3:
            legs = [(top[0], top[1]), (top[0], top[2]), (top[1], top[2])]
            day_tickets = [
                _ticket(f"{a['match']} + {b['match']}", [a, b],
                        min(bankroll * MAX_STAKE_PCT, bankroll / 3))
                for a, b in legs
            ]
        elif len(top) == 2:
            day_tickets = [
                _ticket(f"{top[0]['match']} + {top[1]['match']}", top,
                        min(bankroll * MAX_STAKE_PCT, bankroll))
            ]
        else:
            day_tickets = [
                _ticket(top[0]["match"], top, min(bankroll * MAX_STAKE_PCT, bankroll))
            ]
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
    xs = range(len(curve))
    ys = [point["equity"] for point in curve]
    ax.plot(xs, ys, color="#1f77b4", linewidth=1.8)
    ax.fill_between(xs, INITIAL_BANKROLL, ys, alpha=0.12, color="#1f77b4")
    ax.axhline(INITIAL_BANKROLL, color="#888888", linestyle="--", linewidth=1)
    ax.set_title("Dixon-Coles Backtest Equity Curve")
    ax.set_xlabel("Settled day")
    ax.set_ylabel("Bankroll (CNY)")
    ax.grid(alpha=0.25)
    if len(curve) > 1:
        step = max(1, len(curve) // 10)
        ax.set_xticks(list(xs)[::step])
        ax.set_xticklabels([curve[i]["date"] for i in range(0, len(curve), step)],
                           rotation=30, ha="right", fontsize=7)
    fig.tight_layout()
    fig.savefig(OUTPUT, dpi=140)
    plt.close(fig)

    bets = len(tickets)
    win_rate = wins / bets if bets else 0.0
    roi = total_pnl / total_staked if total_staked else 0.0
    final = bankroll
    print("=" * 64)
    print("历史回测报告（真实开盘赔率）")
    print("=" * 64)
    print(f"总场次        : {total} 场（历史文件）")
    print(f"可下注记录    : {len(records)} 场")
    print(f"下注张数      : {bets}")
    print(f"胜率          : {win_rate:.1%}（按票）")
    print(f"总投入        : {total_staked:.2f} 元")
    print(f"总盈亏        : {total_pnl:+.2f} 元")
    print(f"总 ROI        : {roi:+.2%}")
    print(f"最大回撤      : {max_drawdown:.2f} 元")
    print(f"最终本金      : {final:.2f} 元")
    print(f"资金曲线      : {OUTPUT}")
    if final < INITIAL_BANKROLL:
        print("警告：当前模型无法战胜抽水，严禁实盘。")
    else:
        print("提示：回测为正收益，但仍需按联赛/赛季分层复核。")
    return 0


def clv_backtest() -> int:
    """只买开盘到收盘跌幅 >=8% 的方向，按收盘价结算。"""
    rows = read_rows()
    bankroll = INITIAL_BANKROLL
    peak = bankroll
    max_drawdown = 0.0
    staked = 0.0
    pnl_total = 0.0
    wins = 0
    bets = 0
    for row in rows:
        open_odds = row.get("open_odds") or {}
        close_odds = row.get("close_odds") or {}
        if not all(key in open_odds and key in close_odds for key in ("home", "draw", "away")):
            continue
        best = None
        for key in ("home", "draw", "away"):
            if open_odds[key] <= 1 or close_odds[key] <= 1:
                continue
            change = close_odds[key] / open_odds[key] - 1
            if best is None or change < best[2]:
                best = (key, close_odds[key], change)
        if not best or best[2] > -0.08:
            continue
        key, price, change = best
        actual = row.get("actual") or (
            "home" if row["home_goals"] > row["away_goals"] else
            "draw" if row["home_goals"] == row["away_goals"] else "away"
        )
        stake = min(bankroll * MAX_STAKE_PCT, bankroll)
        if stake < 2:
            continue
        win = key == actual
        pnl = stake * (price - 1) if win else -stake
        bankroll += pnl
        staked += stake
        pnl_total += pnl
        wins += int(win)
        bets += 1
        peak = max(peak, bankroll)
        max_drawdown = max(max_drawdown, peak - bankroll)
    report = {
        "signals": bets,
        "wins": wins,
        "win_rate": round(wins / bets, 6) if bets else 0.0,
        "staked": round(staked, 2),
        "pnl": round(pnl_total, 2),
        "roi": round(pnl_total / staked, 6) if staked else 0.0,
        "max_drawdown": round(max_drawdown, 2),
        "initial": INITIAL_BANKROLL,
        "final": round(bankroll, 2),
    }
    out = ROOT / "output" / "backtest_clv.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("=" * 64)
    print("CLV 回测：只买开盘→收盘跌幅 >=8% 的方向")
    print("=" * 64)
    for label, value in (
        ("信号场次", report["signals"]), ("胜率", f"{report['win_rate']:.1%}"),
        ("总投入", f"{report['staked']:.2f}"), ("总盈亏", f"{report['pnl']:+.2f}"),
        ("总 ROI", f"{report['roi']:+.2%}"), ("最大回撤", f"{report['max_drawdown']:.2f}"),
        ("最终本金", f"{report['final']:.2f}"),
    ):
        print(f"{label:<10}: {value}")
    print(f"报告：{out}")
    if report["roi"] <= 0:
        print("警告：CLV 单买异动方向仍为负收益，严禁实盘。")
    else:
        print("提示：历史为正收益，仍需样本外复核。")
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--clv", action="store_true", help="运行 CLV 异动回测")
    args = parser.parse_args()
    raise SystemExit(clv_backtest() if args.clv else main())
