"""自动结算过滤器审计与账本。

流程：
    1. 读取 data/filter_audit.csv / data/ledger.csv 中待结算记录
    2. 按日期从 ESPN 拉赛果（results.py）
    3. 用队名/别名匹配，写入 actual_result / result / closing_odds / clv
    4. 重新生成 settlement 汇总

运行：
    python engine/settle_results.py
    python engine/settle_results.py --audit-only
"""

from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

try:
    from results import fetch_date, find_match, fetch_closing_odds
except ModuleNotFoundError:
    from engine.results import fetch_date, find_match, fetch_closing_odds

ROOT = Path(__file__).resolve().parent.parent
AUDIT_CSV = ROOT / "data" / "filter_audit.csv"
AUDIT_JSON = ROOT / "web" / "public" / "data" / "filter_audit.json"
LEDGER_CSV = ROOT / "data" / "ledger.csv"
ALIASES_JSON = ROOT / "data" / "team_aliases.json"
LEDGER_FIELDS = [
    "date", "match_id", "home_team", "away_team", "outcome",
    "odds", "stake", "result", "source", "mode", "note", "closing_odds",
]


def _read_csv(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _write_csv(path: Path, fields: list[str], rows: list[dict]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _clv(bet_odds: str, closing: str) -> str:
    try:
        bet = float(bet_odds)
        close = float(closing)
    except (TypeError, ValueError):
        return ""
    if bet <= 1 or close <= 1:
        return ""
    return f"{bet / close - 1:.6f}"


def settle_audit(aliases: dict, date_filter: str | None = None) -> int:
    rows = _read_csv(AUDIT_CSV)
    if not rows:
        return 0
    grouped = {}
    for row in rows:
        if row.get("actual_result") or not row.get("date"):
            continue
        if date_filter and row["date"] != date_filter:
            continue
        grouped.setdefault(row["date"], []).append(row)
    updated = 0
    for day, pending in grouped.items():
        try:
            results = fetch_date(day)
        except Exception as exc:
            print(f"  {day} 赛果失败：{exc}")
            continue
        for row in pending:
            event = find_match(results, row["home"], row["away"], aliases)
            if not event:
                continue
            row["actual_result"] = event["result"]
            closing = fetch_closing_odds(event) if not row.get("closing_odds") else None
            if closing and row.get("outcome") in closing:
                close = closing[row["outcome"]]
                row["closing_odds"] = f"{close:.4f}"
                row["clv"] = _clv(row.get("bet_odds") or row.get("odds"), row["closing_odds"])
            updated += 1
    if updated:
        _write_csv(AUDIT_CSV, list(rows[0].keys()), rows)
        AUDIT_JSON.parent.mkdir(parents=True, exist_ok=True)
        AUDIT_JSON.write_text(
            json.dumps({"source": str(AUDIT_CSV), "rows": rows}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    print(f"过滤器审计结算：{updated} 条")
    return updated


def settle_ledger(aliases: dict, date_filter: str | None = None) -> int:
    rows = _read_csv(LEDGER_CSV)
    if not rows:
        return 0
    pending = [
        row for row in rows
        if (row.get("result") or "pending") == "pending"
        and (not date_filter or row.get("date") == date_filter)
    ]
    updated = 0
    for row in pending:
        try:
            results = fetch_date(row["date"])
        except Exception as exc:
            print(f"  {row['date']} 赛果失败：{exc}")
            continue
        event = find_match(results, row.get("home_team", ""), row.get("away_team", ""), aliases)
        if not event:
            continue
        row["result"] = "win" if row.get("outcome") == event["result"] else "loss"
        closing = fetch_closing_odds(event) if not row.get("closing_odds") else None
        if closing and row.get("outcome") in closing:
            row["closing_odds"] = f"{closing[row['outcome']]:.4f}"
        updated += 1
    if updated:
        _write_csv(LEDGER_CSV, LEDGER_FIELDS, rows)
    print(f"账本自动结算：{updated} 条")
    return updated


def main() -> int:
    parser = argparse.ArgumentParser(description="自动赛果结算")
    parser.add_argument("--date", help="只结算某天 YYYY-MM-DD")
    parser.add_argument("--audit-only", action="store_true")
    args = parser.parse_args()
    aliases = json.loads(ALIASES_JSON.read_text(encoding="utf-8")) if ALIASES_JSON.is_file() else {}
    settle_audit(aliases, args.date)
    if not args.audit_only:
        settle_ledger(aliases, args.date)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
