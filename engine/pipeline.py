"""赔率去水管道：优先拉取 Sporttery 真实赔率，回退本地 CSV，去水后输出。"""

import argparse
import csv
import math
from datetime import datetime
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parent.parent
INPUT_CSV = PROJECT_ROOT / "data" / "odds.csv"
OUTPUT_CSV = PROJECT_ROOT / "output" / "probabilities.csv"

ODDS_KEYS = ("home_win", "draw", "away_win")

# SportteryAPI (Johnserf-Seed/SportteryAPI) 使用的上游公开接口。
# had = 胜平负，h/d/a 分别为主胜/平/客胜。
SPORTTERY_URL = "https://webapi.sporttery.cn/gateway/jc/football/getMatchCalculatorV1.qry"
SPORTTERY_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 16_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/16.0 Mobile/15E148 Safari/604.1"
    ),
    "Referer": "https://m.sporttery.cn/",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9",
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
        return datetime.now().strftime("%y%m%d")
    if len(value) == 6 and value.isdigit():
        return value
    try:
        return datetime.strptime(value, "%Y-%m-%d").strftime("%y%m%d")
    except ValueError:
        return value


def fetch_sporttery_odds(date: str) -> list[dict]:
    """用 httpx 拉取指定日期的竞彩足球胜平负(had)赔率。

    返回可直接交给 process_rows 的 list[dict]；任何失败都抛异常，由 main 回退本地 CSV。
    """
    import httpx  # 延迟导入：未安装 httpx 时也能走本地 CSV 回退

    target = _match_num_date(date)
    response = httpx.get(
        SPORTTERY_URL,
        params={"poolCode": "had", "channel": "c"},
        headers=SPORTTERY_HEADERS,
        timeout=20.0,
        follow_redirects=True,
    )
    response.raise_for_status()
    payload = response.json()
    if not payload.get("success"):
        raise RuntimeError(f"上游返回失败：{payload.get('errorMessage', '未知错误')}")

    groups = payload.get("value", {}).get("matchInfoList") or []
    rows = []
    for group in groups:
        if str(group.get("matchNumDate", "")) != target:
            continue
        for match in group.get("subMatchList") or []:
            had = match.get("had") or {}
            try:
                home_win = float(had["h"])
                draw = float(had["d"])
                away_win = float(had["a"])
            except (KeyError, TypeError, ValueError):
                continue  # 未开出胜平负玩法或赔率无效
            rows.append({
                "match_id": str(match.get("matchId") or match.get("matchNumStr") or ""),
                "home": match.get("homeTeamAbbName") or match.get("homeTeamAllName") or "",
                "away": match.get("awayTeamAbbName") or match.get("awayTeamAllName") or "",
                "home_win": home_win,
                "draw": draw,
                "away_win": away_win,
            })
    if not rows:
        raise RuntimeError(f"{date}({target}) 没有可用的胜平负赔率")
    return rows


def write_odds(path, rows):
    """把抓取结果写入 data/odds.csv（覆盖旧内容）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = ["match_id", "home", "away", "home_win", "draw", "away_win"]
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
            "home_win": odds[0],
            "draw": odds[1],
            "away_win": odds[2],
            **probs,
            "overround": overround,
        })
    return results, skipped


def write_probabilities(path, results):
    """写出结果 CSV，自动创建父目录。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "match_id", "home", "away",
        "home_win", "draw", "away_win",
        "home_win_prob", "draw_prob", "away_win_prob",
        "overround",
    ]
    with open(path, "w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(results)


def main():
    parser = argparse.ArgumentParser(description="赔率去水管道")
    parser.add_argument("--date", default="today", help="目标日期：today / YYYY-MM-DD / YYMMDD")
    args = parser.parse_args()
    print(f"日期：{args.date}")
    try:
        fetched = fetch_sporttery_odds(args.date)
        write_odds(INPUT_CSV, fetched)
        rows = fetched
        print(f"已从 Sporttery 拉取 {len(rows)} 场真实赔率，写入 {INPUT_CSV}")
    except Exception as exc:
        print(f"警告：拉取 Sporttery 赔率失败（{exc}），回退读取本地 {INPUT_CSV}")
        rows = read_odds(INPUT_CSV)
    results, skipped = process_rows(rows)
    print(f"读取 {len(rows)} 行，处理 {len(results)} 行，跳过 {len(skipped)} 行。")
    write_probabilities(OUTPUT_CSV, results)
    print(f"已写出：{OUTPUT_CSV}")


if __name__ == "__main__":
    main()
