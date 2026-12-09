#!/usr/bin/env python3
"""自动生成情报信号：API-Football 伤停/近况 + ESPN 新闻情绪。

输出 web/public/data/signals.json，页面自动加载；手动录入仍然可以覆盖。

用法：
    API_FOOTBALL_KEY=... python engine/fetch_signals.py

免费 API-Football 大约 100 请求/天；脚本一次运行约 30~60 次请求，
建议每天跑 1 次（signals.yml 定时 10:00 北京时间），不要每 15 分钟跑。
"""

from __future__ import annotations

import json
import os
import re
import sys
import time
import unicodedata
from datetime import date, datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "web" / "public" / "data"
TODAY_JSON = DATA_DIR / "today.json"
META_JSON = DATA_DIR / "meta.json"
ALIASES_JSON = ROOT / "data" / "team_aliases.json"
OUTPUT_JSON = DATA_DIR / "signals.json"
PLAYER_ROLES_JSON = ROOT / "data" / "player_roles.json"
CN_TZ = timezone(timedelta(hours=8))

KEY = os.environ.get("API_FOOTBALL_KEY", "").strip()
BASE = os.environ.get("API_FOOTBALL_BASE", "https://v3.football.api-sports.io").rstrip("/")
USE_RAPIDAPI = os.environ.get("API_FOOTBALL_RAPIDAPI", "0").strip().lower() in {
    "1", "true", "yes", "on"
}
AUTO_NEWS = os.environ.get("AUTO_NEWS", "1").strip().lower() not in {
    "0", "false", "no", "off"
}
API_DELAY = float(os.environ.get("API_FOOTBALL_DELAY", "7"))

HEADERS = (
    {
        "x-rapidapi-key": KEY,
        "x-rapidapi-host": "api-football-v1.p.rapidapi.com",
        "Accept": "application/json",
    }
    if USE_RAPIDAPI
    else {
        "x-apisports-key": KEY,
        "Accept": "application/json",
    }
)

NEWS_NEGATIVE = {
    "injury", "injured", "injuries", "out", "doubt", "doubtful", "suspended",
    "ban", "banned", "crisis", "unrest", "defeat", "loss", "lose", "losing",
    "struggle", "struggling", "pressure", "sack", "sacked", "absent", "miss",
    "missing", "ruled", "blow", "setback", "fear", "worry", "concern",
}
NEWS_POSITIVE = {
    "return", "returns", "returned", "fit", "available", "boost", "win",
    "wins", "won", "unbeaten", "comeback", "sign", "signed", "deal", "ready",
    "strong", "impressive", "confident", "recovery", "recover",
}


def log(message: str) -> None:
    print(message, flush=True)


def norm_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = text.replace("&", " and ")
    text = re.sub(r"\b(fc|cf|afc|sc|ac|club|de|futbol|football|the)\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def similarity(left: str, right: str) -> float:
    a, b = norm_name(left), norm_name(right)
    if not a or not b:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    if a in b or b in a:
        ratio = max(ratio, 0.9)
    return ratio


YOUTH_RE = re.compile(
    r"\b(U\s?-?\d{2}|B|II|Women|W|Reserves?|Reserve|Academy|Youth|Primavera)\b",
    re.IGNORECASE,
)


def is_senior_fixture(fixture: dict) -> bool:
    """排除 U19/U20/B 队/女足/青年队，避免把青年队赛程当成一队。"""
    teams = fixture.get("teams") or {}
    league = fixture.get("league") or {}
    text = " ".join([
        str((teams.get("home") or {}).get("name", "")),
        str((teams.get("away") or {}).get("name", "")),
        str(league.get("name", "")),
    ])
    return not YOUTH_RE.search(text)


def load_json(path: Path, default):
    if not path.is_file():
        return default
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def api_get(path: str, params: dict | None = None) -> list:
    url = BASE + path
    if API_DELAY > 0:
        time.sleep(API_DELAY)
    response = httpx.get(
        url,
        headers=HEADERS,
        params=params or {},
        timeout=60.0,
        follow_redirects=True,
        trust_env=False,
    )
    if response.status_code != 200:
        raise RuntimeError(f"API-Football {path} -> HTTP {response.status_code}: {response.text[:300]}")
    payload = response.json()
    errors = payload.get("errors")
    if errors:
        raise RuntimeError(f"API-Football {path} 返回 errors: {errors}")
    remaining = response.headers.get("x-ratelimit-requests-remaining")
    if remaining is not None:
        log(f"  [{path}] 剩余请求 {remaining}")
    return payload.get("response") or []


def team_aliases(name: str, aliases: dict) -> list[str]:
    value = aliases.get(name)
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value:
        return [str(item) for item in value]
    return [name]


def find_fixture(match: dict, fixtures: list[dict], aliases: dict):
    home_aliases = team_aliases(match.get("home_team", ""), aliases)
    away_aliases = team_aliases(match.get("away_team", ""), aliases)
    best = None
    for fixture in fixtures:
        if not is_senior_fixture(fixture):
            continue
        teams = fixture.get("teams") or {}
        home = (teams.get("home") or {}).get("name", "")
        away = (teams.get("away") or {}).get("name", "")
        if not home or not away:
            continue
        home_score = max(similarity(alias, home) for alias in home_aliases)
        away_score = max(similarity(alias, away) for alias in away_aliases)
        score = home_score + away_score
        if best is None or score > best[0]:
            best = (score, fixture, home, away)
    if best and best[0] >= 1.15:
        return best[1], best[2], best[3], best[0]
    return None, None, None, best[0] if best else 0.0


def injury_level(count: int) -> int:
    if count <= 0:
        return 0
    if count == 1:
        return 1
    if count == 2:
        return 2
    return 3


def injury_metrics(items: list[dict], key_players: list[str] | None = None) -> dict:
    """把伤停人数升级为“角色加权”等级。

    - 普通伤停 1.0，questionable/doubtful 0.5；
    - 若球员在 data/player_roles.json 的关键球员名单中，额外 +1.5；
    - 3 名替补 ≈ 2 级，1 名核心 ≈ 2 级，2 名核心 ≈ 3 级。
    """
    key_names = {norm_name(name) for name in (key_players or []) if norm_name(name)}
    count = 0
    key_count = 0
    weighted = 0.0
    for item in items or []:
        player = item.get("player") or {}
        name = str(player.get("name") or "")
        reason = " ".join([
            str(item.get("type") or player.get("type") or ""),
            str(item.get("reason") or player.get("reason") or ""),
        ]).lower()
        if any(word in reason for word in ("questionable", "doubtful", "doubt")):
            severity = 0.5
        else:
            severity = 1.0
        is_key = bool(key_names) and any(
            name_norm and (name_norm in key or key in name_norm)
            for name_norm in [norm_name(name)]
            for key in key_names
        )
        if is_key:
            key_count += 1
            weighted += severity + 1.5
        else:
            weighted += severity
        count += 1

    if weighted < 0.75:
        level = 0
    elif weighted < 1.5:
        level = 1
    elif weighted < 3.5:
        level = 2
    else:
        level = 3
    return {
        "count": count,
        "key_count": key_count,
        "weighted": round(weighted, 2),
        "level": level,
    }


def key_player_names(
    team_cn: str,
    team_en: str,
    aliases: dict,
    roles: dict,
) -> list[str]:
    names = []
    for name in [team_cn, team_en] + team_aliases(team_cn, aliases) + team_aliases(team_en, aliases):
        value = roles.get(name)
        if isinstance(value, list):
            names.extend(str(item) for item in value)
        elif isinstance(value, str):
            names.append(value)
    return list(dict.fromkeys(names))


def form_score(points: int) -> int:
    if points <= 3:
        return -2
    if points <= 6:
        return -1
    if points <= 9:
        return 0
    if points <= 12:
        return 1
    return 2


def espn_search(team_name: str):
    queries = [team_name]
    if "/" in team_name:
        queries.append(team_name.replace("/", " "))
        queries.append(team_name.split("/")[0])
    for query in queries:
        result = _espn_search_once(query)
        if result:
            return result
    return None


def _espn_search_once(team_name: str):
    try:
        response = httpx.get(
            "https://site.web.api.espn.com/apis/search/v2",
            params={"query": team_name, "limit": 10},
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            timeout=20.0,
            follow_redirects=True,
            trust_env=False,
        )
        response.raise_for_status()
        payload = response.json()
    except Exception as exc:
        log(f"  ESPN 搜索失败 {team_name}: {exc}")
        return None

    for group in payload.get("results") or []:
        if group.get("type") != "team":
            continue
        for item in group.get("contents") or []:
            league = item.get("defaultLeagueSlug")
            uid = str(item.get("uid") or "")
            if league and "~t:" in uid:
                return {
                    "name": item.get("displayName") or team_name,
                    "league": league,
                    "team_id": uid.split("~t:")[-1],
                }
    return None


def espn_news(league: str, cache: dict):
    if league in cache:
        return cache[league]
    try:
        response = httpx.get(
            f"https://site.api.espn.com/apis/site/v2/sports/soccer/{league}/news",
            params={"limit": 50},
            headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
            timeout=20.0,
            follow_redirects=True,
            trust_env=False,
        )
        response.raise_for_status()
        articles = response.json().get("articles") or []
    except Exception as exc:
        log(f"  ESPN 新闻失败 {league}: {exc}")
        articles = []
    cache[league] = articles
    return articles


def espn_form(team_info: dict | None, season: int, cache: dict) -> int:
    """从 ESPN 球队赛程计算近 5 场积分，免费版 API-Football 不开放 2026 赛季。"""
    if not team_info:
        return 0
    key = f"{team_info['league']}:{team_info['team_id']}"
    if key not in cache:
        try:
            response = httpx.get(
                f"https://site.api.espn.com/apis/site/v2/sports/soccer/{team_info['league']}"
                f"/teams/{team_info['team_id']}/schedule",
                params={"season": season},
                headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"},
                timeout=25.0,
                follow_redirects=True,
                trust_env=False,
            )
            response.raise_for_status()
            cache[key] = response.json().get("events") or []
        except Exception as exc:
            log(f"  ESPN 赛程失败 {team_info.get('name')}: {exc}")
            cache[key] = []

    completed = []
    for event in cache[key]:
        competitions = event.get("competitions") or []
        if not competitions:
            continue
        competition = competitions[0]
        status = (competition.get("status") or {}).get("type") or {}
        if not status.get("completed"):
            continue
        team_score = opponent_score = None
        for competitor in competition.get("competitors") or []:
            score = competitor.get("score") or {}
            value = score.get("value") if isinstance(score, dict) else score
            if value is None:
                continue
            if str((competitor.get("team") or {}).get("id")) == str(team_info["team_id"]):
                team_score = float(value)
            else:
                opponent_score = float(value)
        if team_score is None or opponent_score is None:
            continue
        completed.append((event.get("date", ""), team_score, opponent_score))

    completed.sort(key=lambda item: item[0], reverse=True)
    points = 0
    for _, scored, conceded in completed[:5]:
        if scored > conceded:
            points += 3
        elif scored == conceded:
            points += 1
    return form_score(points)


def news_score(team_name: str, league: str, cache: dict) -> int:
    tokens = [token for token in norm_name(team_name).split() if len(token) >= 3]
    if not tokens:
        return 0
    negative = positive = 0
    for article in espn_news(league, cache):
        text = " ".join([
            str(article.get("headline") or ""),
            str(article.get("description") or ""),
        ])
        normalized = norm_name(text)
        if not any(token in normalized for token in tokens):
            continue
        words = set(re.findall(r"[a-z']+", text.lower()))
        negative += len(words & NEWS_NEGATIVE)
        positive += len(words & NEWS_POSITIVE)
    if negative >= positive + 2:
        return -1
    if positive >= negative + 2:
        return 1
    return 0


def build_signals() -> dict:
    matches = load_json(TODAY_JSON, [])
    if not isinstance(matches, list) or not matches:
        raise SystemExit("today.json 不存在或为空")

    meta = load_json(META_JSON, {})
    generated = str(meta.get("generated_at") or "")
    # 优先使用导出时写入的 match_date，避免 signals 跟着“生成时间”跨日错位。
    target_date = str(meta.get("match_date") or "") or (generated[:10] or datetime.now(CN_TZ).date().isoformat())
    aliases = load_json(ALIASES_JSON, {})
    player_roles = load_json(PLAYER_ROLES_JSON, {})

    log(f"目标日期：{target_date}")
    target = date.fromisoformat(target_date)
    query_dates = [target.isoformat(), (target + timedelta(days=1)).isoformat()]
    fixtures = []
    seen_ids = set()
    for query_date in query_dates:
        try:
            batch = api_get("/fixtures", {"date": query_date, "timezone": "Asia/Shanghai"})
        except Exception as exc:
            # 免费版只开放最近日期；target+1 越界时不能拖垮整个任务。
            log(f"API-Football {query_date} 赛程不可用，跳过：{exc}")
            continue
        log(f"API-Football {query_date} 赛程：{len(batch)} 场")
        for fixture in batch:
            fixture_id = (fixture.get("fixture") or {}).get("id")
            if fixture_id in seen_ids:
                continue
            seen_ids.add(fixture_id)
            fixtures.append(fixture)
    if not fixtures:
        raise SystemExit("API-Football 没有返回目标日期范围内的可用赛程")
    log(f"去重后赛程：{len(fixtures)} 场")

    output = {}
    news_cache: dict = {}
    form_cache: dict = {}
    season_year = int(target_date[:4])
    for match in matches:
        match_id = str(match.get("match_id") or "")
        home_cn = match.get("home_team", "")
        away_cn = match.get("away_team", "")
        fixture, home_en, away_en, score = find_fixture(match, fixtures, aliases)
        if not fixture:
            log(f"  跳过 {match_id} {home_cn} vs {away_cn}：未匹配到赛程（相似度 {score:.2f}）")
            continue
        fixture_date = str((fixture.get("fixture") or {}).get("date") or "")[:10]
        if fixture_date and fixture_date not in query_dates:
            log(f"  跳过 {match_id}：赛程日期 {fixture_date} 不在目标范围 {query_dates}")
            continue

        teams = fixture.get("teams") or {}
        home_id = (teams.get("home") or {}).get("id")
        away_id = (teams.get("away") or {}).get("id")
        league = fixture.get("league") or {}
        season = league.get("season")
        fixture_id = (fixture.get("fixture") or {}).get("id")
        log(f"  匹配 {match_id}: {home_cn} vs {away_cn} -> {home_en} vs {away_en} (fixture {fixture_id})")

        injuries = []
        try:
            injuries = api_get("/injuries", {"fixture": fixture_id})
        except Exception as exc:
            log(f"    伤停查询失败：{exc}")

        home_injuries = [
            item for item in injuries
            if (item.get("team") or {}).get("id") == home_id
        ]
        away_injuries = [
            item for item in injuries
            if (item.get("team") or {}).get("id") == away_id
        ]
        home_detail = injury_metrics(
            home_injuries,
            key_player_names(home_cn, home_en, aliases, player_roles),
        )
        away_detail = injury_metrics(
            away_injuries,
            key_player_names(away_cn, away_en, aliases, player_roles),
        )

        home_form = away_form = 0
        home_news = away_news = 0
        home_espn = espn_search(home_en) or espn_search(team_aliases(home_cn, aliases)[0])
        away_espn = espn_search(away_en) or espn_search(team_aliases(away_cn, aliases)[0])
        year = season or season_year
        if home_espn:
            home_form = espn_form(home_espn, year, form_cache)
        if away_espn:
            away_form = espn_form(away_espn, year, form_cache)
        if AUTO_NEWS:
            if home_espn:
                home_news = news_score(home_espn["name"], home_espn["league"], news_cache)
            if away_espn:
                away_news = news_score(away_espn["name"], away_espn["league"], news_cache)

        output[match_id] = {
            "fixture_id": fixture_id,
            "league": league.get("name") or "",
            "season": season,
            "home": {
                "injury": home_detail["level"],
                "injury_detail": home_detail,
                "form": home_form,
                "motivation": 0,
                "news": home_news,
            },
            "away": {
                "injury": away_detail["level"],
                "injury_detail": away_detail,
                "form": away_form,
                "motivation": 0,
                "news": away_news,
            },
            "source": "api-football+espn",
        }

    now = datetime.now(CN_TZ).isoformat(timespec="seconds")
    return {
        "generated_at": now,
        "match_date": target_date,
        "source": "api-football+espn",
        "note": (
            "伤停按角色加权（关键球员名单见 data/player_roles.json）；"
            "近况按近 5 场积分；新闻情绪来自 ESPN 标题/摘要关键词；动机仍需手动。"
        ),
        "matches": output,
    }


def main() -> int:
    if not KEY:
        log("API_FOOTBALL_KEY 未设置，跳过自动情报。")
        return 0
    try:
        status = api_get("/status")
        info = status[0] if isinstance(status, list) and status else status
        if isinstance(info, dict):
            account = info.get("account") or {}
            requests_info = info.get("requests") or {}
            log(
                "API-Football 已连接："
                f"{account.get('email', 'unknown')}，"
                f"今日请求 {requests_info.get('current', '?')}/{requests_info.get('limit_day', '?')}"
            )
    except Exception as exc:
        log(f"API-Football 连接失败：{exc}")
        return 1

    signals = build_signals()
    OUTPUT_JSON.parent.mkdir(parents=True, exist_ok=True)
    with OUTPUT_JSON.open("w", encoding="utf-8") as fh:
        json.dump(signals, fh, ensure_ascii=False, indent=2)
        fh.write("\n")

    log(f"已写出：{OUTPUT_JSON}（{len(signals['matches'])} 场）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
