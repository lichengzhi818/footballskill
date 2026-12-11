"""把 output/probabilities.csv 转成 list[dict]，写入 web/public/data/today.json，
并将当天数据备份到 web/public/data/history/YYYY-MM-DD.json。

同时维护两个元数据文件（供网页展示数据新鲜度与可用日期）：
- web/public/data/meta.json           当日数据生成时间、场次、平均返还率/水位
- web/public/data/history/index.json  历史日期索引（日期、生成时间、场次）

纯本地文件操作，不依赖数据库、不发起网络请求。
"""

import argparse
import csv
import json
import math
import os
import statistics
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(Path(__file__).resolve().parent))
from kelly import ev, kelly_fraction  # noqa: E402
from predictor import adjust_for_news  # noqa: E402


def _env_path(name: str, default: Path) -> Path:
    value = os.environ.get(name)
    return Path(value) if value else default


DATA_DIR = _env_path("EXPORT_DATA_DIR", PROJECT_ROOT / "web" / "public" / "data")
INPUT_CSV = _env_path("EXPORT_INPUT_CSV", PROJECT_ROOT / "output" / "probabilities.csv")
OUTPUT_JSON = DATA_DIR / "today.json"
META_JSON = DATA_DIR / "meta.json"
HISTORY_DIR = DATA_DIR / "history"
HISTORY_INDEX = HISTORY_DIR / "index.json"
PIPELINE_META = _env_path("EXPORT_PIPELINE_META", PROJECT_ROOT / "data" / "pipeline_meta.json")
CLV_JSON = _env_path("EXPORT_CLV_JSON", DATA_DIR / "clv_signals.json")
NEWS_JSON = DATA_DIR / "news_signals.json"
CN_TZ = timezone(timedelta(hours=8))

DEFAULT_NARRATIVE = (
    "自动导出：基于竞彩赔率去水计算的概率，仅供数据展示，不构成投注建议。"
)

# (输出 key, 赔率列, 概率列)
OUTCOMES = (
    ("home", "home_win", "home_win_prob"),
    ("draw", "draw", "draw_prob"),
    ("away", "away_win", "away_win_prob"),
)


def read_rows(path: Path | None = None) -> list[dict]:
    """读取去水结果 CSV，返回 list[dict]。"""
    path = path or INPUT_CSV
    with open(path, newline="", encoding="utf-8-sig") as fh:
        return list(csv.DictReader(fh))


def _round6(value: float) -> float:
    """统一保留 6 位小数，避免 JSON 中出现一长串浮点误差。"""
    return round(value, 6)


def _iso_now() -> str:
    """北京时间 ISO 时间戳（精确到秒）。"""
    return datetime.now(CN_TZ).isoformat(timespec="seconds")


def _outcome_probabilities(row: dict, prefix: str) -> dict | None:
    keys = ("home", "draw", "away")
    values = {}
    for key in keys:
        raw = row.get(f"{prefix}_{key}_prob")
        if raw in (None, ""):
            return None
        try:
            values[key] = float(raw)
        except (TypeError, ValueError):
            return None
    total = sum(values.values())
    if total <= 0 or not all(math.isfinite(value) for value in values.values()):
        return None
    return {key: value / total for key, value in values.items()}


def row_to_analysis(row: dict, news: dict | None = None) -> dict:
    """把一行 CSV 转成与 api/models.py AnalysisResponse 对齐的 dict。

    EV 与 kelly_stake 使用 engine/kelly.py 的纯函数计算，与管道同源。
    overround / payout_rate 用于诚实展示市场水位：乘法去水后三项 EV 恒等于
    payout_rate - 1，因此网页不应把 EV 当作"优势"信号。
    """
    required = (
        "match_id", "home_win", "draw", "away_win",
        "home_win_prob", "draw_prob", "away_win_prob",
    )
    missing = [key for key in required if row.get(key) in (None, "")]
    if missing:
        raise ValueError(f"probabilities.csv 缺少字段：{', '.join(missing)}")

    match_id = str(row["match_id"])
    try:
        market_odds = {
            key: float(row[odd_col]) for key, odd_col, _ in OUTCOMES
        }
        probabilities = {
            key: float(row[prob_col]) for key, _, prob_col in OUTCOMES
        }
    except (TypeError, ValueError) as exc:
        raise ValueError(f"match_id={match_id} 的数值字段无法解析：{exc}") from exc

    for label, values in (("赔率", market_odds), ("概率", probabilities)):
        bad = [key for key, value in values.items() if not math.isfinite(value)]
        if bad:
            raise ValueError(f"match_id={match_id} 的{label}含非有限值：{bad}")

    overround = None
    raw_overround = row.get("overround")
    if raw_overround not in (None, ""):
        try:
            overround = float(raw_overround)
        except (TypeError, ValueError) as exc:
            raise ValueError(
                f"match_id={match_id} 的 overround 无法解析：{raw_overround}"
            ) from exc
        if not math.isfinite(overround) or overround <= -1:
            raise ValueError(f"match_id={match_id} 的 overround 非法：{overround}")

    ev_values = {k: ev(probabilities[k], market_odds[k]) for k in probabilities}
    kelly_values = {
        k: kelly_fraction(probabilities[k], market_odds[k]) for k in probabilities
    }

    model_probabilities = _outcome_probabilities(row, "model")
    blended_probabilities = _outcome_probabilities(row, "blend")
    model_meta = None
    if row.get("model_meta"):
        try:
            model_meta = json.loads(row["model_meta"])
        except (TypeError, json.JSONDecodeError):
            model_meta = None
    model_edge = float(row["model_edge"]) if row.get("model_edge") not in (None, "") else None
    model_pick = row.get("model_pick") or None
    model_source = row.get("model_source") or None
    model_significant = str(row.get("model_significant") or "") == "1"
    form_meta = (model_meta or {}).get("form") if isinstance(model_meta, dict) else None

    # 乘法去水：Σ(1/o) = 1 + overround，返还率 = 1 / Σ(1/o)。
    payout_rate = 1.0 / (1.0 + overround) if overround is not None else 1.0 + ev_values["home"]
    if not math.isfinite(payout_rate):
        raise ValueError(f"match_id={match_id} 的 payout_rate 非有限值")

    news_item = (news or {}).get(match_id) if isinstance(news, dict) else None
    news_adjusted = None
    if (
        isinstance(news_item, dict)
        and news_item.get("source") == "deepseek"
        and isinstance(news_item.get("home"), dict)
        and isinstance(news_item.get("away"), dict)
    ):
        base_for_news = blended_probabilities or model_probabilities or probabilities
        news_adjusted = adjust_for_news(
            base_for_news, news_item["home"], news_item["away"],
            confidence=float(news_item.get("confidence", 1.0)),
        )

    return {
        "match_id": match_id,
        "home_team": row.get("home") or f"主队-{match_id}",
        "away_team": row.get("away") or f"客队-{match_id}",
        "probabilities": {k: _round6(v) for k, v in probabilities.items()},
        "market_odds": {k: _round6(v) for k, v in market_odds.items()},
        "ev": {k: _round6(v) for k, v in ev_values.items()},
        "kelly_stake": {k: _round6(v) for k, v in kelly_values.items()},
        "overround": _round6(overround) if overround is not None else None,
        "payout_rate": _round6(payout_rate),
        "market_source": row.get("source") or "sporttery",
        "single": int(row.get("single") or 0),
        "single_supported": str(row.get("single", "1")) not in {"0", "False", "false", ""},
        "confidence": "高" if model_significant else "中",
        "key_factors": (
            ["Dixon-Coles 基本面模型", "市场去水融合 60/40"]
            if model_source else ["赔率乘法去水概率"]
        ),
        "risk_flags": [],
        "narrative": DEFAULT_NARRATIVE,
        "narrative_source": "auto",
        "model_probabilities": model_probabilities,
        "blended_probabilities": blended_probabilities,
        "model_source": model_source,
        "model_edge": model_edge,
        "model_pick": model_pick,
        "model_meta": model_meta,
        "home_form": (form_meta or {}).get("home_last5"),
        "away_form": (form_meta or {}).get("away_last5"),
        "home_venue_form": (form_meta or {}).get("home_venue_last5"),
        "away_venue_form": (form_meta or {}).get("away_venue_last5"),
        "home_form_factor": (form_meta or {}).get("home_factor"),
        "away_form_factor": (form_meta or {}).get("away_factor"),
        "totals_probabilities": {
            "over25": float(row.get("over25_prob") or 0),
            "under25": float(row.get("under25_prob") or 0),
        } if row.get("over25_prob") not in (None, "") else None,
        "total_goals_probabilities": (
            json.loads(row["total_goals_probabilities"])
            if row.get("total_goals_probabilities") else None
        ),
        "exact_goals_odds": (
            json.loads(row["exact_goals_odds"])
            if row.get("exact_goals_odds") else None
        ),
        "best_exact_goals": row.get("best_exact_goals") or None,
        "best_exact_goals_prob": float(row.get("best_exact_goals_prob") or 0),
        "best_exact_goals_odds": float(row.get("best_exact_goals_odds") or 0),
        "best_exact_goals_ev": float(row.get("best_exact_goals_ev") or 0),
        "totals_odds": {
            "over25": float(row.get("over25_odds") or 0),
            "under25": float(row.get("under25_odds") or 0),
        } if row.get("over25_odds") not in (None, "") else None,
        "totals_market_probabilities": {
            "over25": float(row.get("totals_market_over") or 0),
            "under25": float(row.get("totals_market_under") or 0),
        } if row.get("totals_market_over") not in (None, "") else None,
        "totals_recommendation": row.get("totals_recommendation") or "",
        "totals_source": row.get("totals_source") or "",
        "clv_signal": None,
        "news_adjusted_probabilities": news_adjusted,
        "news_applied": news_adjusted is not None,
        "news_signal": news_item if news_adjusted else None,
    }


def _merge_previous(record: dict, previous: dict | None) -> dict:
    """CSV 缺列时保留纯模型字段；依赖市场赔率的字段只在赔率未变时回退。"""
    if not previous:
        return record

    def same_market() -> bool:
        old = previous.get("market_odds") or {}
        new = record.get("market_odds") or {}
        if set(old) != set(new):
            return False
        return all(abs(float(old[key]) - float(new[key])) < 1e-9 for key in new)

    market_unchanged = same_market()
    pure_scalars = (
        "model_source", "model_meta",
        "home_form", "away_form", "home_venue_form", "away_venue_form",
        "home_form_factor", "away_form_factor",
        "best_exact_goals", "best_exact_goals_prob",
    )
    market_scalars = (
        "model_edge", "model_pick",
        "best_exact_goals_odds", "best_exact_goals_ev",
        "totals_recommendation", "totals_source",
    )
    for key in pure_scalars:
        if record.get(key) in (None, "", 0, 0.0) and previous.get(key) not in (None, "", 0, 0.0):
            record[key] = previous[key]
    if market_unchanged:
        for key in market_scalars:
            if record.get(key) in (None, "", 0, 0.0) and previous.get(key) not in (None, "", 0, 0.0):
                record[key] = previous[key]

    pure_dicts = ("model_probabilities", "total_goals_probabilities")
    market_dicts = ("blended_probabilities", "exact_goals_odds")
    for key in pure_dicts:
        if not record.get(key) and previous.get(key):
            record[key] = previous[key]
    if market_unchanged:
        for key in market_dicts:
            if not record.get(key) and previous.get(key):
                record[key] = previous[key]

    totals = record.get("totals_probabilities") or {}
    if float(totals.get("over25") or 0) <= 0:
        if previous.get("totals_probabilities"):
            record["totals_probabilities"] = previous["totals_probabilities"]

    if market_unchanged:
        if not (record.get("totals_odds") or {}).get("over25"):
            if previous.get("totals_odds"):
                record["totals_odds"] = previous["totals_odds"]
        if not (record.get("totals_market_probabilities") or {}).get("over25"):
            if previous.get("totals_market_probabilities"):
                record["totals_market_probabilities"] = previous["totals_market_probabilities"]

    meta = record.get("model_meta")
    old_meta = previous.get("model_meta")
    if isinstance(meta, dict) and isinstance(old_meta, dict) and "form" not in meta and old_meta.get("form"):
        meta["form"] = old_meta["form"]
        record["model_meta"] = meta
    return record


def build_meta(
    records: list[dict],
    generated_at: str | None = None,
    match_date: str | None = None,
) -> dict:
    """当日数据元信息：场次、生成时间、比赛日期、来源分布、平均返还率/水位。"""
    payout_rates = [
        r["payout_rate"] for r in records if r.get("payout_rate") is not None
    ]
    overrounds = [
        r["overround"] for r in records if r.get("overround") is not None
    ]
    sources: dict[str, int] = {}
    for record in records:
        source = str(record.get("market_source") or "unknown")
        sources[source] = sources.get(source, 0) + 1
    pipeline_meta = {}
    if PIPELINE_META.is_file():
        try:
            pipeline_meta = json.loads(PIPELINE_META.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pipeline_meta = {}
    return {
        "generated_at": generated_at or _iso_now(),
        "match_date": match_date or datetime.now(CN_TZ).date().isoformat(),
        "match_count": len(records),
        "fixture_count": pipeline_meta.get("fixture_count", len(records)),
        "unpriced_count": pipeline_meta.get("unpriced_count", 0),
        "unpriced_ids": pipeline_meta.get("unpriced_ids", []),
        "source_counts": sources,
        "avg_payout_rate": _round6(statistics.fmean(payout_rates))
        if payout_rates else None,
        "avg_overround": _round6(statistics.fmean(overrounds))
        if overrounds else None,
        "timezone": "Asia/Shanghai",
    }


def _write_json(records: object, path: Path) -> None:
    """统一写出 JSON：UTF-8，ensure_ascii=False，indent=2，末尾换行。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(records, f, ensure_ascii=False, indent=2)
        f.write("\n")


def backup_history(
    records: list[dict], day: date | None = None, history_dir: Path = HISTORY_DIR
) -> Path:
    """把当天数据备份到 history/YYYY-MM-DD.json，返回备份文件路径。"""
    if day is None:
        day = datetime.now(CN_TZ).date()
    path = history_dir / f"{day.isoformat()}.json"
    _write_json(records, path)
    print(f"已备份：{path}（{len(records)} 场）")
    return path


def _read_history_entries(path: Path) -> list[dict]:
    """容错读取历史索引，返回规范化后的条目列表。"""
    if not path.is_file():
        return []
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []

    raw = data.get("dates") if isinstance(data, dict) else data
    if not isinstance(raw, list):
        return []

    entries: list[dict] = []
    for item in raw:
        if isinstance(item, str) and item:
            entries.append({"date": item})
        elif isinstance(item, dict) and item.get("date"):
            entries.append({
                "date": str(item["date"]),
                "generated_at": item.get("generated_at"),
                "match_count": item.get("match_count"),
            })
    return entries


def update_history_index(
    day: date,
    generated_at: str,
    match_count: int,
    history_dir: Path = HISTORY_DIR,
) -> Path:
    """更新 history/index.json：按日期倒序记录可用历史数据。"""
    path = history_dir / "index.json"
    entries = [
        entry for entry in _read_history_entries(path)
        if entry["date"] != day.isoformat()
    ]
    entries.append({
        "date": day.isoformat(),
        "generated_at": generated_at,
        "match_count": match_count,
    })
    entries.sort(key=lambda item: item["date"], reverse=True)
    _write_json({"updated_at": generated_at, "dates": entries}, path)
    print(f"已更新索引：{path}（{len(entries)} 天）")
    return path


def write_meta(
    records: list[dict],
    path: Path = META_JSON,
    generated_at: str | None = None,
    match_date: str | None = None,
) -> Path:
    """写出当日元信息文件。"""
    meta = build_meta(records, generated_at=generated_at, match_date=match_date)
    _write_json(meta, path)
    print(f"已写出：{path}（生成于 {meta['generated_at']}，比赛日 {meta['match_date']}）")
    return path


def _load_news() -> dict:
    if not NEWS_JSON.is_file():
        return {}
    try:
        payload = json.loads(NEWS_JSON.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload.get("matches", payload) if isinstance(payload, dict) else {}


def export(
    path: Path = OUTPUT_JSON,
    history_dir: Path = HISTORY_DIR,
    day: date | None = None,
) -> list[dict]:
    """写出 today.json、历史备份、meta.json 与历史索引，返回记录列表。"""
    news = _load_news()
    previous = {}
    if path.is_file():
        try:
            for item in json.loads(path.read_text(encoding="utf-8")):
                if isinstance(item, dict) and item.get("match_id"):
                    previous[str(item["match_id"])] = item
        except (OSError, json.JSONDecodeError, TypeError):
            previous = {}
    records = [
        _merge_previous(row_to_analysis(row, news=news), previous.get(str(row.get("match_id"))))
        for row in read_rows()
    ]
    match_ids = [record["match_id"] for record in records]
    if len(match_ids) != len(set(match_ids)):
        raise ValueError("probabilities.csv 中提取到重复的 match_id")

    now = datetime.now(CN_TZ)
    backup_day = day or now.date()
    generated_at = now.isoformat(timespec="seconds")
    for record in records:
        record["match_date"] = backup_day.isoformat()

    clv_map = {}
    if CLV_JSON.is_file():
        try:
            payload = json.loads(CLV_JSON.read_text(encoding="utf-8"))
            for signal in payload.get("signals", []):
                clv_map[str(signal.get("match_id"))] = signal
            for outflow in payload.get("outflows", []):
                clv_map.setdefault(str(outflow.get("match_id")), outflow)
        except (OSError, json.JSONDecodeError, TypeError):
            clv_map = {}
    for record in records:
        record["clv_signal"] = clv_map.get(str(record["match_id"]))

    _write_json(records, path)
    print(f"已写出：{path}（{len(records)} 场）")
    backup_history(records, day=backup_day, history_dir=history_dir)
    write_meta(
        records,
        path=path.parent / "meta.json",
        generated_at=generated_at,
        match_date=backup_day.isoformat(),
    )
    update_history_index(
        backup_day, generated_at, len(records), history_dir=history_dir
    )
    return records


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="导出今日数据、历史备份与元数据")
    parser.add_argument(
        "--date",
        help="备份日期 YYYY-MM-DD（默认北京时间当天）",
    )
    args = parser.parse_args()
    backup_day = date.fromisoformat(args.date) if args.date else None
    export(day=backup_day)
