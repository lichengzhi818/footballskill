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

ROOT = Path(__file__).resolve().parent.parent
LEDGER_CSV = ROOT / "data" / "ledger.csv"
OUTPUT_JSON = ROOT / "web" / "public" / "data" / "ledger.json"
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
    args = parser.parse_args()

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
