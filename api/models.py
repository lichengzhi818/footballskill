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
    overround: float | None = Field(
        default=None, description="庄家水位（Σ(1/o) − 1），乘法去水后三项 EV 恒为 −overround/(1+overround)"
    )
    payout_rate: float | None = Field(
        default=None, description="市场返还率 1/Σ(1/o)，等于 1 + EV"
    )
    narrative_source: str | None = Field(
        default=None, description="narrative 来源：auto（模板文案）或 deepseek"
    )
    market_source: str | None = Field(
        default=None, description="赔率来源：sporttery / espn / local_csv"
    )
    single: int = Field(default=0, description="竞彩是否支持单关：1 支持，0 不支持")
    single_supported: bool = Field(default=False, description="是否允许单关")
    home_form: dict | None = Field(default=None, description="主队近5场胜平负/进失球")
    away_form: dict | None = Field(default=None, description="客队近5场胜平负/进失球")
    home_venue_form: dict | None = Field(default=None, description="主队近5个主场")
    away_venue_form: dict | None = Field(default=None, description="客队近5个客场")
    home_form_factor: float | None = Field(default=None, description="主队状态修正系数")
    away_form_factor: float | None = Field(default=None, description="客队状态修正系数")
    totals_probabilities: dict | None = Field(default=None, description="大/小2.5模型概率")
    total_goals_probabilities: dict | None = Field(default=None, description="总进球0-7+概率")
    exact_goals_odds: dict | None = Field(default=None, description="总进球精确赔率")
    best_exact_goals: str | None = Field(default=None, description="概率最高的精确总进球")
    best_exact_goals_prob: float = Field(default=0, description="最高精确总进球概率")
    best_exact_goals_odds: float = Field(default=0, description="最高精确总进球赔率")
    best_exact_goals_ev: float = Field(default=0, description="最高精确总进球EV")
    totals_odds: dict | None = Field(default=None, description="大/小2.5赔率")
    totals_market_probabilities: dict | None = Field(default=None, description="大/小2.5市场去水概率")
    totals_recommendation: str = Field(default="", description="大小球推荐标签")
    totals_source: str = Field(default="", description="大小球赔率来源")
    clv_signal: dict | None = Field(default=None, description="CLV 资金异动信号")
    confidence: Literal["低", "中", "高"]
    key_factors: list[str]
    risk_flags: list[str]
    narrative: str
    model_probabilities: OutcomeDict | None = Field(
        default=None, description="Dixon-Coles 原始模型概率"
    )
    blended_probabilities: OutcomeDict | None = Field(
        default=None, description="模型 60% + 市场 40% 融合概率"
    )
    model_source: str | None = Field(default=None, description="dixon-coles 等")
    model_edge: float | None = Field(default=None, description="模型与市场的最大偏差")
    model_pick: str | None = Field(default=None, description="高置信方向")
    model_meta: dict | None = Field(default=None, description="lambda、攻防、H2H 等")
    news_adjusted_probabilities: OutcomeDict | None = Field(
        default=None, description="叠加赛前 AI 情报后的概率"
    )
    news_applied: bool = Field(default=False, description="是否已应用 AI 情报")
    news_signal: dict | None = Field(default=None, description="AI 情报原始结构化信号")


class MatchSummary(BaseModel):
    """GET /matches 返回的单场摘要。"""

    match_id: str
    home_team: str
    away_team: str
    probabilities: OutcomeDict
    market_odds: OutcomeDict
    ev: OutcomeDict
