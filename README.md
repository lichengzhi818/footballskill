# footballskill — 竞彩赔率量化看板

**公网地址：<https://lichengzhi818.github.io/footballskill/>**

## 这个项目做什么

- 从竞彩官网拉取胜平负赔率，失败时回退到 `data/odds.csv`
- 乘法去水得到主/平/客概率，计算市场返还率与水位
- 导出 `web/public/data/today.json`、`meta.json` 和历史索引
- 静态看板支持日期切换、排序、搜索、正 EV 筛选、详情弹窗
- 本地 MCP 服务暴露 `get_today_matches` / `get_match_analysis`
- GitHub Actions 每 15 分钟尝试更新数据并部署 Pages

## 数据更新机制

- 页面打开时**优先由浏览器直连竞彩官网实时接口**，拿到当前赔率并即时去水计算
- 直连失败（网络/地域限制）才回退到仓库里的 `today.json` 静态快照
- 当天页面每 5 分钟自动重新拉取一次实时赔率
- GitHub Actions 每 15 分钟也尝试更新静态 JSON，作为历史与兜底数据
- **GitHub Pages 本身是静态托管**；实时性取决于浏览器到竞彩官网的连通性
- 上游抓取失败时任务会回退到仓库里的 `data/odds.csv`，页面仍可展示

## 情报信号与资金规划

- 每行点“情报”，录入主/客队的伤停、近况、动机、新闻情绪（人工录入，浏览器端没有可靠的免费新闻源）
- 信号以 logit 调整叠加在市场去水概率上，得到“模型概率”，并在表格显示模型优势
- 资金规划按本金与风险档位做分数凯利，受单场/单日上限约束，并用 8000 次蒙特卡洛估算盈利概率、亏损 >20% 概率、5% 分位与中位数
- 每场只取模型 EV 最高的一个方向；模拟假设各场独立
- 信号权重是经验值，尚未用历史数据校准；不构成投注建议

## 自动情报

- GitHub Actions `Auto intelligence signals` 每天北京时间 10:00、18:00 各运行一次
- 使用 `API_FOOTBALL_KEY` Secret 拉取伤停、近期战绩，用 ESPN 公开接口计算新闻情绪
- 输出 `web/public/data/signals.json`，页面自动加载；手动“情报”仍可覆盖
- 免费 API-Football 额度约 100 请求/天，因此不要每 15 分钟跑；赔率仍然是实时/每 5 分钟
- 首次手动运行：复制 `.github/workflows/signals.yml` 的 workflow_dispatch，或本地 `API_FOOTBALL_KEY=... python engine/fetch_signals.py`

## 数据抓取与备用源

- 首选竞彩官网 `uniform` / `jc` 接口
- 海外 GitHub runner 直连失败时，自动改用 **ESPN 公开 scoreboard**（DraftKings moneyline，无需 key）作为备用赔率源
- 两条在线源都失败时，打印每个源的具体错误，并回退 `data/odds.csv`
- 手动指定：`python engine/pipeline.py --source espn` 或 `--source sporttery`
- 输出 `probabilities.csv` 会带 `source` 列，页面详情会标注“赔率来源”

## 单关 / 串关 / 混合资金方案

- 页面表格上方输入“投资金额”，选择单关 / 2串1 / 3串1 / 4串1 / 混合，点击“生成最优方案”
- 单关：按 `EV × 模型概率` 排序，只取前 1~3 场精品；凯利加权，每注 2 元整数倍，不强行花完预算
- 平局偏态：平局总仓位最多占总预算 50%，有正 EV 的主胜/客胜时优先分散
- 平局校正：双方同时被降权时去掉“共同变弱”的对称分量，避免平局概率被动抬高
- 表格的平局列同时显示市场概率与模型概率
- 串关：不同比赛生成组合，联合概率/赔率相乘，集中前 2~3 组，不铺满
- 混合：70% 单关（最多 2 场）+ 30% 2串1 或 3串1
- Python 权威实现：`engine/optimizer.py`；MCP 工具：`generate_portfolio`
- 前端是同一算法的浏览器版本（纯静态页面无法直接调用 Python）
- 金额按 2 元整数倍分配；未分配金额显示“保留资金（未达最佳击球区）”

## 本地运行

```powershell
pip install -r requirements.txt
python engine/pipeline.py --date today
python engine/export.py
python -m http.server 8000 --directory web/public
# http://127.0.0.1:8000/
```

## 单文件离线版

```powershell
python engine/standalone.py   # 生成 football-dashboard.html，可双击打开
```

## 测试

```powershell
python tests/test_end_to_end.py
```
