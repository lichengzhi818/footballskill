"""AI 情报解析与概率调整测试（不联网）。"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from engine import news_agent  # noqa: E402
from engine.news_agent import _validate, to_signal_fields  # noqa: E402
from engine.export import row_to_analysis  # noqa: E402
from engine.predictor import adjust_for_news  # noqa: E402


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)
    print("  ✓", message)


def main() -> None:
    payload = {
        "home": {"injury_impact": "core", "form_trend": "up",
                 "motivation": "high", "news_sentiment": "positive"},
        "away": {"injury_impact": "minor", "form_trend": "down",
                 "motivation": "low", "news_sentiment": "negative"},
        "confidence": 0.8,
    }
    parsed = _validate(payload)
    check(parsed and parsed["home"]["injury_impact"] == "core", "校验 DeepSeek JSON")
    fields = to_signal_fields(parsed["home"])
    check(fields == {"injury": 2, "form": 1, "motivation": 1, "news": 1}, "映射为网页信号")
    check(_validate({"home": {"injury_impact": "bad"}}) is None, "非法枚举被拒绝")

    adjusted = adjust_for_news(
        {"home": 0.50, "draw": 0.27, "away": 0.23},
        parsed["home"], parsed["away"],
    )
    check(abs(sum(adjusted.values()) - 1) < 1e-9, "调整后概率和为 1")
    check(adjusted["home"] > 0.50, "主队利好时主胜概率上升")
    check(adjusted["away"] < 0.23, "客队利空时客胜概率下降")
    low_confidence = adjust_for_news(
        {"home": 0.50, "draw": 0.27, "away": 0.23},
        parsed["home"], parsed["away"], confidence=0.2,
    )
    check(abs(low_confidence["home"] - 0.50) < abs(adjusted["home"] - 0.50),
          "低置信度新闻调整幅度更小")

    class FakeResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"choices": [{"message": {"content": __import__("json").dumps(payload)}}]}

    with patch.object(news_agent, "DEEPSEEK_KEY", "test-key"), \
            patch.object(news_agent, "_post_json", return_value=FakeResponse()):
        result = news_agent.call_deepseek("马赛", "塞尔塔", [{"title": "test"}], [])
    check(result and result.get("source") == "deepseek", "DeepSeek 调用链路（mock）返回 JSON")

    row = {
        "match_id": "N", "home": "A", "away": "B",
        "home_win": "2.0", "draw": "3.2", "away_win": "3.8",
        "home_win_prob": "0.50", "draw_prob": "0.28", "away_win_prob": "0.22",
        "source": "sporttery",
    }
    news = {"N": {"source": "deepseek", "home": payload["home"], "away": payload["away"]}}
    exported = row_to_analysis(row, news=news)
    check(exported["news_applied"] is True, "export 应用 DeepSeek 情报")
    check(abs(sum(exported["news_adjusted_probabilities"].values()) - 1) < 1e-6,
          "export 概率总和为 1")
    print("\nALL NEWS TESTS PASSED")


if __name__ == "__main__":
    main()
