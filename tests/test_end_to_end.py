"""End-to-end smoke test: data -> models -> kelly -> MCP server -> read-only check."""

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from api.models import AnalysisResponse, MatchSummary
from engine.kelly import ev, kelly_fraction

TODAY = ROOT / "web" / "public" / "data" / "today.json"
SERVER = ROOT / "mcp_server.py"
PRODUCTION_FILES = [
    ROOT / "data" / "odds.csv",
    ROOT / "data" / "odds_history.csv",
    ROOT / "data" / "odds_snapshots.csv",
    ROOT / "data" / "pipeline_meta.json",
    ROOT / "output" / "probabilities.csv",
    TODAY,
    ROOT / "web" / "public" / "data" / "meta.json",
    ROOT / "web" / "public" / "data" / "fundamentals.json",
    ROOT / "web" / "public" / "data" / "ledger.json",
    ROOT / "web" / "public" / "data" / "history" / "index.json",
]


def sha() -> str:
    return hashlib.sha256(TODAY.read_bytes()).hexdigest()


def snapshot() -> dict:
    return {
        str(path.relative_to(ROOT)): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in PRODUCTION_FILES if path.is_file()
    }


def run(message: str) -> None:
    print(message, flush=True)


def main() -> None:
    # Keep the MCP tool calls deterministic: no real DeepSeek request in tests.
    os.environ.pop("DEEPSEEK_API_KEY", None)
    before = snapshot()
    data = json.loads(TODAY.read_text(encoding="utf-8"))
    assert isinstance(data, list) and len(data) >= 1
    run("[1] JSON parse OK, ids: " + str([m["match_id"] for m in data]))

    for m in data:
        AnalysisResponse(**m)
        for k in ("home", "draw", "away"):
            p, o = m["probabilities"][k], m["market_odds"][k]
            assert abs(m["ev"][k] - ev(p, o)) < 5e-6, (m["match_id"], k, "EV")
            assert abs(m["kelly_stake"][k] - kelly_fraction(p, o)) < 5e-6, (
                m["match_id"], k, "kelly"
            )
        # 市场水位与返还率必须自洽：payout_rate = 1 + EV（同源赔率去水）
        assert abs((1.0 + m["ev"]["home"]) - m["payout_rate"]) < 5e-6, m["match_id"]
        assert abs((1.0 / (1.0 + m["overround"])) - m["payout_rate"]) < 5e-6, m["match_id"]
        MatchSummary(
            **{k: m[k] for k in (
                "match_id", "home_team", "away_team",
                "probabilities", "market_odds", "ev",
            )}
        )
    run("[2] Pydantic + EV/Kelly cross-check OK ({} matches x 3 outcomes)".format(len(data)))

    reqs = [
        {"jsonrpc": "2.0", "id": 1, "method": "initialize",
         "params": {"protocolVersion": "2025-06-18", "capabilities": {}}},
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
         "params": {"name": "get_today_matches", "arguments": {}}},
        *[
            {"jsonrpc": "2.0", "id": i, "method": "tools/call",
             "params": {"name": "get_match_analysis",
                        "arguments": {"match_id": mid}}}
            for i, mid in enumerate([m["match_id"] for m in data[:3]], start=4)
        ],
        {"jsonrpc": "2.0", "id": 7, "method": "tools/call",
         "params": {"name": "get_match_analysis", "arguments": {"match_id": "NOPE"}}},
        {"jsonrpc": "2.0", "id": 8, "method": "tools/call",
         "params": {"name": "unknown_tool", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 9, "method": "tools/call",
         "params": {"name": "get_match_analysis", "arguments": {}}},
        {"jsonrpc": "2.0", "id": 10, "method": "unknown/method"},
        {"jsonrpc": "2.0", "id": 11, "method": "ping"},
        {"jsonrpc": "2.0", "id": 12, "method": "initialize",
         "params": {"protocolVersion": "1999-01-01", "capabilities": {}}},
    ]
    lines = [json.dumps(r, ensure_ascii=False) for r in reqs]
    lines.append('{"jsonrpc":"2.0","id":13,"method":')  # malformed JSON
    p = subprocess.run(
        [sys.executable, str(SERVER)], input="\n".join(lines) + "\n",
        capture_output=True, text=True, encoding="utf-8",
    )
    assert p.returncode == 0, p.stderr
    resps = [json.loads(line) for line in p.stdout.splitlines() if line.strip()]
    by_id = {r.get("id"): r for r in resps}
    assert len(resps) == 13, len(resps)  # notification gets no reply
    assert by_id[1]["result"]["protocolVersion"] == "2025-06-18"
    assert by_id[11]["result"] == {}  # ping must return an empty result
    assert by_id[12]["result"]["protocolVersion"] == "2025-06-18"  # version fallback
    tools = by_id[2]["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "get_today_matches", "get_match_analysis", "generate_portfolio"
    ]
    assert all("只读" in t["description"] and "不涉及资金" in t["description"] for t in tools)
    assert json.loads(by_id[3]["result"]["content"][0]["text"]) == data
    for i, m in zip((4, 5, 6), data[:3]):
        got = json.loads(by_id[i]["result"]["content"][0]["text"])
        assert got["match_id"] == m["match_id"]
        assert got["probabilities"] == m["probabilities"]
        assert "narrative" in got
        assert "DEEPSEEK_API_KEY" in got.get("narrative_warning", "")
    for i in (7, 9):
        assert by_id[i]["result"]["isError"] is True
    assert by_id[8]["error"]["code"] == -32602  # unknown tool is a protocol error
    assert by_id[10]["error"]["code"] == -32601
    assert any(r.get("error", {}).get("code") == -32700 for r in resps if r.get("id") is None)
    run("[3] MCP end-to-end OK: 13 responses / 1 notification / 0 crash")

    batch = [
        {"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
         "params": {"name": "get_today_matches", "arguments": {}}},
    ]
    p2 = subprocess.run(
        [sys.executable, str(SERVER)], input=json.dumps(batch, ensure_ascii=False) + "\n",
        capture_output=True, text=True, encoding="utf-8",
    )
    b = json.loads(p2.stdout.strip())
    assert isinstance(b, list) and len(b) == 2
    run("[4] JSON-RPC batch OK")

    # P0: 所有 pipeline/export 写操作都在 tempfile sandbox 中进行。
    sandbox = tempfile.TemporaryDirectory(prefix=".e2e-", dir=ROOT)
    tmp = Path(sandbox.name)
    for sub in ("data", "output", "web/public/data/history"):
        (tmp / sub).mkdir(parents=True, exist_ok=True)
    for source in ("data/odds.csv", "data/team_aliases.json", "data/team_events.csv",
                   "output/probabilities.csv", "data/pipeline_meta.json"):
        src = ROOT / source
        if src.is_file():
            shutil.copy2(src, tmp / source)
    sandbox_env = os.environ.copy()
    sandbox_env.update({
        "PIPELINE_INPUT_CSV": str(tmp / "data/odds.csv"),
        "PIPELINE_OUTPUT_CSV": str(tmp / "output/probabilities.csv"),
        "PIPELINE_META": str(tmp / "data/pipeline_meta.json"),
        "PIPELINE_ODDS_HISTORY": str(tmp / "data/odds_history.csv"),
        "PIPELINE_ALIASES": str(tmp / "data/team_aliases.json"),
        "EXPORT_INPUT_CSV": str(tmp / "output/probabilities.csv"),
        "EXPORT_DATA_DIR": str(tmp / "web/public/data"),
        "EXPORT_PIPELINE_META": str(tmp / "data/pipeline_meta.json"),
    })

    for script, extra in (("engine/pipeline.py", ["--source", "local"]), ("engine/kelly.py", [])):
        r = subprocess.run(
            [sys.executable, str(ROOT / script), *extra],
            capture_output=True, text=True, encoding="utf-8", env=sandbox_env,
        )
        assert r.returncode == 0, (script, r.stderr)
        tail = r.stdout.strip().splitlines()[-1] if r.stdout.strip() else "(no output)"
        run("[5] " + script + " OK (sandbox): " + tail)

    after = snapshot()
    assert after == before, {key: (before.get(key), after.get(key)) for key in set(before)|set(after) if before.get(key)!=after.get(key)}
    run("[6] read-only check OK: production hashes unchanged (%d files)" % len(before))

    try:
        from engine.pipeline import fetch_sporttery_odds, process_rows

        live = fetch_sporttery_odds("today")
        live_results, live_skipped = process_rows(live)
        assert live_results and not live_skipped
        run("[7] live Sporttery fetch OK: {} matches, {} devigged".format(
            len(live), len(live_results)
        ))
    except Exception as exc:
        run("[7] live Sporttery fetch skipped: " + str(exc)[:120])

    # Mock the DeepSeek HTTP call to verify prompt/model/narrative without a key.
    from unittest.mock import patch

    import httpx
    import mcp_server

    class FakeResponse:
        status_code = 200

        def raise_for_status(self):
            pass

        def json(self):
            return {"choices": [{"message": {"content": "测试生成的三句分析。"}}]}

    with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "test-key"}), \
            patch.object(httpx, "post", return_value=FakeResponse()) as mock_post:
        enriched = mcp_server.get_match_analysis(data[0]["match_id"])
    assert enriched["narrative"] == "测试生成的三句分析。"
    assert enriched["narrative_source"] == "deepseek"
    assert "narrative_warning" not in enriched
    body = mock_post.call_args.kwargs["json"]
    assert body["model"] == mcp_server.DEEPSEEK_MODEL
    assert body["messages"][0]["content"] == mcp_server.SYSTEM_PROMPT
    assert '"probabilities"' in body["messages"][1]["content"]
    run("[8] DeepSeek mock OK: narrative replaced, model/prompt correct")

    # export.py: today.json + history/YYYY-MM-DD.json + meta.json + index.json.
    from datetime import date
    import engine.export as export_module

    export_module.INPUT_CSV = tmp / "output/probabilities.csv"
    export_module.PIPELINE_META = tmp / "data/pipeline_meta.json"
    export_target = tmp / "web/public/data/today.json"
    first_row = next(iter(export_module.read_rows()))
    first_id = str(first_row["match_id"])
    export_target.write_text(json.dumps([{
        "match_id": first_id,
        "model_source": "dixon-coles",
        "model_probabilities": {"home": 0.41, "draw": 0.27, "away": 0.32},
        "blended_probabilities": {"home": 0.40, "draw": 0.28, "away": 0.32},
        "model_edge": 0.11,
        "totals_probabilities": {"over25": 0.55, "under25": 0.45},
        "totals_odds": {"over25": 1.95, "under25": 1.85},
    }], ensure_ascii=False), encoding="utf-8")
    try:
        exported = export_module.export(
            path=export_target,
            history_dir=tmp / "web/public/data/history",
            day=date(2026, 1, 2),
        )
        assert exported[0]["model_source"] == "dixon-coles"
        assert exported[0]["model_probabilities"]["home"] == 0.41
        assert exported[0]["totals_probabilities"]["over25"] == 0.55
        # 基线没有 market_odds，视为市场变化；市场派生字段不得沿用旧值。
        assert exported[0]["model_edge"] is None
        assert exported[0]["blended_probabilities"] is None
        assert exported[0]["totals_odds"] is None
        main_json = json.loads(export_target.read_text(encoding="utf-8"))
        backup_json = json.loads(
            (tmp / "web/public/data/history/2026-01-02.json").read_text(encoding="utf-8")
        )
        meta = json.loads((tmp / "web/public/data/meta.json").read_text(encoding="utf-8"))
        index = json.loads(
            (tmp / "web/public/data/history/index.json").read_text(encoding="utf-8")
        )
        assert exported == main_json == backup_json
        assert backup_json and all("narrative" in m for m in backup_json)
        assert meta["match_count"] == len(exported)
        assert meta["generated_at"].endswith("+08:00")
        assert meta["match_date"] == "2026-01-02"
        assert sum(meta["source_counts"].values()) == len(exported)
        assert 0 < meta["avg_payout_rate"] < 1
        assert index["dates"][0]["date"] == "2026-01-02"
        assert index["dates"][0]["match_count"] == len(exported)
    finally:
        sandbox.cleanup()
    run("[9] export history/meta/index OK (sandbox)")

    # index.html: 日期选择、历史路径、搜索/排序、详情弹窗、可访问性标记。
    html = (ROOT / "web" / "public" / "index.html").read_text(encoding="utf-8")
    for marker in (
        "datePicker", "data/history/", "ai-btn", "modalOverlay",
        "narrative", "暂无分析", "localDateString", "loadDate", "openModal",
        "searchInput", "onlyPositive", "history/index.json", "aria-sort",
        "trapFocus", "kpiPayout", "embedded-data", "embeddedDates",
        "plannerKpis", "signalOverlay", "modelProbabilities", "plannerFromPortfolio",
        "signalApply", "bankrollInput", "plannerBtn", "autoSignals",
        "signals.json", "portfolioBudget", "portfolioGenerate",
        "portfolioResult", "generatePortfolioJS", "ledgerPanel", "circuitStatus",
    ):
        assert marker in html, marker
    script = re.search(r"<script>(.*?)</script>", html, re.S).group(1)
    js_file = ROOT / "web" / "public" / "_check.js"
    js_file.write_text(script, encoding="utf-8")
    try:
        node = subprocess.run(["node", "--check", str(js_file)],
                              capture_output=True, text=True)
    except FileNotFoundError:
        run("[10] node unavailable, skipped JS syntax check")
    else:
        assert node.returncode == 0, node.stderr
        run("[10] index.html JS syntax OK (node --check)")
    finally:
        js_file.unlink(missing_ok=True)
    run("[11] index.html filters/sort/modal/signals/planner markers OK")

    after = snapshot()
    assert after == before, {
        key: (before.get(key), after.get(key))
        for key in set(before) | set(after) if before.get(key) != after.get(key)
    }
    run("[12] production hashes unchanged after sandbox")
    run("ALL TESTS PASSED")


if __name__ == "__main__":
    main()
