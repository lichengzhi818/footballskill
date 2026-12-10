"""自动赛果：从 ESPN 公开 scoreboard 读取已完成比赛。

不依赖 key；供 settle_results.py 自动结算过滤器/账本。
"""

from __future__ import annotations

import json
import re
import unicodedata
from datetime import date, timedelta
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
CACHE_DIR = ROOT / "data" / "cache" / "results"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
SEASON_SLUGS = {
    "english-premier-league": "eng.1",
    "english-league-championship": "eng.2",
    "spanish-laliga": "esp.1",
    "italian-serie-a": "ita.1",
    "german-bundesliga": "ger.1",
    "french-ligue-1": "fra.1",
    "uefa-champions-league": "uefa.champions",
    "uefa-europa-league": "uefa.europa",
    "uefa-conference-league": "uefa.europa.conf",
    "dutch-eredivisie": "ned.1",
    "portuguese-liga": "por.1",
    "belgian-pro-league": "bel.1",
    "turkish-super-lig": "tur.1",
}


def norm_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = re.sub(r"\b(fc|cf|afc|sc|ac|club|de|futbol|football|the)\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def similarity(left: str, right: str) -> float:
    a, b = norm_name(left), norm_name(right)
    if not a or not b:
        return 0.0
    if a == b:
        return 1.0
    if a in b or b in a:
        return 0.9
    from difflib import SequenceMatcher
    return SequenceMatcher(None, a, b).ratio()


def _score(competitor: dict) -> int | None:
    score = competitor.get("score") or {}
    value = score.get("value") if isinstance(score, dict) else score
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return None


def fetch_date(day: str) -> list[dict]:
    raw = day.replace("-", "")
    cache = CACHE_DIR / f"{raw}.json"
    if cache.is_file():
        payload = json.loads(cache.read_text(encoding="utf-8"))
    else:
        response = httpx.get(
            "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard",
            params={"dates": raw}, headers=HEADERS,
            timeout=30.0, follow_redirects=True, trust_env=False,
        )
        response.raise_for_status()
        payload = response.json()
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    leagues = {}
    for league in payload.get("leagues") or []:
        identifier = str(league.get("id") or "")
        if identifier:
            leagues[identifier] = str(league.get("slug") or league.get("abbreviation") or "").lower()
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
        league_slug = ""
        uid = str(event.get("uid") or "")
        if "~l:" in uid:
            league_slug = leagues.get(uid.split("~l:")[-1].split("~")[0], "")
        if not league_slug:
            season_slug = str((event.get("season") or {}).get("slug") or "").lower()
            for key, slug in SEASON_SLUGS.items():
                if key in season_slug:
                    league_slug = slug
                    break
        rows.append({
            "date": day,
            "event_id": event_id,
            "league": league_slug,
            "home": home,
            "away": away,
            "home_goals": home_score,
            "away_goals": away_score,
            "result": "home" if home_score > away_score else ("draw" if home_score == away_score else "away"),
        })
    return rows


def fetch_closing_odds(event: dict) -> dict | None:
    """读取已结束比赛的收盘 1X2 赔率（ESPN core odds）。"""
    if not event.get("event_id") or not event.get("league"):
        return None
    try:
        from fetch_history import parse_odds
    except ModuleNotFoundError:
        from engine.fetch_history import parse_odds
    url = (
        f"https://sports.core.api.espn.com/v2/sports/soccer/leagues/{event['league']}"
        f"/events/{event['event_id']}/competitions/{event['event_id']}/odds"
    )
    cache = CACHE_DIR / f"{event['event_id']}-odds.json"
    try:
        if cache.is_file():
            payload = json.loads(cache.read_text(encoding="utf-8"))
        else:
            response = httpx.get(url, params={"limit": 100}, headers=HEADERS,
                                 timeout=30.0, follow_redirects=True, trust_env=False)
            response.raise_for_status()
            payload = response.json()
            cache.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        parsed = parse_odds(payload.get("items") or [])
        if not parsed:
            return None
        return {
            "home": parsed["close_home"],
            "draw": parsed["close_draw"],
            "away": parsed["close_away"],
        }
    except Exception:
        return None


def _names(name: str, aliases: dict | None = None) -> list[str]:
    value = (aliases or {}).get(name)
    names = [name]
    if isinstance(value, str):
        names.append(value)
    elif isinstance(value, list):
        names.extend(str(item) for item in value)
    return names


def find_match(rows: list[dict], home: str, away: str, aliases: dict | None = None) -> dict | None:
    best = None
    for row in rows:
        home_score = max(similarity(name, row["home"]) for name in _names(home, aliases))
        away_score = max(similarity(name, row["away"]) for name in _names(away, aliases))
        score = home_score + away_score
        if best is None or score > best[0]:
            best = (score, row)
    if best and best[0] >= 1.2:
        return best[1]
    return None
