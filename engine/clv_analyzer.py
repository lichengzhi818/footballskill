"""CLV 收盘线价值分析：读取 odds_history.csv，比较同场最早/最新赔率。"""

from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HISTORY = ROOT / "data" / "odds_history.csv"
SIGNALS_CSV = ROOT / "data" / "clv_signals.csv"
SIGNALS_JSON = ROOT / "web" / "public" / "data" / "clv_signals.json"
CN_TZ = timezone(timedelta(hours=8))
THRESHOLD = -0.08
OUTCOME_LABELS = {"home": "主胜", "draw": "平局", "away": "客胜"}


def _read(path: Path) -> list[dict]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def analyze() -> dict:
    groups: dict[tuple[str, str], list[dict]] = {}
    for row in _read(HISTORY):
        if not row.get("match_id") or not row.get("date"):
            continue
        groups.setdefault((row["date"], row["match_id"]), []).append(row)

    signals = []
    outflows = []
    movements = []
    for (day, match_id), items in groups.items():
        items.sort(key=lambda row: row.get("captured_at") or "")
        if len(items) < 2:
            continue
        opening, latest = items[0], items[-1]
        if opening.get("captured_at") == latest.get("captured_at"):
            continue
        best = None
        for key in ("home", "draw", "away"):
            try:
                first = float(opening[key])
                last = float(latest[key])
            except (KeyError, TypeError, ValueError):
                continue
            if first <= 1 or last <= 1:
                continue
            change = last / first - 1
            movement = {
                "date": day, "match_id": match_id,
                "home": opening.get("home", ""), "away": opening.get("away", ""),
                "kickoff": opening.get("kickoff", ""),
                "outcome": key, "outcome_label": OUTCOME_LABELS[key],
                "opening": round(first, 3), "current": round(last, 3),
                "change_pct": round(change, 6),
                "type": "inflow" if change <= THRESHOLD else "outflow" if change >= 0.08 else "stable",
            }
            movements.append(movement)
            if best is None or change < best["change_pct"]:
                best = movement
        if not best:
            continue
        if best["change_pct"] <= THRESHOLD:
            signal = dict(best)
            signal["label"] = (
                f"{best['outcome_label']}赔率下降 {abs(best['change_pct']) * 100:.0f}%，聪明钱涌入"
            )
            signals.append(signal)
        elif best["change_pct"] >= 0.08:
            outflow = dict(best)
            outflow["label"] = (
                f"{best['outcome_label']}赔率上升 {best['change_pct'] * 100:.0f}%，资金流出"
            )
            outflows.append(outflow)

    signals.sort(key=lambda item: item["change_pct"])
    outflows.sort(key=lambda item: item["change_pct"], reverse=True)
    payload = {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "threshold": THRESHOLD,
        "signals": signals,
        "outflows": outflows,
        "movements": movements,
    }
    SIGNALS_JSON.parent.mkdir(parents=True, exist_ok=True)
    SIGNALS_JSON.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    if movements:
        SIGNALS_CSV.parent.mkdir(parents=True, exist_ok=True)
        with SIGNALS_CSV.open("w", encoding="utf-8", newline="") as fh:
            writer = csv.DictWriter(fh, fieldnames=list(movements[0].keys()), extrasaction="ignore")
            writer.writeheader()
            writer.writerows(movements)
    print(f"CLV：{len(signals)} 个聪明钱信号，{len(outflows)} 个资金流出")
    print(f"已写出：{SIGNALS_JSON}")
    return payload


def main() -> int:
    parser = argparse.ArgumentParser(description="CLV 赔率异动分析")
    parser.add_argument("--threshold", type=float, default=0.08)
    args = parser.parse_args()
    global THRESHOLD
    THRESHOLD = -abs(args.threshold)
    analyze()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
