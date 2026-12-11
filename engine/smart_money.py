"""聪明钱追踪：记录开盘/赛前 2 小时赔率变化，检测主胜暴跌并回测。"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ODDS_CSV = ROOT / "data" / "odds.csv"
SNAPSHOTS = ROOT / "data" / "smart_money_snapshots.csv"
HISTORY = ROOT / "data" / "history_matches.csv"
SIGNALS_JSON = ROOT / "web" / "public" / "data" / "smart_money.json"
BACKTEST_JSON = ROOT / "output" / "smart_money_backtest.json"
CN_TZ = timezone(timedelta(hours=8))
DROP_THRESHOLD = -0.10
FIELDS = [
    "captured_at", "date", "match_id", "home", "away", "kickoff",
    "home_win", "draw", "away_win", "source",
]


def _read(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _write(path: Path, rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def record_snapshot() -> int:
    """在 pipeline 之后运行：把当前 odds.csv 记录成一条快照。"""
    now = datetime.now(CN_TZ)
    rows = _read(ODDS_CSV)
    snapshots = []
    for row in rows:
        try:
            kickoff = datetime.fromisoformat(
                f"{row.get('match_date')}T{row.get('match_time')}+08:00"
            )
        except (TypeError, ValueError):
            kickoff = None
        snapshots.append({
            "captured_at": now.isoformat(timespec="seconds"),
            "date": row.get("match_date") or now.date().isoformat(),
            "match_id": row.get("match_id", ""),
            "home": row.get("home", ""),
            "away": row.get("away", ""),
            "kickoff": kickoff.isoformat(timespec="seconds") if kickoff else "",
            "home_win": row.get("home_win", ""),
            "draw": row.get("draw", ""),
            "away_win": row.get("away_win", ""),
            "source": row.get("source", "unknown"),
        })
    existing = _read(SNAPSHOTS)
    seen = {(row.get("captured_at"), row.get("match_id")) for row in existing}
    existing.extend(row for row in snapshots if (row["captured_at"], row["match_id"]) not in seen)
    _write(SNAPSHOTS, existing)
    print(f"smart money 快照：{len(snapshots)} 场 -> {SNAPSHOTS}")
    return 0


def build_signals() -> dict:
    rows = _read(SNAPSHOTS)
    groups: dict[str, list[dict]] = {}
    for row in rows:
        if row.get("match_id") and row.get("home_win"):
            groups.setdefault(str(row["match_id"]), []).append(row)
    signals = []
    for match_id, items in groups.items():
        items.sort(key=lambda row: row.get("captured_at") or "")
        try:
            kickoff = datetime.fromisoformat(items[-1].get("kickoff") or "")
        except ValueError:
            continue
        cutoff = kickoff - timedelta(hours=2)
        before = [
            row for row in items
            if datetime.fromisoformat(row["captured_at"]) <= cutoff
        ]
        if not before:
            continue
        opening = items[0]
        target = before[-1]
        try:
            open_home = float(opening["home_win"])
            current_home = float(target["home_win"])
        except (TypeError, ValueError):
            continue
        if open_home <= 1 or current_home <= 1:
            continue
        drop = current_home / open_home - 1
        if drop > DROP_THRESHOLD:
            continue
        signals.append({
            "match_id": match_id,
            "home": opening.get("home", ""),
            "away": opening.get("away", ""),
            "kickoff": kickoff.isoformat(timespec="seconds"),
            "opening_home": round(open_home, 3),
            "current_home": round(current_home, 3),
            "drop_pct": round(drop, 6),
            "follow": "主胜",
            "label": f"主胜资金异动 {drop * 100:.1f}%",
        })
    signals.sort(key=lambda item: item["drop_pct"])
    payload = {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "threshold": DROP_THRESHOLD,
        "signals": signals,
    }
    SIGNALS_JSON.parent.mkdir(parents=True, exist_ok=True)
    SIGNALS_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"资金异动信号：{len(signals)} 场 -> {SIGNALS_JSON}")
    return payload


def backtest() -> dict:
    """历史开盘->收盘主胜跌幅 >=10% 时，按收盘价单买主胜。"""
    rows = _read(HISTORY)
    bankroll = 10000.0
    initial = bankroll
    peak = bankroll
    max_drawdown = 0.0
    staked = 0.0
    pnl_total = 0.0
    wins = 0
    bets = []
    for row in rows:
        try:
            open_home = float(row["open_home"])
            close_home = float(row["close_home"])
            home_goals = int(row["home_goals"])
            away_goals = int(row["away_goals"])
        except (KeyError, TypeError, ValueError):
            continue
        if open_home <= 1 or close_home <= 1:
            continue
        drop = close_home / open_home - 1
        if drop > DROP_THRESHOLD:
            continue
        stake = min(bankroll * 0.04, bankroll)
        if stake < 2:
            continue
        win = home_goals > away_goals
        pnl = stake * (close_home - 1) if win else -stake
        bankroll += pnl
        staked += stake
        pnl_total += pnl
        if win:
            wins += 1
        peak = max(peak, bankroll)
        max_drawdown = max(max_drawdown, peak - bankroll)
        bets.append({
            "date": row["date"], "home": row["home"], "away": row["away"],
            "open_home": open_home, "close_home": close_home,
            "drop": round(drop, 4), "win": win, "pnl": round(pnl, 2),
        })
    report = {
        "signals": len(bets),
        "wins": wins,
        "win_rate": round(wins / len(bets), 6) if bets else 0.0,
        "staked": round(staked, 2),
        "pnl": round(pnl_total, 2),
        "roi": round(pnl_total / staked, 6) if staked else 0.0,
        "max_drawdown": round(max_drawdown, 2),
        "initial": initial,
        "final": round(bankroll, 2),
    }
    BACKTEST_JSON.parent.mkdir(parents=True, exist_ok=True)
    BACKTEST_JSON.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print("=" * 56)
    print("聪明钱历史回测：主胜赔率赛前跌幅 >= 10%")
    print("=" * 56)
    print(f"信号场次    : {report['signals']}")
    print(f"胜率        : {report['win_rate']:.1%}")
    print(f"总投入      : {report['staked']:.2f} 元")
    print(f"总盈亏      : {report['pnl']:+.2f} 元")
    print(f"总 ROI      : {report['roi']:+.2%}")
    print(f"最大回撤    : {report['max_drawdown']:.2f} 元")
    print(f"最终本金    : {report['final']:.2f} 元")
    if report["roi"] <= 0:
        print("警告：聪明钱单买主胜历史仍为负收益，严禁实盘。")
    else:
        print("提示：历史为正收益，仍需样本外和分联赛复核。")
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description="聪明钱 CLV")
    parser.add_argument("--snapshot", action="store_true", help="记录当前 odds.csv 快照")
    parser.add_argument("--signals", action="store_true", help="生成资金异动信号")
    parser.add_argument("--backtest", action="store_true", help="历史回测")
    args = parser.parse_args()
    if args.snapshot:
        record_snapshot()
    if args.signals or not (args.snapshot or args.backtest):
        build_signals()
    if args.backtest:
        backtest()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
