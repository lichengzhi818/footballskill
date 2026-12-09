"""把当前数据内联进 index.html，生成可双击打开的单文件看板。

用法：
    python engine/standalone.py

输出：football-dashboard.html
- 页面样式、脚本与今日/历史 JSON 全部内联，file:// 下也能直接打开；
- 普通 web/public/index.html 保持动态读取，不受影响。
"""

from __future__ import annotations

import json
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "web" / "public" / "data"
INDEX_HTML = PROJECT_ROOT / "web" / "public" / "index.html"
OUTPUT_HTML = PROJECT_ROOT / "football-dashboard.html"
MAIN_SCRIPT_MARKER = "  <script>\n    (function () {"


def _read_json(path: Path, default):
    if not path.is_file():
        return default
    with path.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def build_payload() -> dict:
    """收集页面会用到的全部 JSON，键名与浏览器 fetch 的相对路径一致。"""
    today = _read_json(DATA_DIR / "today.json", [])
    if not isinstance(today, list) or not today:
        raise SystemExit("today.json 不存在或为空，请先运行 engine/export.py")

    meta = _read_json(DATA_DIR / "meta.json", {})
    index = _read_json(DATA_DIR / "history" / "index.json", {"dates": []})
    if not isinstance(index, dict) or not isinstance(index.get("dates"), list):
        index = {"dates": []}

    today_date = str(meta.get("generated_at", ""))[:10]
    if not today_date:
        for item in index["dates"]:
            if isinstance(item, dict) and item.get("date"):
                today_date = str(item["date"])[:10]
                break

    dates = [
        item for item in index["dates"]
        if isinstance(item, dict) and item.get("date")
    ]
    if today_date and today_date not in {item["date"] for item in dates}:
        dates.insert(0, {
            "date": today_date,
            "generated_at": meta.get("generated_at"),
            "match_count": len(today),
        })
    index = {"updated_at": meta.get("generated_at"), "dates": dates}

    payload = {
        "data/today.json": today,
        "data/meta.json": meta,
        "data/history/index.json": index,
        "data/signals.json": _read_json(DATA_DIR / "signals.json", {"matches": {}}),
    }
    for item in dates:
        day = item["date"]
        key = f"data/history/{day}.json"
        path = DATA_DIR / "history" / f"{day}.json"
        payload[key] = _read_json(path, today if day == today_date else [])
    return payload


def build() -> Path:
    html = INDEX_HTML.read_text(encoding="utf-8")
    if MAIN_SCRIPT_MARKER not in html:
        raise SystemExit("index.html 结构已变化，找不到主脚本插入点")

    payload = build_payload()
    raw = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    # 防止数据中的 </script> 提前结束脚本块；JSON 允许 \/ 转义。
    raw = raw.replace("</", "<\\/")
    block = (
        '  <script id="embedded-data" type="application/json">'
        + raw
        + "</script>\n\n"
    )
    html = html.replace(MAIN_SCRIPT_MARKER, block + MAIN_SCRIPT_MARKER, 1)
    OUTPUT_HTML.write_text(html, encoding="utf-8")

    dates = [item["date"] for item in payload["data/history/index.json"]["dates"]]
    print(f"已生成：{OUTPUT_HTML}")
    print(f"内联比赛：{len(payload['data/today.json'])} 场；日期：{', '.join(dates)}")
    print(f"文件大小：{OUTPUT_HTML.stat().st_size / 1024:.1f} KB")
    return OUTPUT_HTML


if __name__ == "__main__":
    build()
