"""赛前情报 Agent：搜索新闻 -> DeepSeek 结构化 -> signals.json。

默认使用免费的 DuckDuckGo（如果安装）和 ESPN 新闻兜底；DeepSeek 需要
DEEPSEEK_API_KEY。没有 key 时使用关键词启发式，输出会标记为 heuristic。
"""

from __future__ import annotations

import argparse
import json
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx

ROOT = Path(__file__).resolve().parent.parent
ALIASES_JSON = ROOT / "data" / "team_aliases.json"
SIGNALS_JSON = ROOT / "web" / "public" / "data" / "signals.json"
NEWS_JSON = ROOT / "web" / "public" / "data" / "news_signals.json"
HISTORY_CSV = ROOT / "data" / "news_history.csv"
CN_TZ = timezone(timedelta(hours=8))
NEWS_PROXY = os.environ.get("NEWS_PROXY", "http://127.0.0.1:7890").strip()
SEARCH_DAYS = 3
DEEPSEEK_URL = os.environ.get("DEEPSEEK_URL", "https://api.deepseek.com/chat/completions")
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
DEEPSEEK_KEY = os.environ.get("DEEPSEEK_API_KEY", "").strip()
MAX_RESULTS = 5
DELAY = float(os.environ.get("NEWS_DELAY", "1.5"))
INJURY_MAP = {"none": 0, "minor": 1, "core": 2, "multiple": 3}
FORM_MAP = {"up": 1, "stable": 0, "down": -1}
MOTIVATION_MAP = {"high": 1, "medium": 0, "low": -1}
NEWS_MAP = {"positive": 1, "neutral": 0, "negative": -1}


def _load(path: Path, default):
    if not path.is_file():
        return default
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _aliases(name: str, aliases: dict) -> list[str]:
    value = aliases.get(name)
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value:
        return [str(item) for item in value]
    return [name]


def _get(url: str, params: dict | None = None, timeout: float = 30.0) -> httpx.Response:
    """先直连，再尝试本地代理（DuckDuckGo/Google 在国内常需要代理）。"""
    try:
        return httpx.get(
            url, params=params or {}, headers={"User-Agent": "Mozilla/5.0"},
            timeout=timeout, follow_redirects=True, trust_env=False,
        )
    except Exception:
        if not NEWS_PROXY:
            raise
        return httpx.get(
            url, params=params or {}, headers={"User-Agent": "Mozilla/5.0"},
            timeout=timeout, follow_redirects=True, proxy=NEWS_PROXY,
        )


def _search_google_news(team_name: str) -> list[dict]:
    query = f'{team_name} injury OR suspension OR "team news" OR preview when:{SEARCH_DAYS}d'
    url = (
        "https://news.google.com/rss/search?q=" + quote(query)
        + "&hl=en-US&gl=US&ceid=US:en"
    )
    try:
        response = _get(url)
        response.raise_for_status()
        root = ET.fromstring(response.text)
    except Exception:
        return []
    cutoff = datetime.now(timezone.utc) - timedelta(days=SEARCH_DAYS)
    output = []
    for item in root.findall(".//item"):
        published = item.findtext("pubDate") or ""
        try:
            date = parsedate_to_datetime(published)
            if date.tzinfo is None:
                date = date.replace(tzinfo=timezone.utc)
            if date < cutoff:
                continue
        except (TypeError, ValueError):
            date = None
        output.append({
            "title": item.findtext("title") or "",
            "summary": item.findtext("description") or "",
            "date": date.isoformat() if date else "",
            "source": "google-news",
        })
        if len(output) >= MAX_RESULTS:
            break
    return output


def _search_duckduckgo(query: str) -> list[dict]:
    try:
        from duckduckgo_search import DDGS
    except Exception:
        return []
    try:
        with DDGS() as ddgs:
            results = list(ddgs.news(query, timelimit="d", max_results=MAX_RESULTS))
        return [
            {
                "title": item.get("title") or "",
                "summary": item.get("body") or "",
                "date": item.get("date") or "",
                "source": "duckduckgo",
            }
            for item in results
        ]
    except Exception:
        return []


def _search_espn(team_name: str) -> list[dict]:
    try:
        try:
            from fetch_signals import espn_search, espn_news
        except ModuleNotFoundError:
            from engine.fetch_signals import espn_search, espn_news
        team = espn_search(team_name)
        if not team:
            return []
        articles = espn_news(team["league"], {})
        token = team_name.lower().split()[0] if team_name else ""
        output = []
        for article in articles:
            text = (article.get("headline") or "") + " " + (article.get("description") or "")
            if token and token not in text.lower():
                continue
            output.append({
                "title": article.get("headline") or "",
                "summary": article.get("description") or "",
                "date": article.get("published") or "",
                "source": "espn",
            })
            if len(output) >= MAX_RESULTS:
                break
        return output
    except Exception:
        return []


def _relevant(article: dict, names: list[str]) -> bool:
    text = (str(article.get("title") or "") + " " + str(article.get("summary") or "")).lower()
    if not text.strip():
        return False
    for name in names:
        for token in re.findall(r"[a-z0-9]{4,}", name.lower()):
            if token in text:
                return True
        for char in name:
            if "\u4e00" <= char <= "\u9fff" and char in text:
                return True
    return False


def search_team(team_cn: str, aliases: dict) -> list[dict]:
    names = _aliases(team_cn, aliases)
    articles = []
    for name in names[:2]:
        articles.extend(_search_google_news(name))
        for suffix in ("injury", "team news", "preview"):
            articles.extend(_search_duckduckgo(f"{name} {suffix}"))
            time.sleep(0.3)
    if not articles:
        for name in names[:2]:
            articles.extend(_search_espn(name))
    seen = set()
    output = []
    for article in articles:
        key = (article.get("title") or "")[:80]
        if not key or key in seen:
            continue
        if not _relevant(article, names):
            continue
        seen.add(key)
        output.append(article)
        if len(output) >= MAX_RESULTS:
            break
    return output


def _prompt(home: str, away: str, home_articles: list[dict], away_articles: list[dict]) -> str:
    def block(name: str, articles: list[dict]) -> str:
        if not articles:
            return f"{name}：没有找到相关新闻。"
        return name + "：\n" + "\n".join(
            f"- [{item.get('date', '')}] {item.get('title', '')}：{item.get('summary', '')}"
            for item in articles
        )

    return (
        "你是足球赛前情报分析员。只根据下面最近 3 天新闻，分别评估主队和客队。"
        "严格输出 JSON，不要 markdown，不要解释。格式：\n"
        '{"home":{"injury_impact":"none|minor|core|multiple",'
        '"form_trend":"up|stable|down","motivation":"high|medium|low",'
        '"news_sentiment":"positive|neutral|negative"},'
        '"away":{...},"confidence":0.0}'
        f"\n比赛：{home} vs {away}\n\n{block('主队 ' + home, home_articles)}\n\n"
        f"{block('客队 ' + away, away_articles)}\n"
        "规则：没有证据时填 none/stable/medium/neutral；不要根据球队名气猜测。"
        "confidence 含义：0=没有相关新闻；0.2-0.4=只有泛泛新闻；"
        "0.5-0.7=有可信预览/近况；0.8-1=有明确伤停/首发/官方消息。"
    )


def _parse_json(text: str) -> dict | None:
    text = str(text or "").strip()
    text = re.sub(r"^```(?:json)?\s*", "", text)
    text = re.sub(r"\s*```$", "", text)
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end <= start:
        return None
    try:
        return json.loads(text[start:end + 1])
    except json.JSONDecodeError:
        return None


def _validate(payload: Any) -> dict | None:
    if not isinstance(payload, dict):
        return None
    result = {}
    for side in ("home", "away"):
        item = payload.get(side)
        if not isinstance(item, dict):
            return None
        injury = str(item.get("injury_impact") or "none").lower()
        form = str(item.get("form_trend") or "stable").lower()
        motivation = str(item.get("motivation") or "medium").lower()
        news = str(item.get("news_sentiment") or "neutral").lower()
        if injury not in INJURY_MAP or form not in FORM_MAP:
            return None
        if motivation not in MOTIVATION_MAP or news not in NEWS_MAP:
            return None
        result[side] = {
            "injury_impact": injury,
            "form_trend": form,
            "motivation": motivation,
            "news_sentiment": news,
        }
    try:
        result["confidence"] = max(0.0, min(1.0, float(payload.get("confidence", 0.5))))
    except (TypeError, ValueError):
        result["confidence"] = 0.5
    return result


def _post_json(url: str, payload: dict, headers: dict, timeout: float = 60.0) -> httpx.Response:
    try:
        return httpx.post(url, json=payload, headers=headers, timeout=timeout, trust_env=False)
    except Exception:
        if not NEWS_PROXY:
            raise
        return httpx.post(url, json=payload, headers=headers, timeout=timeout, proxy=NEWS_PROXY)


def call_deepseek(
    home: str,
    away: str,
    home_articles: list[dict],
    away_articles: list[dict],
) -> dict | None:
    if not DEEPSEEK_KEY:
        return None
    prompt = _prompt(home, away, home_articles, away_articles)
    for attempt in range(2):
        try:
            response = _post_json(
                DEEPSEEK_URL,
                {
                    "model": DEEPSEEK_MODEL,
                    "messages": [
                        {"role": "system", "content": "只输出严格 JSON。"},
                        {"role": "user", "content": prompt},
                    ],
                    "temperature": 0.1,
                    "response_format": {"type": "json_object"},
                },
                {"Authorization": f"Bearer {DEEPSEEK_KEY}", "Content-Type": "application/json"},
                timeout=60.0,
            )
            response.raise_for_status()
            content = response.json()["choices"][0]["message"]["content"]
            parsed = _validate(_parse_json(content))
            if parsed:
                parsed["source"] = "deepseek"
                return parsed
        except Exception as exc:
            print(f"  DeepSeek 失败（{attempt + 1}/2）：{str(exc)[:160]}")
            time.sleep(2 + attempt * 3)
    return None


def heuristic(home: str, away: str, articles: list[dict]) -> dict:
    """无 key 时的保守兜底，不伪装成 DeepSeek。"""
    text = " ".join((item.get("title", "") + " " + item.get("summary", "")) for item in articles).lower()
    result = {}
    for side in ("home", "away"):
        injury = "none"
        if any(word in text for word in ("多名", "数名", "several", "multiple")):
            injury = "multiple"
        elif any(word in text for word in ("核心", "key player", "主力")):
            injury = "core"
        elif any(word in text for word in ("伤停", "injured", "injury", "suspended", "缺阵")):
            injury = "minor"
        form = "stable"
        if any(word in text for word in ("连胜", "unbeaten", "won", "回暖")):
            form = "up"
        elif any(word in text for word in ("连败", "defeat", "lost", "低迷")):
            form = "down"
        motivation = "medium"
        if any(word in text for word in ("必须赢", "保级", "争冠", "must win")):
            motivation = "high"
        elif any(word in text for word in ("轮换", "已出线", "rotation")):
            motivation = "low"
        news = "neutral"
        if any(word in text for word in ("利好", "回归", "boost", "return")):
            news = "positive"
        elif any(word in text for word in ("危机", "crisis", "冲突", "unrest")):
            news = "negative"
        result[side] = {
            "injury_impact": injury, "form_trend": form,
            "motivation": motivation, "news_sentiment": news,
        }
    result["confidence"] = 0.3
    result["source"] = "heuristic"
    return result


def to_signal_fields(item: dict) -> dict:
    return {
        "injury": INJURY_MAP[item["injury_impact"]],
        "form": FORM_MAP[item["form_trend"]],
        "motivation": MOTIVATION_MAP[item["motivation"]],
        "news": NEWS_MAP[item["news_sentiment"]],
    }


def generate_for_match(row: dict, aliases: dict, dry_run: bool = False) -> dict | None:
    match_id = str(row.get("match_id") or "")
    home = str(row.get("home") or row.get("home_team") or "")
    away = str(row.get("away") or row.get("away_team") or "")
    articles_home = search_team(home, aliases)
    articles_away = search_team(away, aliases)
    print(f"[{match_id}] {home} vs {away}：主队新闻 {len(articles_home)} 条，客队新闻 {len(articles_away)} 条")
    for article in (articles_home + articles_away)[:4]:
        print(f"  - {article.get('title', '')[:90]}")
    result = call_deepseek(home, away, articles_home, articles_away)
    if not result:
        result = heuristic(home, away, articles_home + articles_away)
    if not DEEPSEEK_KEY:
        print("  DEEPSEEK_API_KEY 未设置：本次为 heuristic，不覆盖旧伤停")
    if dry_run:
        print(json.dumps(result, ensure_ascii=False, indent=2))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description="赛前新闻情报 Agent")
    parser.add_argument("--match-id", help="只跑某场")
    parser.add_argument("--input", default=str(ROOT / "data" / "odds.csv"))
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--dry-run", action="store_true")
    parser.add_argument("--force-heuristic", action="store_true")
    args = parser.parse_args()
    import csv
    with Path(args.input).open("r", encoding="utf-8-sig", newline="") as fh:
        rows = list(csv.DictReader(fh))
    if args.match_id:
        rows = [row for row in rows if str(row.get("match_id")) == args.match_id]
    if args.limit:
        rows = rows[:args.limit]
    aliases = _load(ALIASES_JSON, {})
    output = {}
    for row in rows:
        result = generate_for_match(row, aliases, dry_run=args.dry_run)
        if result:
            output[str(row.get("match_id"))] = result
        time.sleep(DELAY)
    if args.dry_run:
        return 0
    # 存档所有 AI 结果，供后续 confidence 校准。
    import csv as _csv
    history_fields = [
        "date", "match_id", "home", "away", "confidence", "source",
        "home_injury", "home_form", "home_motivation", "home_news",
        "away_injury", "away_form", "away_motivation", "away_news", "actual_result",
    ]
    old = []
    if HISTORY_CSV.is_file():
        with HISTORY_CSV.open("r", encoding="utf-8-sig", newline="") as fh:
            old = list(_csv.DictReader(fh))
    indexed = {(row.get("date"), row.get("match_id")): row for row in old}
    for row in rows:
        match_id = str(row.get("match_id") or "")
        item = output.get(match_id)
        if not item:
            continue
        home = to_signal_fields(item["home"])
        away = to_signal_fields(item["away"])
        key = (row.get("match_date") or datetime.now(CN_TZ).date().isoformat(), match_id)
        indexed[key] = {
            "date": key[0], "match_id": match_id,
            "home": row.get("home") or "", "away": row.get("away") or "",
            "confidence": item.get("confidence", 0),
            "source": item.get("source", ""),
            "home_injury": home["injury"], "home_form": home["form"],
            "home_motivation": home["motivation"], "home_news": home["news"],
            "away_injury": away["injury"], "away_form": away["form"],
            "away_motivation": away["motivation"], "away_news": away["news"],
            "actual_result": "",
        }
    HISTORY_CSV.parent.mkdir(parents=True, exist_ok=True)
    with HISTORY_CSV.open("w", encoding="utf-8", newline="") as fh:
        writer = _csv.DictWriter(fh, fieldnames=history_fields)
        writer.writeheader()
        writer.writerows(sorted(indexed.values(), key=lambda row: (row["date"], row["match_id"])))
    existing = _load(SIGNALS_JSON, {"matches": {}})
    existing.setdefault("matches", {})
    merged = 0
    for match_id, item in output.items():
        # 启发式且置信度低时不覆盖 API-Football 的伤停数据。
        if item.get("source") == "heuristic" and not args.force_heuristic:
            continue
        existing["matches"][match_id] = {
            "home": {**to_signal_fields(item["home"]), "source": item.get("source", "news_agent")},
            "away": {**to_signal_fields(item["away"]), "source": item.get("source", "news_agent")},
            "source": "news_agent",
            "confidence": item.get("confidence", 0.3),
        }
        merged += 1
    existing["news_generated_at"] = datetime.now(CN_TZ).isoformat(timespec="seconds")
    existing["news_source"] = "duckduckgo/google-news/espn + deepseek"
    SIGNALS_JSON.parent.mkdir(parents=True, exist_ok=True)
    SIGNALS_JSON.write_text(json.dumps(existing, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    NEWS_JSON.write_text(json.dumps({"matches": output}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"已更新 {SIGNALS_JSON}（{merged}/{len(output)} 场；无 DeepSeek 时不覆盖旧伤停）")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
