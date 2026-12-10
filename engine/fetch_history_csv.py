"""从 football-data.co.uk 抓五大联赛历史赛果与开盘/收盘赔率。

URL 示例：
    https://www.football-data.co.uk/mmz4281/2425/E0.csv

优点：
- 免费、无需 key
- 五大联赛、多赛季
- 同时有 B365/ Pinnacle 开盘与收盘 1X2 赔率
"""

from __future__ import annotations

import argparse
import csv
import io
import time
from datetime import datetime
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "data" / "history_matches.csv"
CACHE = ROOT / "data" / "cache" / "football-data"
FIELDS = [
    "date", "league", "event_id", "home", "away", "home_goals", "away_goals",
    "open_home", "open_draw", "open_away",
    "close_home", "close_draw", "close_away", "source",
]
CODES = {
    "E0": "eng.1", "D1": "ger.1", "SP1": "esp.1", "I1": "ita.1", "F1": "fra.1",
}


def _num(row: dict, keys: tuple[str, ...]) -> float | None:
    for key in keys:
        value = row.get(key)
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number > 1:
            return round(number, 4)
    return None


def _date(value: str) -> str:
    for fmt in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            return datetime.strptime(value.strip(), fmt).date().isoformat()
        except ValueError:
            continue
    return ""


def fetch_csv(season: str, code: str) -> list[dict]:
    url = f"https://www.football-data.co.uk/mmz4281/{season}/{code}.csv"
    cache = CACHE / f"{season}-{code}.csv"
    if cache.is_file():
        text = cache.read_text(encoding="utf-8-sig", errors="replace")
    else:
        response = httpx.get(url, timeout=40.0, follow_redirects=True, trust_env=False)
        response.raise_for_status()
        text = response.content.decode("utf-8-sig", errors="replace")
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(text, encoding="utf-8")
    rows = []
    for index, row in enumerate(csv.DictReader(io.StringIO(text))):
        day = _date(row.get("Date", ""))
        home = (row.get("HomeTeam") or "").strip()
        away = (row.get("AwayTeam") or "").strip()
        if not day or not home or not away:
            continue
        try:
            home_goals = int(float(row["FTHG"]))
            away_goals = int(float(row["FTAG"]))
        except (KeyError, TypeError, ValueError):
            continue
        open_home = _num(row, ("B365H", "PSH", "WHH", "AvgH"))
        open_draw = _num(row, ("B365D", "PSD", "WHD", "AvgD"))
        open_away = _num(row, ("B365A", "PSA", "WHA", "AvgA"))
        close_home = _num(row, ("B365CH", "PSCH", "WHCH", "AvgCH", "B365H"))
        close_draw = _num(row, ("B365CD", "PSCD", "WHCD", "AvgCD", "B365D"))
        close_away = _num(row, ("B365CA", "PSCA", "WHCA", "AvgCA", "B365A"))
        if not all((open_home, open_draw, open_away, close_home, close_draw, close_away)):
            continue
        rows.append({
            "date": day,
            "league": CODES.get(code, code.lower()),
            "event_id": f"{season}-{code}-{index}",
            "home": home,
            "away": away,
            "home_goals": home_goals,
            "away_goals": away_goals,
            "open_home": open_home,
            "open_draw": open_draw,
            "open_away": open_away,
            "close_home": close_home,
            "close_draw": close_draw,
            "close_away": close_away,
            "source": "football-data.co.uk",
        })
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="抓 football-data.co.uk 历史赔率")
    parser.add_argument("--seasons", default="2223,2324,2425")
    parser.add_argument("--leagues", default="E0,D1,SP1,I1,F1")
    parser.add_argument("--output", default=str(OUTPUT))
    args = parser.parse_args()
    rows = []
    for season in [item.strip() for item in args.seasons.split(",") if item.strip()]:
        for code in [item.strip() for item in args.leagues.split(",") if item.strip()]:
            print(f"[{season}/{code}]")
            try:
                rows.extend(fetch_csv(season, code))
            except Exception as exc:
                print(f"  失败：{exc}")
            time.sleep(0.2)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    existing = []
    if output.is_file():
        with output.open("r", encoding="utf-8-sig", newline="") as fh:
            existing = list(csv.DictReader(fh))
    merged = {row["event_id"]: row for row in existing if row.get("event_id")}
    for row in rows:
        merged[row["event_id"]] = row
    with output.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(sorted(merged.values(), key=lambda row: (row["date"], row["event_id"])))
    print(f"已写出 {output}：{len(merged)} 场（本次 {len(rows)} 场）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
