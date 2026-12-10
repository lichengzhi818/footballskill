"""把当天的模型推荐写入本地账本，供次日自动结算。"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

try:
    from optimizer import generate_portfolios
    from settlement import FIELDS, read_rows, write_rows
except ModuleNotFoundError:
    from engine.optimizer import generate_portfolios
    from engine.settlement import FIELDS, read_rows, write_rows

ROOT = Path(__file__).resolve().parent.parent
TODAY_JSON = ROOT / "web" / "public" / "data" / "today.json"


def _record_key(row: dict) -> tuple:
    return (
        row.get("date"), row.get("match_id"), row.get("outcome"),
        row.get("mode"), row.get("note"),
    )


def main() -> int:
    parser = argparse.ArgumentParser(description="记录模型推荐到 ledger.csv")
    parser.add_argument("--budget", type=float, default=float(os.environ.get("PLAN_BUDGET", "10")))
    parser.add_argument("--scheme", default="balanced", choices=["conservative", "balanced", "aggressive"])
    args = parser.parse_args()
    if not TODAY_JSON.is_file():
        print("today.json 不存在，跳过记录")
        return 0
    matches = json.loads(TODAY_JSON.read_text(encoding="utf-8"))
    result = generate_portfolios(matches, args.budget, risk="balanced")
    if not result.get("ok"):
        print("组合生成失败：", result.get("error"))
        return 0
    portfolio = next(
        (item for item in result["portfolios"] if item["key"] == args.scheme),
        result["portfolios"][0],
    )
    existing = read_rows()
    seen = {_record_key(row) for row in existing}
    added = 0
    for bet in portfolio.get("bets", []):
        legs = bet.get("legs") or [bet]
        date = next(
            (match.get("match_date") for match in matches
             if str(match.get("match_id")) == str(legs[0].get("match_id"))),
            "",
        )
        row = {
            "date": date,
            "match_id": "|".join(str(leg.get("match_id", "")) for leg in legs),
            "home_team": " + ".join(str(leg.get("home_team", "")) for leg in legs),
            "away_team": " + ".join(str(leg.get("away_team", "")) for leg in legs),
            "outcome": "|".join(str(leg.get("outcome", "")) for leg in legs),
            "odds": f"{float(bet.get('odds') or 0):.4f}",
            "stake": f"{float(bet.get('stake') or 0):.2f}",
            "result": "pending",
            "source": "model",
            "mode": str(bet.get("type") or "2串1"),
            "note": args.scheme,
            "closing_odds": "",
        }
        key = _record_key(row)
        if key in seen:
            continue
        seen.add(key)
        existing.append(row)
        added += 1
    if added:
        write_rows(existing)
        print(f"已写入推荐 {added} 笔 -> {ROOT / 'data' / 'ledger.csv'}")
    else:
        print("今日推荐已存在，无重复写入")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
