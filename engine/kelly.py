"""凯利公式工具：EV、凯利比例与建议下注额（纯函数实现）。"""

from typing import Dict


def ev(prob: float, odds: float) -> float:
    """期望价值 = prob * (odds - 1) - (1 - prob)。赔率 <= 1 或概率越界返回 0.0。"""
    if odds <= 1 or not (0.0 <= prob <= 1.0):
        return 0.0
    return prob * (odds - 1) - (1 - prob)


def kelly_fraction(prob: float, odds: float) -> float:
    """凯利比例 = (prob * odds - 1) / (odds - 1)，截断到 (0, 0.25]。无效输入返回 0.0。"""
    if odds <= 1 or not (0.0 <= prob <= 1.0):
        return 0.0
    value = (prob * odds - 1) / (odds - 1)
    if value <= 0:
        return 0.0
    return min(value, 0.25)


def recommend(
    prob: float, odds: float, bankroll: float, fraction: float = 0.25
) -> Dict[str, float]:
    """综合建议：返回 EV、未截断凯利值、截断凯利值与下注额。"""
    if odds <= 1 or not (0.0 <= prob <= 1.0):
        kelly_full = 0.0
    else:
        kelly_full = max(0.0, (prob * odds - 1) / (odds - 1))

    kelly_capped = kelly_fraction(prob, odds)

    if bankroll <= 0 or not (0.0 <= fraction <= 1.0):
        stake = 0.0
    else:
        stake = bankroll * kelly_capped * fraction

    return {
        "ev": ev(prob, odds),
        "kelly_full": kelly_full,
        "kelly_capped": kelly_capped,
        "stake": stake,
    }


if __name__ == "__main__":
    result = recommend(prob=0.52, odds=2.10, bankroll=1000)
    for key, value in result.items():
        print(f"{key}: {value:.6f}")
