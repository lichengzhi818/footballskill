"""抓取球队基本面特征：近 5 场、主客场进球/失球、H2H。

免费公开源使用 ESPN scoreboard/team schedule（无需 key），避免 football-data.org
需要 token 的问题；如果以后配置 FOOTBALL_DATA_TOKEN，可在此文件替换 provider。
输出 web/public/data/fundamentals.json。
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

try:
    from predictor import (
        DEFAULT_HALF_LIFE_DAYS,
        latest_team_reset,
        weighted_stats,
    )
except ModuleNotFoundError:  # 从项目根导入时
    from engine.predictor import (
        DEFAULT_HALF_LIFE_DAYS,
        latest_team_reset,
        weighted_stats,
    )

ROOT = Path(__file__).resolve().parent.parent
ALIASES_JSON = ROOT / "data" / "team_aliases.json"
TEAM_EVENTS_CSV = ROOT / "data" / "team_events.csv"
OUTPUT_JSON = ROOT / "web" / "public" / "data" / "fundamentals.json"
CN_TZ = timezone(timedelta(hours=8))
SEASON = int(os.environ.get("FUNDAMENTALS_SEASON", datetime.now(CN_TZ).year))
HALF_LIFE_DAYS = float(os.environ.get("FUNDAMENTALS_HALF_LIFE", DEFAULT_HALF_LIFE_DAYS))
LIMIT = 30
H2H_LIMIT = 5


def _load(path: Path, default):
    if not path.is_file():
        return default
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _load_events(path: Path = TEAM_EVENTS_CSV) -> list[dict]:
    if not path.is_file():
        return []
    import csv

    events = []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        for row in csv.DictReader(fh):
            if not row.get("date") or str(row["date"]).startswith("#"):
                continue
            events.append({
                "date": row["date"].strip(),
                "team": (row.get("team") or "").strip(),
                "event_type": (row.get("event_type") or "").strip().lower(),
                "detail": (row.get("detail") or "").strip(),
            })
    return events


def _aliases(name: str, aliases: dict) -> list[str]:
    value = aliases.get(name)
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value:
        return [str(item) for item in value]
    return [name]


def _search_team(name: str) -> dict | None:
    try:
        response = httpx.get(
            "https://site.web.api.espn.com/apis/search/v2",
            params={"query": name, "limit": 10},
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            timeout=20.0,
            follow_redirects=True,
            trust_env=False,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception:
        return None
    for group in payload.get("results") or []:
        if group.get("type") != "team":
            continue
        for item in group.get("contents") or []:
            league = item.get("defaultLeagueSlug")
            uid = str(item.get("uid") or "")
            if league and "~t:" in uid:
                return {
                    "name": item.get("displayName") or name,
                    "league": league,
                    "team_id": uid.split("~t:")[-1],
                }
    return None


def _team_info(name: str, aliases: dict) -> dict | None:
    for alias in _aliases(name, aliases):
        found = _search_team(alias)
        if found:
            return found
    return None


def _schedule(team: dict, cache: dict) -> list[dict]:
    key = f"{team['league']}:{team['team_id']}:{SEASON}"
    if key in cache:
        return cache[key]
    try:
        response = httpx.get(
            f"https://site.api.espn.com/apis/site/v2/sports/soccer/{team['league']}"
            f"/teams/{team['team_id']}/schedule",
            params={"season": SEASON},
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            timeout=25.0,
            follow_redirects=True,
            trust_env=False,
        )
        response.raise_for_status()
        events = response.json().get("events") or []
    except Exception:
        events = []
    cache[key] = events
    return events


def _games(events: list[dict], team_id: str) -> list[dict]:
    games = []
    for event in events:
        competitions = event.get("competitions") or []
        if not competitions:
            continue
        competition = competitions[0]
        status = (competition.get("status") or {}).get("type") or {}
        if not status.get("completed"):
            continue
        own_score = opponent_score = None
        opponent = None
        venue = ""
        for competitor in competition.get("competitors") or []:
            score = competitor.get("score") or {}
            value = score.get("value") if isinstance(score, dict) else score
            if value is None:
                continue
            if str((competitor.get("team") or {}).get("id")) == str(team_id):
                own_score = float(value)
                venue = competitor.get("homeAway") or ""
            else:
                opponent_score = float(value)
                opponent = competitor.get("team") or {}
        if own_score is None or opponent_score is None:
            continue
        games.append({
            "date": event.get("date", ""),
            "opponent": opponent or {},
            "venue": venue,
            "gf": own_score,
            "ga": opponent_score,
        })
    games.sort(key=lambda item: item["date"], reverse=True)
    return games


def _stats(games: list[dict], venue: str | None = None, limit: int = LIMIT) -> dict | None:
    selected = [game for game in games if venue is None or game["venue"] == venue][:limit]
    if not selected:
        return None
    wins = draws = losses = 0
    goals_for = goals_against = 0.0
    for game in selected:
        goals_for += game["gf"]
        goals_against += game["ga"]
        if game["gf"] > game["ga"]:
            wins += 1
        elif game["gf"] == game["ga"]:
            draws += 1
        else:
            losses += 1
    count = len(selected)
    return {
        "matches": count,
        "w": wins,
        "d": draws,
        "l": losses,
        "gf": round(goals_for, 2),
        "ga": round(goals_against, 2),
        "gf_pg": round(goals_for / count, 4),
        "ga_pg": round(goals_against / count, 4),
    }


def _h2h(home_games: list[dict], away_team: dict, away_name: str) -> dict | None:
    selected = []
    for game in home_games:
        opponent = game.get("opponent") or {}
        same_id = str(opponent.get("id") or "") == str(away_team.get("team_id") or "")
        same_name = str(opponent.get("displayName") or "").lower() == str(away_name).lower()
        if same_id or same_name:
            selected.append(game)
    selected = selected[:H2H_LIMIT]
    if not selected:
        return None
    home_wins = draws = away_wins = 0
    total_goals = 0.0
    for game in selected:
        total_goals += game["gf"] + game["ga"]
        if game["gf"] > game["ga"]:
            home_wins += 1
        elif game["gf"] == game["ga"]:
            draws += 1
        else:
            away_wins += 1
    return {
        "matches": len(selected),
        "home_wins": home_wins,
        "draws": draws,
        "away_wins": away_wins,
        "avg_total": round(total_goals / len(selected), 3),
    }


def build_fundamentals(rows: list[dict], output: Path = OUTPUT_JSON) -> dict:
    aliases = _load(ALIASES_JSON, {})
    events = _load_events()
    as_of = datetime.now(CN_TZ).date()
    cache: dict = {}
    result: dict[str, Any] = {}
    for row in rows:
        match_id = str(row.get("match_id") or "")
        home_name = str(row.get("home") or "")
        away_name = str(row.get("away") or "")
        home_team = _team_info(home_name, aliases)
        away_team = _team_info(away_name, aliases)
        if not home_team or not away_team:
            print(f"  基本面跳过 {match_id} {home_name} vs {away_name}：未找到球队")
            continue
        home_games = _games(_schedule(home_team, cache), home_team["team_id"])
        away_games = _games(_schedule(away_team, cache), away_team["team_id"])
        home_reset = (
            latest_team_reset(events, home_name)
            or latest_team_reset(events, home_team["name"])
        )
        away_reset = (
            latest_team_reset(events, away_name)
            or latest_team_reset(events, away_team["name"])
        )
        home_all = weighted_stats(
            home_games, as_of, half_life_days=HALF_LIFE_DAYS, reset=home_reset
        )
        away_all = weighted_stats(
            away_games, as_of, half_life_days=HALF_LIFE_DAYS, reset=away_reset
        )
        home_split = weighted_stats(
            home_games, as_of, "home", half_life_days=HALF_LIFE_DAYS, reset=home_reset
        )
        away_split = weighted_stats(
            away_games, as_of, "away", half_life_days=HALF_LIFE_DAYS, reset=away_reset
        )
        if not home_all or not away_all:
            print(f"  基本面跳过 {match_id} {home_name} vs {away_name}：比赛样本不足")
            continue
        home = dict(home_all)
        away = dict(away_all)
        for side, games in (("home", home_games), ("away", away_games)):
            target = home if side == "home" else away
            if games:
                try:
                    last = datetime.fromisoformat(games[0]["date"].replace("Z", "+00:00")).date()
                    target["rest_days"] = max(0, (as_of - last).days)
                except (ValueError, TypeError):
                    target["rest_days"] = 7
            else:
                target["rest_days"] = 7
        if home_split:
            home["home_gf_pg"] = home_split["gf_pg"]
            home["home_ga_pg"] = home_split["ga_pg"]
        if away_split:
            away["away_gf_pg"] = away_split["gf_pg"]
            away["away_ga_pg"] = away_split["ga_pg"]
        home["last5"] = _stats(home_games, limit=5)
        away["last5"] = _stats(away_games, limit=5)
        home["venue_last5"] = _stats(home_games, "home", limit=5)
        away["venue_last5"] = _stats(away_games, "away", limit=5)
        result[match_id] = {
            "home": {"team": home_team["name"], "league": home_team.get("league", ""), **home},
            "away": {"team": away_team["name"], "league": away_team.get("league", ""), **away},
            "h2h": _h2h(home_games, away_team, away_team["name"]),
            "source": "espn",
            "season": SEASON,
            "half_life_days": HALF_LIFE_DAYS,
        }
        print(f"  基本面 {match_id}: {home_name} vs {away_name} OK")
    payload = {
        "generated_at": datetime.now(CN_TZ).isoformat(timespec="seconds"),
        "source": "espn",
        "season": SEASON,
        "half_life_days": HALF_LIFE_DAYS,
        "events": len(events),
        "matches": result,
    }
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    return payload


if __name__ == "__main__":
    import csv

    with (ROOT / "data" / "odds.csv").open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    data = build_fundamentals(rows)
    print(f"已写出 {OUTPUT_JSON}（{len(data['matches'])} 场）")
