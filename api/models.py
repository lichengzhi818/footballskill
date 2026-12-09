"""API 响应模型（Pydantic v2）。

字段语义参考 football-odds-analyst v3.10.8 SKILL.md:
  - probabilities: Shin de-vig 去抽水后的真实概率（主/平/客）
  - market_odds:   竞彩官方 SPF 赔率 h/d/a（主胜/平局/客胜）
  - ev:            预期回报，EV = P_hit × payout − 1
  - kelly_stake:   按 Kelly 公式计算的建议仓位
  - confidence:    把握程度（高/中/低）
  - key_factors:   主要信号来源（MBI / OCI / 资金流向等）
  - risk_flags:    异常信号与风险提示（陷阱、平局信号、偏离等）
  - narrative:     大白话综合判断
"""

from typing import Literal

from pydantic import BaseModel, Field


OutcomeDict = dict[str, float]


class AnalysisResponse(BaseModel):
    """单场比赛完整分析响应。"""

    match_id: str
    home_team: str
    away_team: str
    probabilities: OutcomeDict = Field(description="去水后真实概率，keys: home/draw/away")
    market_odds: OutcomeDict = Field(description="竞彩官方赔率，keys: home/draw/away")
    ev: OutcomeDict = Field(description="各方向预期回报，keys: home/draw/away")
    kelly_stake: OutcomeDict = Field(description="各方向 Kelly 建议仓位，keys: home/draw/away")
    confidence: Literal["低", "中", "高"]
    key_factors: list[str]
    risk_flags: list[str]
    narrative: str


class MatchSummary(BaseModel):
    """GET /matches 返回的单场摘要。"""

    match_id: str
    home_team: str
    away_team: str
    probabilities: OutcomeDict
    market_odds: OutcomeDict
    ev: OutcomeDict
