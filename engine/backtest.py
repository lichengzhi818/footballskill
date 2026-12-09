"""本地回测：用模拟历史比赛验证 engine/kelly.py 的四分之一凯利下注策略。

运行方式：
    python engine/backtest.py

策略口径与现有代码保持一致：
    调用 kelly.recommend(prob, odds, bankroll, fraction=0.25)
    下注额 = 当前资金 x 截断凯利比例(上限 0.25) x 0.25
    即"四分之一凯利"，只在 EV > 0（stake > 0）时下注。
"""

from __future__ import annotations

import math
import random
from pathlib import Path
from typing import Any, Dict, List

try:
    from kelly import recommend
except ModuleNotFoundError:  # 支持 python -m engine.backtest
    from engine.kelly import recommend

import matplotlib

matplotlib.use("Agg")  # 无窗口环境也能保存图片
import matplotlib.pyplot as plt
from matplotlib import font_manager

# ----------------------------- 回测参数 -----------------------------
N_MATCHES = 1000              # 模拟比赛场数
INITIAL_BANKROLL = 10_000.0   # 初始资金（元）
FRACTION = 0.25               # 四分之一凯利
SEED = 42                     # 固定随机种子，结果可复现
OUTPUT_DIR = Path(__file__).resolve().parents[1] / "output"
CURVE_PATH = OUTPUT_DIR / "backtest_curve.png"


def _clip(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


def generate_matches(n: int, rng: random.Random) -> List[Dict[str, Any]]:
    """生成 n 场模拟比赛：模型概率、赔率、真实赛果。

    true_prob   真实胜率，用于抽取赛果（回测世界的"上帝视角"）
    model_prob  模型给出的概率估计：相对真实值有 +0.01 的轻微优势与 0.03 的噪声
    market_prob 市场隐含概率：相对真实值无偏、噪声 0.035
    odds        赔率 = 1 / (市场隐含概率 x 1.04)，含 4% 庄家水位
    win         按真实胜率伯努利抽样出的赛果
    """
    matches: List[Dict[str, Any]] = []
    for i in range(n):
        true_prob = rng.uniform(0.25, 0.70)
        model_prob = _clip(true_prob + rng.gauss(0.010, 0.030), 0.02, 0.98)
        market_prob = _clip(true_prob + rng.gauss(0.000, 0.035), 0.02, 0.98)
        odds = _clip(round(1.0 / (market_prob * 1.04), 2), 1.10, 10.0)
        win = rng.random() < true_prob
        matches.append(
            {
                "id": i + 1,
                "true_prob": true_prob,
                "model_prob": model_prob,
                "odds": odds,
                "win": win,
            }
        )
    return matches


def run_backtest(matches: List[Dict[str, Any]]) -> Dict[str, Any]:
    """逐场按四分之一凯利下注，返回资金曲线与统计指标。"""
    bankroll = INITIAL_BANKROLL
    peak = bankroll
    max_dd_amount = 0.0
    max_dd_pct = 0.0
    wins = 0
    bets = 0
    total_stake = 0.0
    curve = [bankroll]

    for match in matches:
        result = recommend(
            prob=match["model_prob"],
            odds=match["odds"],
            bankroll=bankroll,
            fraction=FRACTION,
        )
        stake = result["stake"]
        if stake > 0 and math.isfinite(stake):
            bets += 1
            total_stake += stake
            bankroll -= stake
            if match["win"]:
                bankroll += stake * match["odds"]
                wins += 1

        curve.append(bankroll)
        peak = max(peak, bankroll)
        drawdown = peak - bankroll
        max_dd_amount = max(max_dd_amount, drawdown)
        if peak > 0:
            max_dd_pct = max(max_dd_pct, drawdown / peak * 100.0)

    return {
        "curve": curve,
        "final_bankroll": bankroll,
        "roi_pct": (bankroll / INITIAL_BANKROLL - 1.0) * 100.0,
        "max_dd_amount": max_dd_amount,
        "max_dd_pct": max_dd_pct,
        "win_rate": (wins / bets * 100.0) if bets else 0.0,
        "wins": wins,
        "bets": bets,
        "skipped": len(matches) - bets,
        "avg_stake": (total_stake / bets) if bets else 0.0,
    }


def plot_curve(curve: List[float]) -> None:
    """绘制资金曲线并保存到 output/backtest_curve.png。"""
    available_fonts = {f.name for f in font_manager.fontManager.ttflist}
    cn_font = next(
        (name for name in ("Microsoft YaHei", "SimHei", "Noto Sans CJK SC") if name in available_fonts),
        None,
    )
    if cn_font:
        plt.rcParams["font.sans-serif"] = [cn_font]
        title = "凯利策略回测资金曲线（1000 场）"
        ylabel, xlabel = "资金（元）", "比赛场次"
        init_label, end_label = "初始资金", "最终资金"
    else:
        title = "Kelly Strategy Backtest - Bankroll Curve (1000 matches)"
        ylabel, xlabel = "Bankroll", "Match"
        init_label, end_label = "Initial", "Final"

    plt.rcParams["axes.unicode_minus"] = False

    x = range(len(curve))
    fig, ax = plt.subplots(figsize=(11, 6))
    ax.plot(x, curve, color="#2563eb", linewidth=1.6, label=ylabel)
    ax.axhline(INITIAL_BANKROLL, color="#dc2626", linestyle="--", linewidth=1.2, label=init_label)

    below = [v if v < INITIAL_BANKROLL else INITIAL_BANKROLL for v in curve]
    ax.fill_between(x, below, INITIAL_BANKROLL, color="#dc2626", alpha=0.10)

    ax.set_title(title, fontsize=15)
    ax.set_xlabel(xlabel)
    ax.set_ylabel(ylabel)
    ax.grid(True, linestyle=":", alpha=0.5)
    ax.legend(loc="best")
    ax.annotate(
        f"{end_label}: {curve[-1]:,.2f}",
        xy=(len(curve) - 1, curve[-1]),
        xytext=(-130, 18),
        textcoords="offset points",
        fontsize=10,
        color="#2563eb",
        arrowprops={"arrowstyle": "->", "color": "#2563eb"},
    )
    fig.tight_layout()
    OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    fig.savefig(CURVE_PATH, dpi=150, bbox_inches="tight")
    plt.close(fig)


def main() -> None:
    rng = random.Random(SEED)
    matches = generate_matches(N_MATCHES, rng)
    stats = run_backtest(matches)
    plot_curve(stats["curve"])

    line = "=" * 58
    print(line)
    print("凯利公式策略本地回测报告")
    print(line)
    print(f"模拟场次            : {len(matches)}")
    print(f"初始资金            : {INITIAL_BANKROLL:,.2f} 元")
    print(f"凯利系数 fraction   : {FRACTION}")
    print(f"实际下注 / 跳过     : {stats['bets']} / {stats['skipped']} 场")
    print(f"平均单场下注额      : {stats['avg_stake']:,.2f} 元")
    print("-" * 58)
    print(f"最终资金            : {stats['final_bankroll']:,.2f} 元")
    print(f"总 ROI              : {stats['roi_pct']:+.2f}%")
    print(f"最大回撤            : {stats['max_dd_amount']:,.2f} 元 ({stats['max_dd_pct']:.2f}%)")
    print(f"胜率                : {stats['win_rate']:.2f}% ({stats['wins']}/{stats['bets']} 场下注)")
    print("-" * 58)
    print(f"资金曲线图          : {CURVE_PATH}")
    print(line)


if __name__ == "__main__":
    main()
