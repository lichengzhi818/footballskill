"""赔率去水管道：优先拉取 Sporttery 真实赔率，回退本地 CSV，去水后输出。"""

import argparse
import csv
import json
import math
import os
import re
import subprocess
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from difflib import SequenceMatcher
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value) if value else default


INPUT_CSV = _env_path("PIPELINE_INPUT_CSV", PROJECT_ROOT / "data" / "odds.csv")
OUTPUT_CSV = _env_path("PIPELINE_OUTPUT_CSV", PROJECT_ROOT / "output" / "probabilities.csv")
ALIASES_JSON = _env_path("PIPELINE_ALIASES", PROJECT_ROOT / "data" / "team_aliases.json")
PIPELINE_META = _env_path("PIPELINE_META", PROJECT_ROOT / "data" / "pipeline_meta.json")
ODDS_HISTORY = _env_path("PIPELINE_ODDS_HISTORY", PROJECT_ROOT / "data" / "odds_history.csv")
ODDS_HISTORY_FIELDS = [
    "captured_at", "date", "match_id", "home", "away", "kickoff",
    "home_win", "draw", "away_win", "source",
]

ODDS_KEYS = ("home_win", "draw", "away_win")
CN_TZ = timezone(timedelta(hours=8))
EARLY_CUTOFF = "08:00:00"
LAST_WINDOW_META: dict = {}

# 备用数据源：ESPN 公开 scoreboard，无需 key，海外 GitHub runner 可访问。
ESPN_SCOREBOARD = "https://site.api.espn.com/apis/site/v2/sports/soccer/all/scoreboard"
ESPN_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                  "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
}

# 竞彩公开接口：优先 uniform（GitHub Actions 等海外出口更常可用），
# 失败再回退 jc（旧接口，部分网络会返回 567）。had = 胜平负。
SPORTTERY_ENDPOINTS = (
    (
        "uniform",
        "https://webapi.sporttery.cn/gateway/uniform/football/getMatchCalculatorV1.qry",
        {"channel": "tycp"},
    ),
    (
        "jc",
        "https://webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry",
        {"poolCode": "had", "channel": "c"},
    ),
)
SPORTTERY_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"
    ),
    "Referer": "https://m.sporttery.cn/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
}

# 默认直连；需要走系统代理时设 SPORTTERY_TRUST_ENV=1。
TRUST_ENV = os.environ.get("SPORTTERY_TRUST_ENV", "0").strip().lower() in {
    "1", "true", "yes", "on"
}


def read_odds(path):
    """读取赔率 CSV，返回行字典列表。"""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return list(csv.DictReader(f))


def devig(home_win, draw, away_win):
    """乘法去水：返回 (三项去水概率字典, overround)；赔率无效时返回 None。"""
    odds = (home_win, draw, away_win)
    if any(o is None or not math.isfinite(o) or o <= 1 for o in odds):
        return None
    raw = [1.0 / o for o in odds]
    total = sum(raw)
    return {
        "home_win_prob": raw[0] / total,
        "draw_prob": raw[1] / total,
        "away_win_prob": raw[2] / total,
    }, total - 1.0


def _match_num_date(date: str) -> str:
    """把 today / YYYY-MM-DD / YYMMDD 转成上游使用的 YYMMDD。"""
    value = (date or "today").strip().lower()
    if value == "today":
        return datetime.now(CN_TZ).strftime("%y%m%d")
    if len(value) == 6 and value.isdigit():
        return value
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%y%m%d")
    except ValueError:
        return value


def _target_calendar_date(date: str) -> str:
    """把 today / YYYY-MM-DD / YYMMDD 转成 YYYY-MM-DD（北京时间）。"""
    value = (date or "today").strip().lower()
    if value == "today":
        return datetime.now(CN_TZ).date().isoformat()
    if len(value) == 6 and value.isdigit():
        return datetime.strptime("20" + value, "%Y%m%d").date().isoformat()
    try:
        return datetime.strptime(value, "%Y-%m-%d").date().isoformat()
    except ValueError:
        return datetime.now(CN_TZ).date().isoformat()


def _match_in_window(match: dict, target_date: str) -> bool:
    """竞彩业务日包含次日凌晨：当天全天 + 次日 08:00 前。"""
    match_date = str(match.get("matchDate") or "").strip()
    match_time = str(match.get("matchTime") or "00:00:00").strip()
    if not match_date:
        return True
    if match_date == target_date:
        return True
    next_date = (datetime.strptime(target_date, "%Y-%m-%d").date() + timedelta(days=1)).isoformat()
    return match_date == next_date and match_time < EARLY_CUTOFF


def _parse_sporttery_payload(payload: dict, target_date: str) -> list[dict]:
    """把竞彩 calculator JSON 解析成统一下注行。

    不能只按 matchNumDate 过滤：竞彩业务日会把次日凌晨赛事放在同一组里，
    应优先按每场的 matchDate + matchTime 判断窗口。
    """
    if not payload.get("success"):
        raise RuntimeError(f"上游返回失败：{payload.get('errorMessage', '未知错误')}")

    groups = payload.get("value", {}).get("matchInfoList") or []
    rows = []
    skipped_no_odds = []
    window_count = 0
    for group in groups:
        for match in group.get("subMatchList") or []:
            if not _match_in_window(match, target_date):
                continue
            window_count += 1
            had = match.get("had") or {}
            try:
                home_win = float(had["h"])
                draw = float(had["d"])
                away_win = float(had["a"])
            except (KeyError, TypeError, ValueError):
                skipped_no_odds.append(str(match.get("matchId") or ""))
                continue  # 未开售胜平负（例如只有让球/比分）
            had_pool = next(
                (pool for pool in (match.get("poolList") or [])
                 if pool.get("poolCode") == "HAD"),
                {},
            ) or {}
            single = 1 if (
                had_pool.get("single") in (1, "1")
                or had_pool.get("bettingSingle") in (1, "1")
            ) else 0
            rows.append({
                "match_id": str(match.get("matchId") or match.get("matchNumStr") or ""),
                "home": match.get("homeTeamAbbName") or match.get("homeTeamAllName") or "",
                "away": match.get("awayTeamAbbName") or match.get("awayTeamAllName") or "",
                "home_win": home_win,
                "draw": draw,
                "away_win": away_win,
                "single": single,
                "match_date": match.get("matchDate") or "",
                "match_time": match.get("matchTime") or "",
                "source": "sporttery",
            })
    if skipped_no_odds:
        print(f"未开售胜平负，跳过：{', '.join(skipped_no_odds)}")
    print(
        f"业务日窗口 {target_date} 赛程 {window_count} 场，"
        f"开售胜平负 {len(rows)} 场，未开售 {len(skipped_no_odds)} 场"
    )
    global LAST_WINDOW_META
    LAST_WINDOW_META = {
        "target_date": target_date,
        "fixture_count": window_count,
        "match_count": len(rows),
        "unpriced_count": len(skipped_no_odds),
        "unpriced_ids": skipped_no_odds,
    }
    if not rows:
        raise RuntimeError(f"{target_date} 没有可用的胜平负赔率")
    return rows


def _espn_dates(date: str) -> list[str]:
    value = (date or "today").strip().lower()
    if value == "today":
        base = datetime.now(CN_TZ).date()
    elif len(value) == 6 and value.isdigit():
        base = datetime.strptime("20" + value, "%Y%m%d").date()
    else:
        base = datetime.strptime(value, "%Y-%m-%d").date()
    # 竞彩“今天”的比赛可能在北京时间次日凌晨，ESPN 用 UTC 日期，两个都查。
    return [(base + timedelta(days=offset)).strftime("%Y%m%d") for offset in (0, 1)]


def _load_aliases() -> dict:
    if not ALIASES_JSON.is_file():
        return {}
    with open(ALIASES_JSON, encoding="utf-8") as fh:
        return json.load(fh)


def _alias_values(name: str, aliases: dict) -> list[str]:
    value = aliases.get(name)
    if isinstance(value, str):
        return [value]
    if isinstance(value, list) and value:
        return [str(item) for item in value]
    return [name]


def _norm_name(value: str) -> str:
    text = unicodedata.normalize("NFKD", str(value or ""))
    text = text.encode("ascii", "ignore").decode("ascii").lower()
    text = text.replace("&", " and ")
    text = re.sub(r"\b(fc|cf|afc|sc|ac|club|de|futbol|football|the)\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def _similarity(left: str, right: str) -> float:
    a, b = _norm_name(left), _norm_name(right)
    if not a or not b:
        return 0.0
    ratio = SequenceMatcher(None, a, b).ratio()
    if a in b or b in a:
        ratio = max(ratio, 0.9)
    return ratio


def _american_to_decimal(value) -> float | None:
    try:
        ml = float(str(value).strip().replace("+", ""))
    except (TypeError, ValueError):
        return None
    if ml == 0:
        return None
    if 0 < ml < 10:
        return ml  # 已经是小数赔率
    return 1 + ml / 100 if ml > 0 else 1 + 100 / abs(ml)


def _extract_espn_odds(event: dict) -> dict | None:
    competitions = event.get("competitions") or []
    if not competitions:
        return None
    for item in competitions[0].get("odds") or []:
        if not isinstance(item, dict):
            continue
        moneyline = item.get("moneyline") or {}
        home = ((moneyline.get("home") or {}).get("close") or {}).get("odds")
        away = ((moneyline.get("away") or {}).get("close") or {}).get("odds")
        draw = ((moneyline.get("draw") or {}).get("close") or {}).get("odds")
        if draw is None:
            draw = (item.get("drawOdds") or {}).get("moneyLine")
        home_dec = _american_to_decimal(home)
        draw_dec = _american_to_decimal(draw)
        away_dec = _american_to_decimal(away)
        if all(value and value > 1 for value in (home_dec, draw_dec, away_dec)):
            return {
                "home_win": round(home_dec, 4),
                "draw": round(draw_dec, 4),
                "away_win": round(away_dec, 4),
            }
    return None


def fetch_espn_odds(target_rows: list[dict], date: str) -> list[dict]:
    """用 ESPN 公开 scoreboard 作为海外备用赔率源（无需 key）。"""
    import httpx

    aliases = _load_aliases()
    events = []
    seen = set()
    for espn_date in _espn_dates(date):
        try:
            response = httpx.get(
                ESPN_SCOREBOARD,
                params={"dates": espn_date},
                headers=ESPN_HEADERS,
                timeout=40.0,
                follow_redirects=True,
                trust_env=TRUST_ENV,
            )
            response.raise_for_status()
            batch = response.json().get("events") or []
        except Exception as exc:
            print(f"警告：ESPN {espn_date} 请求失败：{exc}")
            continue
        for event in batch:
            event_id = event.get("id")
            if event_id in seen:
                continue
            seen.add(event_id)
            events.append(event)
        print(f"ESPN {espn_date} 赛程：{len(batch)} 场")
    if not events:
        raise RuntimeError("ESPN 没有返回任何赛程")

    output = []
    for row in target_rows:
        best = None
        for event in events:
            competitions = event.get("competitions") or []
            if not competitions:
                continue
            competitors = competitions[0].get("competitors") or []
            home_name = away_name = ""
            for competitor in competitors:
                name = (competitor.get("team") or {}).get("displayName", "")
                if competitor.get("homeAway") == "home":
                    home_name = name
                elif competitor.get("homeAway") == "away":
                    away_name = name
            if not home_name or not away_name:
                continue
            home_score = max(
                _similarity(alias, home_name)
                for alias in _alias_values(row.get("home", ""), aliases)
            )
            away_score = max(
                _similarity(alias, away_name)
                for alias in _alias_values(row.get("away", ""), aliases)
            )
            score = home_score + away_score
            if best is None or score > best[0]:
                odds = _extract_espn_odds(event)
                if odds:
                    best = (score, event.get("name", ""), odds)
        if best and best[0] >= 1.2:
            output.append({
                **row,
                **best[2],
                "source": "espn",
            })
            print(f"ESPN 匹配：{row.get('home')} vs {row.get('away')} -> {best[1]}")
        else:
            print(f"警告：ESPN 未匹配 {row.get('home')} vs {row.get('away')}（相似度 {best[0] if best else 0:.2f}）")
    if not output:
        raise RuntimeError("ESPN 没有匹配到可用赔率")
    return output


def fetch_sporttery_odds(date: str) -> list[dict]:
    """用 httpx 拉取指定日期的竞彩足球胜平负(had)赔率。

    依次尝试多个公开接口；全部失败才抛异常，由 main 回退本地 CSV。
    """
    import httpx  # 延迟导入：未安装 httpx 时也能走本地 CSV 回退

    target = _match_num_date(date)
    target_date = _target_calendar_date(date)
    errors = []
    for name, url, params in SPORTTERY_ENDPOINTS:
        try:
            response = httpx.get(
                url,
                params=params,
                headers=SPORTTERY_HEADERS,
                timeout=20.0,
                follow_redirects=True,
                trust_env=TRUST_ENV,
            )
            response.raise_for_status()
            return _parse_sporttery_payload(response.json(), target_date)
        except Exception as exc:
            errors.append(f"{name}: {exc}")

    raise RuntimeError(
        f"{date}({target} / {target_date}) 所有竞彩接口均失败：" + "；".join(errors)
    )


def write_odds(path, rows):
    """把抓取结果写入 data/odds.csv（覆盖旧内容）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["match_id", "home", "away", "home_win", "draw", "away_win", "source",
                  "single", "match_date", "match_time"]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def process_rows(rows):
    """逐行处理，返回 (有效结果列表, 被跳过行的 match_id 列表)。"""
    results = []
    skipped = []
    for row in rows:
        match_id = row.get("match_id", "<unknown>")
        try:
            odds = tuple(float(row[key]) for key in ODDS_KEYS)
        except (KeyError, TypeError, ValueError):
            print(f"警告：跳过 {match_id}，赔率缺失或无法解析。")
            skipped.append(match_id)
            continue
        outcome = devig(*odds)
        if outcome is None:
            print(f"警告：跳过 {match_id}，赔率无效（存在 ≤ 1 或非有限值）。")
            skipped.append(match_id)
            continue
        probs, overround = outcome
        results.append({
            "match_id": match_id,
            "home": row.get("home", ""),
            "away": row.get("away", ""),
            "match_date": row.get("match_date", ""),
            "match_time": row.get("match_time", ""),
            "single": row.get("single", 1),
            "home_win": odds[0],
            "draw": odds[1],
            "away_win": odds[2],
            **probs,
            "overround": overround,
            "source": row.get("source", "local_csv"),
        })
    return results, skipped


def write_probabilities(path, results):
    """写出结果 CSV，自动创建父目录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "match_id", "home", "away",
        "home_win", "draw", "away_win",
        "home_win_prob", "draw_prob", "away_win_prob",
        "overround", "source", "match_date", "match_time", "single",
        "model_home_prob", "model_draw_prob", "model_away_prob",
        "blend_home_prob", "blend_draw_prob", "blend_away_prob",
        "model_source", "model_edge", "model_edge_abs", "model_edge_key",
        "model_significant", "model_pick", "model_pick_ev", "model_meta",
        "over25_prob", "under25_prob", "total_goals_probabilities",
        "exact_goals_odds", "best_exact_goals", "best_exact_goals_prob",
        "best_exact_goals_odds", "best_exact_goals_ev",
        "over25_odds", "under25_odds", "totals_market_over", "totals_market_under",
        "totals_recommendation", "totals_source",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)


def append_odds_history(results: list[dict]) -> None:
    """原子时间戳快照：每次 pipeline 都追加当前赔率，供 CLV 比对。"""
    now = datetime.now(CN_TZ).isoformat(timespec="seconds")
    existing = []
    if ODDS_HISTORY.is_file():
        with ODDS_HISTORY.open("r", encoding="utf-8-sig", newline="") as fh:
            existing = list(csv.DictReader(fh))
    seen = {(row.get("captured_at"), row.get("match_id")) for row in existing}
    additions = []
    for row in results:
        match_date = str(row.get("match_date") or "")
        match_time = str(row.get("match_time") or "")
        kickoff = f"{match_date}T{match_time}+08:00" if match_date and match_time else ""
        item = {
            "captured_at": now,
            "date": match_date,
            "match_id": row.get("match_id", ""),
            "home": row.get("home", ""),
            "away": row.get("away", ""),
            "kickoff": kickoff,
            "home_win": row.get("home_win", ""),
            "draw": row.get("draw", ""),
            "away_win": row.get("away_win", ""),
            "source": row.get("source", ""),
        }
        if (item["captured_at"], item["match_id"]) not in seen:
            additions.append(item)
    if not additions:
        return
    ODDS_HISTORY.parent.mkdir(parents=True, exist_ok=True)
    with ODDS_HISTORY.open("w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=ODDS_HISTORY_FIELDS, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(existing + additions)
    print(f"已追加赔率历史快照：{len(additions)} 条 -> {ODDS_HISTORY}")


def main():
    parser = argparse.ArgumentParser(description="赔率去水管道")
    parser.add_argument("--date", default="today", help="目标日期：today / YYYY-MM-DD / YYMMDD")
    parser.add_argument(
        "--source",
        choices=("auto", "sporttery", "espn", "local"),
        default="auto",
        help="auto=先 Sporttery 再 ESPN；sporttery=只直连；espn=强制备用源",
    )
    parser.add_argument(
        "--predict",
        action="store_true",
        help="抓取基本面并追加 Dixon-Coles 模型概率（本地运行使用）",
    )
    parser.add_argument(
        "--news",
        action="store_true",
        help="运行赛前新闻 Agent（DuckDuckGo/Google News/ESPN + DeepSeek）",
    )
    args = parser.parse_args()
    print(f"日期：{args.date}；数据源：{args.source}")

    rows = None
    errors = []

    if args.source == "local":
        rows = read_odds(INPUT_CSV)
        for row in rows:
            row.setdefault("source", "local_csv")
        print(f"local：读取 {len(rows)} 场本地赔率")

    if args.source in ("auto", "sporttery"):
        try:
            fetched = fetch_sporttery_odds(args.date)
            write_odds(INPUT_CSV, fetched)
            rows = fetched
            print(f"已从 Sporttery 拉取 {len(rows)} 场真实赔率，写入 {INPUT_CSV}")
        except Exception as exc:
            errors.append(f"Sporttery: {exc}")
            print(f"警告：Sporttery 直连失败：{exc}")

    if rows is None and args.source in ("auto", "espn"):
        try:
            base_rows = read_odds(INPUT_CSV)
            rows = fetch_espn_odds(base_rows, args.date)
            write_odds(INPUT_CSV, rows)
            print(
                f"已使用 ESPN 备用赔率 {len(rows)} 场，并写入 {INPUT_CSV}"
            )
        except Exception as exc:
            errors.append(f"ESPN: {exc}")
            print(f"警告：ESPN 备用源失败：{exc}")

    if rows is None:
        print("错误：所有在线赔率源均失败，回退本地 data/odds.csv。")
        for error in errors:
            print(f"  - {error}")
        rows = read_odds(INPUT_CSV)
        for row in rows:
            row.setdefault("source", "local_csv")

    results, skipped = process_rows(rows)
    source_counts = {}
    for row in results:
        key = row.get("source", "unknown")
        source_counts[key] = source_counts.get(key, 0) + 1
    print(f"读取 {len(rows)} 行，处理 {len(results)} 行，跳过 {len(skipped)} 行。")
    print(f"赔率来源：{source_counts}")
    write_probabilities(OUTPUT_CSV, results)
    print(f"已写出：{OUTPUT_CSV}")

    if args.predict:
        try:
            from fetch_fundamentals import build_fundamentals
            from predictor import attach_predictions

            fundamentals = build_fundamentals(rows)
            results = attach_predictions(results, fundamentals)
            try:
                from totals import attach_totals
            except ModuleNotFoundError:
                from engine.totals import attach_totals
            results = attach_totals(results, fundamentals, _target_calendar_date(args.date))
            try:
                from ml_model import apply_ml_predictions
            except ModuleNotFoundError:
                from engine.ml_model import apply_ml_predictions
            results = apply_ml_predictions(results, fundamentals)
            write_probabilities(OUTPUT_CSV, results)
            model_count = sum(1 for row in results if row.get("model_source"))
            print(f"预测模型已接入：{model_count}/{len(results)} 场")
        except Exception as exc:
            print(f"警告：预测模型接入失败，保留市场概率：{exc}")

    if args.news:
        try:
            subprocess.run(
                [sys.executable, str(PROJECT_ROOT / "engine" / "news_agent.py"),
                 "--input", str(INPUT_CSV)],
                cwd=PROJECT_ROOT, check=False,
            )
        except Exception as exc:
            print(f"警告：新闻 Agent 失败，不影响赔率：{exc}")

    append_odds_history(results)

    pipeline_meta = dict(LAST_WINDOW_META) or {
        "target_date": _target_calendar_date(args.date),
        "fixture_count": len(rows),
        "match_count": len(results),
        "unpriced_count": 0,
        "unpriced_ids": [],
    }
    pipeline_meta["source_counts"] = source_counts
    pipeline_meta["generated_at"] = datetime.now(CN_TZ).isoformat(timespec="seconds")
    PIPELINE_META.parent.mkdir(parents=True, exist_ok=True)
    with open(PIPELINE_META, "w", encoding="utf-8") as fh:
        json.dump(pipeline_meta, fh, ensure_ascii=False, indent=2)
        fh.write("\n")
    print(f"已写出：{PIPELINE_META}")


if __name__ == "__main__":
    main()
