"""已结算投注账本：计算真实 ROI、回撤、连败，并输出前端可读的 ledger.json。

数据源为 data/ledger.csv，列：
    date,match_id,home_team,away_team,outcome,odds,stake,result,source,mode,note

result 只接受：
    win / loss / void / pending

示例：
    python engine/settlement.py
    python engine/settlement.py --add 2026-12-09 2043342 home 2.40 20 win

手动把实际下注追加到 CSV 后运行，页面和风险熔断会读取汇总结果。
"""

from __future__ import annotations

import argparse
import csv
import json
import math
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

try:
    from results import fetch_date, find_match, fetch_closing_odds
except ModuleNotFoundError:
    from engine.results import fetch_date, find_match, fetch_closing_odds

ROOT = Path(__file__).resolve().parent.parent
LEDGER_CSV = ROOT / "data" / "ledger.csv"
OUTPUT_JSON = ROOT / "web" / "public" / "data" / "ledger.json"
ALIASES_JSON = ROOT / "data" / "team_aliases.json"
CN_TZ = timezone(timedelta(hours=8))
FIELDS = [
    "date", "match_id", "home_team", "away_team", "outcome",
    "odds", "stake", "result", "source", "mode", "note", "closing_odds",
]
OUTCOMES = {"home", "draw", "away"}
RESULTS = {"win", "loss", "void", "pending"}


def _number(value: Any) -> float | None:
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def read_rows(path: Path = LEDGER_CSV) -> list[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [row for row in csv.DictReader(fh) if row.get("date")]


def write_rows(rows: list[dict], path: Path = LEDGER_CSV) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(rows)


def append_bet(
    date: str,
    match_id: str,
    outcome: str,
    odds: float,
    stake: float,
    result: str,
    home_team: str = "",
    away_team: str = "",
    source: str = "manual",
    mode: str = "单关",
    note: str = "",
) -> dict:
    outcome = outcome.lower().strip()
    result = result.lower().strip()
    if outcome not in OUTCOMES:
        raise ValueError(f"outcome 只能是 {sorted(OUTCOMES)}")
    if result not in RESULTS:
        raise ValueError(f"result 只能是 {sorted(RESULTS)}")
    if not math.isfinite(odds) or odds <= 1:
        raise ValueError("odds 必须大于 1")
    if not math.isfinite(stake) or stake < 2:
        raise ValueError("stake 至少 2 元")
    row = {
        "date": date,
        "match_id": str(match_id),
        "home_team": home_team,
        "away_team": away_team,
        "outcome": outcome,
        "odds": f"{odds:.4f}",
        "stake": f"{stake:.2f}",
        "result": result,
        "source": source,
        "mode": mode,
        "note": note,
        "closing_odds": "",
    }
    rows = read_rows()
    rows.append(row)
    write_rows(rows)
    return row


def auto_settle_pending() -> int:
    """在抓今日比赛前，自动结算所有早于今天的 pending 推单。"""
    rows = read_rows()
    if not rows:
        return 0
    today = datetime.now(CN_TZ).date().isoformat()
    aliases = json.loads(ALIASES_JSON.read_text(encoding="utf-8")) if ALIASES_JSON.is_file() else {}
    cache: dict[str, list] = {}
    updated = 0
    for row in rows:
        if str(row.get("result") or "pending").lower() != "pending":
            continue
        date = str(row.get("date") or "")
        if not date or date >= today:
            continue
        if date not in cache:
            try:
                cache[date] = fetch_date(date)
            except Exception as exc:
                print(f"  {date} 赛果失败：{exc}")
                cache[date] = []
        events = cache[date]
        match_ids = str(row.get("match_id") or "").split("|")
        outcomes = str(row.get("outcome") or "").split("|")
        homes = str(row.get("home_team") or "").split(" + ")
        aways = str(row.get("away_team") or "").split(" + ")
        if len(match_ids) == 1:
            event = find_match(events, row.get("home_team", ""), row.get("away_team", ""), aliases)
            if not event:
                continue
            row["result"] = "win" if str(row.get("outcome")) == event["result"] else "loss"
        else:
            won = True
            found = True
            for index, _ in enumerate(match_ids):
                if index >= len(outcomes) or index >= len(homes) or index >= len(aways):
                    found = False
                    break
                event = find_match(events, homes[index].strip(), aways[index].strip(), aliases)
                if not event:
                    found = False
                    break
                if outcomes[index].strip() != event["result"]:
                    won = False
            if not found:
                continue
            row["result"] = "win" if won else "loss"
        updated += 1
    if updated:
        write_rows(rows)
        print(f"昨日推单自动结算：{updated} 笔")
    return updated


def build_ledger(rows: list[dict] | None = None) -> dict:
    rows = read_rows() if rows is None else rows
    bets: list[dict] = []
    equity = 0.0
    peak = 0.0
    max_drawdown = 0.0
    wins = losses = voids = pending = 0
    total_stake = 0.0
    total_pnl = 0.0
    settled_results: list[str] = []
    by_date: dict[str, dict] = {}

    ordered = sorted(
        rows,
        key=lambda row: (str(row.get("date") or ""), str(row.get("match_id") or "")),
    )
    for row in ordered:
        odds = _number(row.get("odds"))
        stake = _number(row.get("stake"))
        if odds is None or stake is None or odds <= 1 or stake < 0:
            continue
        result = str(row.get("result") or "pending").lower().strip()
        if result not in RESULTS:
            continue

        pnl = 0.0
        clv = None
        try:
            closing = float(row.get("closing_odds") or 0)
            if closing > 1 and odds > 1:
                clv = odds / closing - 1
        except (TypeError, ValueError):
            clv = None
        if result == "win":
            pnl = stake * (odds - 1.0)
            wins += 1
            settled_results.append("win")
        elif result == "loss":
            pnl = -stake
            losses += 1
            settled_results.append("loss")
        elif result == "void":
            voids += 1
        else:
            pending += 1

        if result in {"win", "loss"}:
            total_stake += stake
            total_pnl += pnl
            equity += pnl
            peak = max(peak, equity)
            max_drawdown = max(max_drawdown, peak - equity)

        date_key = str(row.get("date") or "")
        bucket = by_date.setdefault(date_key, {"stake": 0.0, "pnl": 0.0, "bets": 0})
        if result in {"win", "loss"}:
            bucket["stake"] += stake
            bucket["pnl"] += pnl
            bucket["bets"] += 1

        bets.append({
            "date": date_key,
            "match_id": str(row.get("match_id") or ""),
            "home_team": row.get("home_team") or "",
            "away_team": row.get("away_team") or "",
            "outcome": row.get("outcome") or "",
            "odds": round(odds, 4),
            "stake": round(stake, 2),
            "result": result,
            "pnl": round(pnl, 2),
            "closing_odds": round(float(row["closing_odds"]), 4) if row.get("closing_odds") else None,
            "clv": round(clv, 6) if clv is not None else None,
            "source": row.get("source") or "",
            "mode": row.get("mode") or "",
            "note": row.get("note") or "",
        })

    today = datetime.now(CN_TZ).date().isoformat()
    today_pnl = sum(
        float(item["pnl"]) for item in bets
        if item["date"] == today and item["result"] in {"win", "loss"}
    )
    streak = 0
    for result in reversed(settled_results):
        if result == "loss":
            streak += 1
        else:
            break

    settled = wins + losses
    clvs = [bet["clv"] for bet in bets if bet.get("clv") is not None]

    cutoff = (datetime.now(CN_TZ).date() - timedelta(days=29)).isoformat()
    recent_bets = [
        bet for bet in bets
        if bet["date"] >= cutoff and bet["result"] in {"win", "loss"}
    ]
    recent_stake = sum(bet["stake"] for bet in recent_bets)
    recent_pnl = sum(bet["pnl"] for bet in recent_bets)
    recent_wins = sum(1 for bet in recent_bets if bet["result"] == "win")
    curve = []
    running = 0.0
    for item in sorted(
        {bet["date"]: 0 for bet in recent_bets}.items()
    ):
        day = item[0]
        day_pnl = sum(bet["pnl"] for bet in recent_bets if bet["date"] == day)
        running += day_pnl
        curve.append({"date": day, "equity": round(running, 2)})
    settled_dates = sorted({
        bet["date"] for bet in bets if bet["result"] in {"win", "loss"}
    })
    last5_dates = settled_dates[-5:]
    last5_bets = [bet for bet in bets if bet["date"] in last5_dates and bet["result"] in {"win", "loss"}]
    last5_wins = sum(1 for bet in last5_bets if bet["result"] == "win")
    last5_rate = last5_wins / len(last5_bets) if last5_bets else None
    pause_alert = bool(last5_bets and last5_rate is not None and last5_rate < 0.40)
    max_losing_streak = 0
    current = 0
    for result in settled_results:
        if result == "loss":
            current += 1
            max_losing_streak = max(max_losing_streak, current)
        else:
            current = 0
    recent_30 = {
        "days": len({bet["date"] for bet in recent_bets}),
        "bets": len(recent_bets),
        "wins": recent_wins,
        "stake": round(recent_stake, 2),
        "pnl": round(recent_pnl, 2),
        "roi": round(recent_pnl / recent_stake, 6) if recent_stake else 0.0,
        "win_rate": round(recent_wins / len(recent_bets), 6) if recent_bets else 0.0,
    }
    return {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "source": "data/ledger.csv",
        "summary": {
            "total_bets": len(bets),
            "settled": settled,
            "wins": wins,
            "losses": losses,
            "voids": voids,
            "pending": pending,
            "total_stake": round(total_stake, 2),
            "total_pnl": round(total_pnl, 2),
            "roi": round(total_pnl / total_stake, 6) if total_stake else 0.0,
            "win_rate": round(wins / settled, 6) if settled else 0.0,
            "today_pnl": round(today_pnl, 2),
            "today": today,
            "consecutive_losses": streak,
            "current_drawdown": round(peak - equity, 2),
            "max_drawdown": round(max_drawdown, 2),
            "equity": round(equity, 2),
            "avg_clv": round(sum(clvs) / len(clvs), 6) if clvs else None,
            "positive_clv_rate": round(
                sum(1 for value in clvs if value > 0) / len(clvs), 6
            ) if clvs else None,
            "last_5_win_rate": round(last5_rate, 6) if last5_rate is not None else None,
            "last_5_bets": len(last5_bets),
            "pause_alert": pause_alert,
            "recent_30_roi": recent_30["roi"],
            "recent_30_win_rate": recent_30["win_rate"],
            "max_losing_streak": max_losing_streak,
        },
        "recent_30": recent_30,
        "equity_curve": curve,
        "last_5": {
            "dates": last5_dates,
            "bets": len(last5_bets),
            "win_rate": round(last5_rate, 6) if last5_rate is not None else None,
        },
        "by_date": [
            {
                "date": key,
                "stake": round(value["stake"], 2),
                "pnl": round(value["pnl"], 2),
                "bets": value["bets"],
                "roi": round(value["pnl"] / value["stake"], 6) if value["stake"] else 0.0,
            }
            for key, value in sorted(by_date.items())
        ],
        "bets": bets,
    }


def write_ledger(payload: dict, path: Path = OUTPUT_JSON) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description="结算账本 ROI")
    parser.add_argument("--add", nargs=6, metavar=(
        "DATE", "MATCH_ID", "OUTCOME", "ODDS", "STAKE", "RESULT"
    ))
    parser.add_argument("--home", default="")
    parser.add_argument("--away", default="")
    parser.add_argument("--source", default="manual")
    parser.add_argument("--mode", default="单关")
    parser.add_argument("--note", default="")
    parser.add_argument("--no-settle", action="store_true", help="只重建看板，不自动拉昨日赛果")
    args = parser.parse_args()

    if not args.no_settle:
        auto_settle_pending()

    if args.add:
        date, match_id, outcome, odds, stake, result = args.add
        append_bet(
            date, match_id, outcome, float(odds), float(stake), result,
            home_team=args.home, away_team=args.away,
            source=args.source, mode=args.mode, note=args.note,
        )
        print("已追加到", LEDGER_CSV)

    payload = build_ledger()
    write_ledger(payload)
    summary = payload["summary"]
    print(
        f"结算 {summary['settled']} 笔 / 待结算 {summary['pending']} 笔；"
        f"投入 {summary['total_stake']:.2f}，盈亏 {summary['total_pnl']:+.2f}，"
        f"ROI {summary['roi'] * 100:+.2f}%"
    )
    print("已写出：", OUTPUT_JSON)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
