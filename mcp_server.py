#!/usr/bin/env python3
"""Minimal stdio MCP server for local football match data.

Speaks JSON-RPC 2.0 over newline-delimited JSON on stdin/stdout.
No authentication on the MCP side, no file writes: get_today_matches only
reads a local JSON file; get_match_analysis additionally calls DeepSeek
(read-only) to generate a narrative, using DEEPSEEK_API_KEY from the environment.
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from typing import Any

from engine.optimizer import generate_portfolio

# __file__ follows the junction back to D:\footballskill, so the data path
# resolves correctly whether the script is run from the workspace or D drive.
PROJECT_ROOT = Path(__file__).resolve().parent
TODAY_JSON = PROJECT_ROOT / "web" / "public" / "data" / "today.json"
LEDGER_JSON = PROJECT_ROOT / "web" / "public" / "data" / "ledger.json"

# 本服务支持的 MCP 协议版本（最新的一版作为协商失败时的回退版本）。
SUPPORTED_PROTOCOL_VERSIONS = ["2025-06-18"]
DEFAULT_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[-1]
SERVER_INFO = {"name": "football-mcp-server", "version": "0.1.0"}

READ_ONLY_NOTE = "只读工具：不修改任何状态、不涉及资金、不发起网络请求，仅读取本地文件。"
DEEPSEEK_NOTE = (
    "只读工具：不修改任何状态、不涉及资金；读取本地数据后调用 DeepSeek 生成文字解读"
    "（需环境变量 DEEPSEEK_API_KEY），不提供投注指令。"
)

DEEPSEEK_URL = "https://api.deepseek.com/chat/completions"
# deepseek-chat 已于 2026-07-24 停用；官方当前模型名为 deepseek-flash。
# 可用 DEEPSEEK_MODEL 环境变量覆盖（例如改用 deepseek-v4-pro）。
DEEPSEEK_MODEL = os.environ.get("DEEPSEEK_MODEL", "deepseek-flash")
SYSTEM_PROMPT = (
    "你是一名体育数据分析师。只根据输入数据做解读，不编造数据，不给出投注指令。"
    "输出 3-5 句中文分析，包含：概率解读、EV 方向、主要风险。不要输出 Markdown。"
)

TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_today_matches",
        "description": (
            "读取本地 web/public/data/today.json，返回今日比赛列表。"
            + READ_ONLY_NOTE
        ),
        "inputSchema": {
            "type": "object",
            "properties": {},
            "additionalProperties": False,
        },
    },
    {
        "name": "get_match_analysis",
        "description": (
            "按 match_id 从本地 today.json 查找指定比赛，读取其赔率、去水概率和 EV，"
            "用 DeepSeek 生成分析报告并覆盖 narrative 字段后返回完整 JSON；"
            "找不到时返回错误信息。" + DEEPSEEK_NOTE
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "match_id": {
                    "type": "string",
                    "description": "要查询的比赛 ID",
                }
            },
            "required": ["match_id"],
            "additionalProperties": False,
        },
    },
    {
        "name": "generate_portfolio",
        "description": (
            "生成单关/串关/混合资金分配方案：输入总预算、玩法，按模型概率与凯利权重"
            "只取前 1~3 场精品，每注 2 元整数倍，不强行花完；平局总仓位最多 50%；"
            "串关要求不同比赛，联合概率/赔率相乘。只读计算，不涉及资金。"
            "matches 可选；不传时使用本地 today.json。"
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "budget": {
                    "type": "number",
                    "minimum": 2,
                    "description": "总预算（元），最低 2 元",
                },
                "mode": {
                    "type": "string",
                    "enum": ["单关", "串关", "混合"],
                    "description": "单关 / 串关 / 混合（70% 单关 + 30% 串关）",
                },
                "risk": {
                    "type": "string",
                    "enum": ["conservative", "balanced", "aggressive"],
                    "description": "风险档位，默认 balanced",
                },
                "bankroll": {
                    "type": "number",
                    "minimum": 100,
                    "description": "总本金；用于档位单场上限、总仓位上限和熔断",
                },
                "parlay_type": {
                    "type": "string",
                    "enum": ["2串1", "3串1", "4串1"],
                    "description": "串关玩法，mode=单关时可省略",
                },
                "matches": {
                    "type": "array",
                    "items": {"type": "object"},
                    "description": (
                        "可选比赛数组，元素至少包含 match_id、home_team、away_team、"
                        "probabilities、market_odds；传模型概率才能得到正 EV"
                    ),
                },
            },
            "required": ["budget", "mode"],
            "additionalProperties": False,
        },
    },
]


# ---------- JSON-RPC helpers ----------


def _result(request_id: Any, result: Any) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def _error(request_id: Any, code: int, message: str) -> dict[str, Any]:
    return {
        "jsonrpc": "2.0",
        "id": request_id,
        "error": {"code": code, "message": message},
    }


def _tool_ok(payload: Any) -> dict[str, Any]:
    return {
        "content": [
            {
                "type": "text",
                "text": json.dumps(payload, ensure_ascii=False, default=str),
            }
        ]
    }


def _tool_fail(message: str) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": message}], "isError": True}


# ---------- read-only data access ----------


def _load_today() -> list[dict[str, Any]]:
    """Load the match list from today.json. Never writes to disk."""
    if not TODAY_JSON.is_file():
        raise FileNotFoundError(f"数据文件不存在：{TODAY_JSON}")
    try:
        with TODAY_JSON.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
    except json.JSONDecodeError as exc:
        raise ValueError(f"today.json 不是合法 JSON：{exc}") from exc

    # tolerate a wrapper object such as {"matches": [...]}
    if isinstance(data, dict):
        for key in ("matches", "data", "items"):
            if isinstance(data.get(key), list):
                data = data[key]
                break
    if not isinstance(data, list):
        raise ValueError("today.json 根节点应为数组，或包含 matches 数组的对象")
    return [item for item in data if isinstance(item, dict)]


def get_today_matches() -> list[dict[str, Any]]:
    """Return the full match list from the local read-only data file."""
    return _load_today()


def get_ledger() -> dict[str, Any]:
    """读取已结算账本，供资金熔断使用。"""
    if not LEDGER_JSON.is_file():
        return {}
    with LEDGER_JSON.open("r", encoding="utf-8") as fh:
        return json.load(fh)


def _call_deepseek(match: dict[str, Any]) -> str:
    """Call DeepSeek chat completions and return the narrative text.

    The API key is read from the DEEPSEEK_API_KEY environment variable.
    Any failure is raised to the caller so it can degrade gracefully.
    """
    api_key = os.environ.get("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise RuntimeError("DEEPSEEK_API_KEY 环境变量未设置，无法调用 DeepSeek 生成分析")

    import httpx  # 延迟导入：未安装 httpx 时也能用原有 narrative 降级

    user_payload = {
        "match_id": match.get("match_id", ""),
        "home_team": match.get("home_team", ""),
        "away_team": match.get("away_team", ""),
        "market_odds": match.get("market_odds", {}),
        "probabilities": match.get("probabilities", {}),
        "ev": match.get("ev", {}),
        "kelly_stake": match.get("kelly_stake", {}),
    }
    response = httpx.post(
        DEEPSEEK_URL,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        json={
            "model": DEEPSEEK_MODEL,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": json.dumps(user_payload, ensure_ascii=False),
                },
            ],
            "stream": False,
        },
        timeout=30.0,
    )
    response.raise_for_status()
    body = response.json()
    text = body["choices"][0]["message"]["content"].strip()
    if not text:
        raise RuntimeError("DeepSeek 返回了空文本")
    return text


def get_match_analysis(match_id: str) -> dict[str, Any]:
    """Return one match with a DeepSeek-generated narrative when possible."""
    if not isinstance(match_id, str) or not match_id.strip():
        raise ValueError("match_id 必须是非空字符串")
    for match in _load_today():
        for key in ("match_id", "id", "matchId"):
            if str(match.get(key, "")) == match_id:
                result = dict(match)  # 不修改原始记录
                try:
                    result["narrative"] = _call_deepseek(match)
                    result["narrative_source"] = "deepseek"
                except Exception as exc:
                    # 无 key / 网络异常时保留原有 narrative，并明确告知调用方
                    result["narrative_warning"] = f"DeepSeek 分析未生成：{exc}"
                return result
    raise LookupError(f"未找到 match_id={match_id} 的比赛")


# ---------- request dispatch ----------


def dispatch(message: Any) -> dict[str, Any] | None:
    """Handle one JSON-RPC message. Notifications return None."""
    if not isinstance(message, dict):
        return _error(None, -32600, "Invalid Request")
    if message.get("jsonrpc") != "2.0":
        return _error(message.get("id"), -32600, "Invalid Request: jsonrpc must be 2.0")

    method = message.get("method")
    request_id = message.get("id")

    # client notifications (e.g. notifications/initialized) need no reply
    if isinstance(method, str) and method.startswith("notifications/"):
        return None

    if method == "ping":
        # MCP 规范要求收到 ping 必须立即返回空对象结果。
        return _result(request_id, {})

    if method == "initialize":
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(request_id, -32602, "Invalid params")
        requested = params.get("protocolVersion")
        # 规范：客户端版本受支持则原样回显，否则回退到本服务支持的版本。
        version = (
            requested
            if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
            else DEFAULT_PROTOCOL_VERSION
        )
        return _result(
            request_id,
            {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": SERVER_INFO,
            },
        )

    if method == "tools/list":
        return _result(request_id, {"tools": TOOLS})

    if method == "tools/call":
        params = message.get("params") or {}
        if not isinstance(params, dict):
            return _error(request_id, -32602, "Invalid params")
        name = params.get("name")
        args = params.get("arguments") or {}
        if not isinstance(args, dict):
            return _error(request_id, -32602, "Invalid params: arguments must be an object")
        try:
            if name == "get_today_matches":
                return _result(request_id, _tool_ok(get_today_matches()))
            if name == "get_match_analysis":
                return _result(
                    request_id, _tool_ok(get_match_analysis(args.get("match_id")))
                )
            if name == "generate_portfolio":
                matches = args.get("matches")
                if matches is None:
                    matches = get_today_matches()
                return _result(
                    request_id,
                    _tool_ok(
                        generate_portfolio(
                            matches,
                            args.get("budget"),
                            args.get("parlay_type") or "2串1",
                            args.get("mode") or "单关",
                            risk=args.get("risk") or "balanced",
                            bankroll=args.get("bankroll"),
                            ledger=get_ledger(),
                        )
                    ),
                )
            # 未知工具属于协议错误，必须用 JSON-RPC error 返回，而不是 isError 结果。
            return _error(request_id, -32602, f"Unknown tool: {name}")
        except Exception as exc:
            # tool-level failures are reported in-band, not as protocol errors
            return _result(request_id, _tool_fail(str(exc)))

    return _error(request_id, -32601, f"Method not found: {method}")


def main() -> None:
    # MCP stdio transport is UTF-8 with one JSON message per line.
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", newline="\n")
    for raw_line in sys.stdin:
        line = raw_line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError as exc:
            response: dict[str, Any] | list[dict[str, Any]] | None = _error(
                None, -32700, f"Parse error: {exc.msg}"
            )
        else:
            if isinstance(message, list):
                batch = [r for r in (dispatch(item) for item in message) if r is not None]
                response = batch if batch else None
            else:
                response = dispatch(message)
        if response is not None:
            sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            sys.stdout.flush()


if __name__ == "__main__":
    main()
