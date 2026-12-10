"""抓取真实历史赛果 + 开盘/收盘 1X2 赔率（ESPN 公开 API）。

用途：
    python engine/fetch_history.py --league eng.1 --from 2024-08-16 --to 2024-12-31

输出：
    data/history_matches.csv

字段：
    date,league,event_id,home,away,home_goals,away_goals,
    open_home,open_draw,open_away,close_home,close_draw,close_away

ESPN 的 site scoreboard 提供赛果，core odds 接口提供 Bet365/ESPN BET 的
开盘、收盘、当前 1X2 赔率。只保留三项齐全的场次。
"""

from __future__ import annotations

import argparse
import csv
import json
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
OUTPUT = ROOT / "data" / "history_matches.csv"
CACHE_DIR = ROOT / "data" / "cache" / "espn"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
FIELDS = [
    "date", "league", "event_id", "home", "away", "home_goals", "away_goals",
    "open_home", "open_draw", "open_away",
    "close_home", "close_draw", "close_away",
]


def _get(url: str, params: dict | None = None, cache: Path | None = None):
    if cache and cache.is_file():
        return json.loads(cache.read_text(encoding="utf-8"))
    response = httpx.get(
        url, params=params or {}, headers=HEADERS,
        timeout=30.0, follow_redirects=True, trust_env=False,
    )
    response.raise_for_status()
    payload = response.json()
    if cache:
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    return payload


def _decimal(value) -> float | None:
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 1:
        return None
    # ESPN odds values are decimal for moneyline in this endpoint.
    return round(number, 4)


def _draw_decimal(item: dict, book: str) -> float | None:
    node = item.get(book) or {}
    draw = node.get("draw") or {}
    value = _decimal(draw.get("value"))
    if value:
        return value
    raw = (item.get("drawOdds") or {}).get("moneyLine")
    try:
        number = float(raw)
    except (TypeError, ValueError):
        return None
    if number > 50:  # 美式赔率
        return round(1 + number / 100, 4)
    return _decimal(number)


def parse_odds(items: list[dict]) -> dict | None:
    """从 core odds items 中选一家三项齐全的 book。"""
    preferred = [item for item in items if str((item.get("provider") or {}).get("id")) == "58"]
    ordered = preferred + [item for item in items if item not in preferred]
    for item in ordered:
        home = ((item.get("homeTeamOdds") or {}).get("close") or {}).get("moneyLine") or {}
        away = ((item.get("awayTeamOdds") or {}).get("close") or {}).get("moneyLine") or {}
        close_home = _decimal(home.get("value"))
        close_away = _decimal(away.get("value"))
        close_draw = _draw_decimal(item, "close")
        open_home = _decimal((((item.get("homeTeamOdds") or {}).get("open") or {}).get("moneyLine") or {}).get("value"))
        open_away = _decimal((((item.get("awayTeamOdds") or {}).get("open") or {}).get("moneyLine") or {}).get("value"))
        open_draw = _draw_decimal(item, "open")
        if all((close_home, close_draw, close_away, open_home, open_draw, open_away)):
            return {
                "open_home": open_home, "open_draw": open_draw, "open_away": open_away,
                "close_home": close_home, "close_draw": close_draw, "close_away": close_away,
            }
    return None


def _score(competitor: dict) -> int | None:
    score = competitor.get("score") or {}
    value = score.get("value") if isinstance(score, dict) else score
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def _leagues(payload: dict) -> dict[str, str]:
    result = {}
    for league in payload.get("leagues") or []:
        identifier = str(league.get("id") or "")
        slug = league.get("slug") or league.get("abbreviation")
        if identifier and slug:
            result[identifier] = str(slug).lower()
    return result


def fetch_day(league: str, day: str) -> list[dict]:
    raw_date = day.replace("-", "")
    cache = CACHE_DIR / league / f"{raw_date}.json"
    payload = _get(
        f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/scoreboard",
        {"dates": raw_date}, cache,
    )
    leagues = _leagues(payload)
    rows = []
    for event in payload.get("events") or []:
        competition = (event.get("competitions") or [{}])[0]
        status = (competition.get("status") or {}).get("type") or {}
        if not status.get("completed"):
            continue
        home = away = None
        home_score = away_score = None
        for competitor in competition.get("competitors") or []:
            team = competitor.get("team") or {}
            if competitor.get("homeAway") == "home":
                home, home_score = team.get("displayName"), _score(competitor)
            elif competitor.get("homeAway") == "away":
                away, away_score = team.get("displayName"), _score(competitor)
        if not home or not away or home_score is None or away_score is None:
            continue
        event_id = str(event.get("id") or competition.get("id") or "")
        if not event_id:
            continue
        # event uid 里的 league id 可用于 core odds 的 slug 推断
        league_slug = league
        uid = str(event.get("uid") or "")
        if "~l:" in uid:
            league_id = uid.split("~l:")[-1].split("~")[0]
            league_slug = leagues.get(league_id, league)
        odds_cache = CACHE_DIR / league / f"{event_id}.json"
        try:
            odds = _get(
                f"https://sports.core.api.espn.com/v2/sports/soccer/leagues/{league_slug}"
                f"/events/{event_id}/competitions/{event_id}/odds",
                {"limit": 100}, odds_cache,
            )
            parsed = parse_odds(odds.get("items") or [])
        except Exception as exc:
            print(f"  赔率跳过 {event_id}: {exc}")
            parsed = None
        if not parsed:
            print(f"  跳过 {event_id} {home} vs {away}：三项赔率不完整")
            continue
        rows.append({
            "date": day, "league": league, "event_id": event_id,
            "home": home, "away": away,
            "home_goals": home_score, "away_goals": away_score,
            **parsed,
        })
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description="抓取真实历史赛果与开盘/收盘赔率")
    parser.add_argument("--league", default="eng.1")
    parser.add_argument("--from", dest="start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--to", dest="end", required=True, help="YYYY-MM-DD")
    parser.add_argument("--output", default=str(OUTPUT))
    parser.add_argument("--delay", type=float, default=0.25)
    args = parser.parse_args()
    start = date.fromisoformat(args.start)
    end = date.fromisoformat(args.end)
    rows = []
    current = start
    while current <= end:
        print(f"[{args.league}] {current.isoformat()}")
        try:
            rows.extend(fetch_day(args.league, current.isoformat()))
        except Exception as exc:
            print(f"  日期失败 {current}: {exc}")
        current += timedelta(days=1)
        time.sleep(args.delay)
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    existing = []
    if output.is_file():
        with output.open("r", encoding="utf-8-sig", newline="") as fh:
            existing = list(csv.DictReader(fh))
    merged = {row["event_id"]: row for row in existing}
    for row in rows:
        merged[row["event_id"]] = row
    with output.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(sorted(merged.values(), key=lambda row: (row["date"], row["event_id"])))
    print(f"已写出 {output}：{len(merged)} 场（本次 {len(rows)} 场）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
