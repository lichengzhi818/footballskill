"""用竞彩赔率快照回填收盘赔率与 CLV。

匹配规则：
- 同一 match_id
- 选择 kickoff 前、captured_at 最晚的一条快照
- 计算 CLV = bet_odds / closing_odds - 1
"""

from __future__ import annotations

import csv
import json
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AUDIT = ROOT / "data" / "filter_audit.csv"
AUDIT_JSON = ROOT / "web" / "public" / "data" / "filter_audit.json"
LEDGER = ROOT / "data" / "ledger.csv"
SNAPSHOTS = ROOT / "data" / "odds_snapshots.csv"


def _read(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def _write(path: Path, rows: list[dict]) -> None:
    if not rows:
        return
    with path.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=list(rows[0].keys()), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def load_closing() -> dict[tuple[str, str], dict]:
    latest = {}
    for row in _read(SNAPSHOTS):
        match_id = row.get("match_id")
        captured = row.get("captured_at")
        kickoff = row.get("kickoff")
        if not match_id or not captured or not kickoff:
            continue
        if str(row.get("is_closing") or "") != "1":
            continue
        try:
            captured_at = datetime.fromisoformat(captured)
            kickoff_at = datetime.fromisoformat(kickoff)
        except ValueError:
            continue
        if captured_at > kickoff_at:
            continue
        key = match_id
        old = latest.get(key)
        if old is None or captured_at > old["captured_at"]:
            latest[key] = {
                "captured_at": captured_at,
                "home": row.get("home_win"),
                "draw": row.get("draw"),
                "away": row.get("away_win"),
            }
    return latest


def update_rows(rows: list[dict], closing: dict, bet_field: str, output: Path) -> int:
    updated = 0
    for row in rows:
        match_id = row.get("match_id") or ""
        snap = closing.get(match_id)
        if not snap:
            continue
        outcome = row.get("outcome") or ""
        close = snap.get(outcome)
        if not close:
            continue
        try:
            close_value = float(close)
            bet = float(row.get(bet_field) or row.get("odds") or 0)
        except (TypeError, ValueError):
            continue
        if close_value <= 1 or bet <= 1:
            continue
        row["closing_odds"] = f"{close_value:.4f}"
        row["clv"] = f"{bet / close_value - 1:.6f}"
        updated += 1
    if updated:
        _write(output, rows)
    return updated


def main() -> int:
    closing = load_closing()
    audit = _read(AUDIT)
    updated = update_rows(audit, closing, "bet_odds", AUDIT)
    if updated:
        AUDIT_JSON.parent.mkdir(parents=True, exist_ok=True)
        AUDIT_JSON.write_text(
            json.dumps({"source": str(AUDIT), "rows": audit}, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    ledger = _read(LEDGER)
    ledger_updated = update_rows(ledger, closing, "odds", LEDGER)
    print(f"收盘线回填：审计 {updated} 条，账本 {ledger_updated} 条")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
