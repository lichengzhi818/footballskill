"""保存竞彩赔率快照，供 CLV 使用。

建议本地每天多跑几次（T-24h / T-6h / T-1h / T-10min）。
收盘快照会标记 is_closing=1，update_closing.py 用它计算 CLV。
"""

from __future__ import annotations

import csv
from datetime import datetime, timedelta, timezone
from pathlib import Path

try:
    from pipeline import fetch_sporttery_odds
except ModuleNotFoundError:
    from engine.pipeline import fetch_sporttery_odds

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "data" / "odds_snapshots.csv"
CN_TZ = timezone(timedelta(hours=8))
FIELDS = [
    "captured_at", "date", "match_id", "home", "away", "kickoff",
    "home_win", "draw", "away_win", "source", "is_closing",
]


def _kickoff(row: dict) -> datetime | None:
    day = str(row.get("match_date") or "")
    clock = str(row.get("match_time") or "")
    if not day or not clock:
        return None
    try:
        return datetime.fromisoformat(f"{day}T{clock}+08:00")
    except ValueError:
        return None


def main() -> int:
    rows = fetch_sporttery_odds("today")
    now = datetime.now(CN_TZ)
    snapshots = []
    for row in rows:
        kickoff = _kickoff(row)
        minutes = (kickoff - now).total_seconds() / 60 if kickoff else None
        is_closing = 1 if minutes is not None and 0 <= minutes <= 30 else 0
        snapshots.append({
            "captured_at": now.isoformat(timespec="seconds"),
            "date": str(row.get("match_date") or now.date().isoformat()),
            "match_id": row.get("match_id", ""),
            "home": row.get("home", ""),
            "away": row.get("away", ""),
            "kickoff": kickoff.isoformat(timespec="seconds") if kickoff else "",
            "home_win": row.get("home_win", ""),
            "draw": row.get("draw", ""),
            "away_win": row.get("away_win", ""),
            "source": "sporttery",
            "is_closing": is_closing,
        })
    OUT.parent.mkdir(parents=True, exist_ok=True)
    existing = []
    if OUT.is_file():
        with OUT.open("r", encoding="utf-8-sig", newline="") as fh:
            existing = list(csv.DictReader(fh))
    key = {(row.get("captured_at"), row.get("match_id")) for row in existing}
    existing.extend(row for row in snapshots if (row["captured_at"], row["match_id"]) not in key)
    with OUT.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(existing)
    print(f"赔率快照：{len(snapshots)} 场；收盘快照 {sum(int(r['is_closing']) for r in snapshots)} 场")
    print(f"已写出：{OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
