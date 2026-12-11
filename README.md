# footballskill — 竞彩赔率量化看板

**公网地址：<https://lichengzhi818.github.io/footballskill/>**

## 这个项目做什么

- 从竞彩官网拉取胜平负赔率，失败时回退到 `data/odds.csv`
- 乘法去水得到主/平/客概率，计算市场返还率与水位
- 导出 `web/public/data/today.json`、`meta.json` 和历史索引
- 静态看板支持日期切换、排序、搜索、正 EV 筛选、详情弹窗
- 本地 MCP 服务暴露 `get_today_matches` / `get_match_analysis` / `generate_portfolio`
- GitHub Actions 只负责 Pages 部署；本地 run_local.bat 抓取数据并 push

## 数据更新机制

- 默认改为**本地电脑抓取**：双击 `run_local.bat`，运行 `engine/pipeline.py` -> `engine/export.py` -> 自动 commit/push
- 本地脚本使用国内网络直连竞彩，避免 GitHub 海外 runner 被 567 限制
- 竞彩业务日包含次日凌晨：抓取“今天”时包含当天全天 + 次日 08:00 前的赛事
- 云端 `daily.yml` 已关闭定时抓取，只保留 `push` 后的 Pages 部署；本地 push 后自动部署
- 云端 `signals.yml` 也已关闭 schedule，保留手动触发，避免覆盖本地数据
- 页面打开时仍优先尝试浏览器直连竞彩；失败才回退静态 `today.json`
- 静态 JSON 现在由本地脚本生成，不再由云端 15 分钟任务覆盖

## 情报信号与资金规划

- 每行点“情报”，录入主/客队的伤停、近况、动机、新闻情绪（人工录入，浏览器端没有可靠的免费新闻源）
- 信号以 logit 调整叠加在市场去水概率上，得到“模型概率”，并在表格显示模型优势
- 资金规划按本金与风险档位做分数凯利，受单场/单日上限约束，并用 8000 次蒙特卡洛估算盈利概率、亏损 >20% 概率、5% 分位与中位数
- 每场只取模型 EV 最高的一个方向；模拟假设各场独立
- 信号权重是经验值，尚未用历史数据校准；不构成投注建议

## 赛前 AI 情报

- [engine/news_agent.py](engine/news_agent.py) 搜索最近 3 天新闻：DuckDuckGo（可选）、Google News RSS、ESPN 兜底
- 调用 DeepSeek，严格输出 `injury_impact / form_trend / motivation / news_sentiment` JSON
- 本地需要设置 `DEEPSEEK_API_KEY`；国内访问可设置 `NEWS_PROXY=http://127.0.0.1:7890`
- 没有 key 时只生成 heuristic，不覆盖 API-Football 的伤停数据，避免把模型带偏
- 网页权重：伤停 5/12/20%，近况每级 5%，动机 6%，新闻 4%
- 输出 `web/public/data/news_signals.json`；DeepSeek 结果会写入 `signals.json` 并参与模型调整
- 单场测试：`python engine/news_agent.py --match-id 2043351 --dry-run`
- 全量：`python engine/news_agent.py`，或 `python engine/pipeline.py --predict --news`

## 单关/串关规则

- `engine/pipeline.py` 从竞彩 HAD 玩法读取 `single`：1 支持单关，0 仅限串关
- 前端表格显示“支持单关”或“仅限串关”标签
- 优化器不会给 `single=0` 的比赛生成单关
- 当日全部比赛仅限串关时，自动切换为 2串1，并提示：
  - 今日无可单关赛事，已为您自动切换至 2串1 模式
- 串关仍必须满足 EV、胜率、单注上限和预算约束

## 自动结算与战绩看板

- `engine/settlement.py` 在每日抓取前自动拉取昨日 pending 推单赛果
- 支持单关和 `2串1`（用 `|` 分隔多腿）自动结算
- `engine/record_plan.py` 将当天 balanced 推荐写入 `data/ledger.csv`
- 账本字段：日期、场次、投入、赔率、结果、盈亏、模式
- 前端战绩看板展示：
  - 最近 30 天 ROI
  - 最近 30 天胜率
  - 最大连黑
  - ECharts 真实资金曲线
- 最近 5 天胜率低于 40% 时亮红灯并提示“暂停下注，模型需重新校准”

## XGBoost 概率校准

- `python engine/calibrate_ml.py`
- 使用样本外校准集拟合温度，避免概率过度自信
- 当前温度 1.67
- 校准后评估集：
  - Brier 0.5955 -> 0.5947
  - LogLoss 1.0097 -> 0.9990
- 校准文件：`output/model_calibrated.pkl`
- 主流程优先加载校准模型；未改善时保留原模型

## XGBoost 三分类

- `python engine/ml_model.py` 训练并保存 `output/model.pkl`
- 特征：近 5 场进球/失球/积分、主客场拆分、H2H、休息天数、去水市场概率
- 时间顺序 8:2 切分，避免未来数据泄漏
- 当前测试集 Accuracy 50.27%，市场基准 52.26%
- XGBoost 样本外 Brier 0.6121 / LogLoss 1.0291；市场 Brier 0.5846 / LogLoss 0.9806
- `pipeline.py --predict` 会加载模型；Accuracy 低于 45% 时自动回退 Dixon-Coles
- 依赖：`xgboost`、`scikit-learn`、`joblib`

## 历史回测

- `python engine/backtest.py`
- 使用 `data/history_matches.csv` 的 football-data.co.uk 真实赛果与开盘/收盘赔率
- 初始本金 10000 元，单注最高 4%
- 每个比赛日取模型优势最大的 1~3 场：
  - 3 场：AB/AC/BC 三注 2串1
  - 2 场：一注 2串1
  - 1 场：单关
- 输出 `output/backtest_curve.png`
- 终端报告：总场次、胜率、总 ROI、最大回撤、最终本金
- 若最终本金低于初始本金，输出“当前模型无法战胜抽水，严禁实盘”

## XGBoost 样本外资金回测

- `python engine/backtest_ml.py`
- 训练集 4,412 场，样本外测试 1,104 场
- 初始本金 10,000，单注最高 4%
- 资金曲线：`output/backtest_ml_curve.png`
- 当前结果：
  - 票胜率 35.2%
  - 总 ROI -7.86%
  - 最大回撤 8,058.59 元
  - 最终本金 6,176.19 元
- 警告：XGBoost 样本外仍无法战胜抽水，严禁实盘

## 可解释推荐理由

- 每条候选腿生成 1~2 句理由：
  - 模型概率 vs 市场概率、Edge
  - 近 5 场状态与主客场状态
  - 赔率与市场隐含概率
- 2串1 在卡片下方分别列出两场理由
- 前端显示“💡 数据支撑 / 推荐理由”灰色区块

## 近期状态与主客场修正

- `fetch_fundamentals.py` 增加近 5 场胜平负、进失球，以及主/客场近 5 场拆分
- `predictor.form_factor()` 按近 5 场积分和净胜球生成 0.85~1.10 的攻防修正
- 近 5 场 4 胜 1 平上修，5 连败下修
- 客队近期客场状态差时，客胜概率进一步下调
- 稳健型 2串1 过滤近况低于平均线的客队；同等条件优先主场
- 前端在球队名旁显示“近5场 X胜X平X负”

## 资金分配（模型优势 + 允许微负 EV）

- 候选不再要求绝对 EV > 0
- 只要模型概率比市场去水概率高 ≥3pp，且不是异常过滤，就进入候选
- 2串1 联合 EV 必须 ≥ -10%，否则不推荐
- 🛡️ 稳健型：模型优势最大的 3 场，AB/AC/BC 三注 2串1，每注 2 元
- ⚖️ 均衡型：模型优势最大的 2 场，直接全仓 2串1
- 🎲 激进型：非异常高赔组合，允许 EV 较差，但联合 EV 不得低于 -10%
- 前端 EV 颜色：
  - ≥0% 绿色
  - 0% ~ -5% 黄色
  - 低于 -10% 红色警告
- 异常过滤比赛永久排除，包括激进型
- 全部比赛仅限串关时自动切换 2串1

## 交易闸门

- `python engine/gate.py` 根据验证集和过滤审计决定是否允许生成资金方案
- 门槛：
  - 候选审计 ROI > 0
  - 正 CLV 比例 ≥ 55%
  - 融合 Brier 不明显差于市场（差距 ≤0.005）
  - 验证样本 ≥100
- 不达标时页面显示“观察模式”，仍可生成模拟购物车，但不标注为可执行实盘方案
- 当前线上结果未达标，因此处于观察模式

## 置信度校准

- `python engine/confidence_calibration.py`
- 默认分桶：`<0.3 -> 0`、`0.3-0.5 -> 0.5`、`0.5-0.7 -> 0.8`、`0.7-1.0 -> 1.0`
- 新闻 Agent 每次运行会归档到 `data/news_history.csv`
- 积累实际赛果后可按 bucket 的命中率自动调整缩放

## 单场收盘快照

- `run_snapshot.bat` 在赛前 60/30/10 分钟运行
- `scripts/install_snapshot_tasks.ps1` 可注册 Windows 任务计划
- 只有 `is_closing=1` 的快照用于 CLV

## 时间衰减与事件重置

- 球队近期状态按时间衰减，默认半衰期 90 天：`weight = 0.5 ** (days_ago / 90)`
- 基本面使用最近 30 场，但近期比赛权重更高，输出 `effective_matches`
- `data/team_events.csv` 记录结构性变化：`manager_change` / `squad_reset` / `promotion` / `relegation`
- 换帅或阵容重置后，只使用事件日期之后的比赛，避免旧体系污染
- H2H 最多最近 5 次，避免多年前交锋误导
- 回测使用滚动赛前数据，并同时输出最近 90 天验证

事件 CSV 格式：

```text
date,team,event_type,detail
2026-06-01,某队,manager_change,新教练
2026-07-15,某队,key_player_out,核心前锋转会
```

## 独立预测引擎

- `engine/predictor.py`：纯函数 Dixon-Coles，基于两队近 5 场进球/失球、主客场拆分和 H2H
- 小样本向联赛均值收缩（默认 55%），避免 5 场样本推出极端概率
- 最终概率 = 模型 60% + 市场去水 40%
- 推荐以模型优势 ≥3pp 为主；2串1 联合 EV 不得低于 -10%
- `engine/fetch_fundamentals.py` 使用 ESPN 公开球队赛程抓取基本面，写入 `web/public/data/fundamentals.json`
- `pipeline.py --predict` 会把模型列写进 `probabilities.csv`，再由 `export.py` 写入 `today.json`
- XGBoost 已接入；但相对市场 Brier/LogLoss/CLV 未达标时自动回退 Dixon-Coles
- 回测：`python engine/backtest_model.py`（优先读取 `data/history_matches.csv`，没有时退回示例）
- 真实历史抓取：`python engine/fetch_history.py --league eng.1 --from 2024-08-16 --to 2024-12-31`
- 当前真实样本：五大联赛三赛季 5,516 场，事件重置后有效验证 4,532 场
- 融合模型 Brier 0.5977 / Acc 51.6%；市场 Brier 0.5834 / Acc 52.7%；Brier 差 +0.0142，95% CI [+0.0110, +0.0175]
- 融合 CLV 平均 +0.78%，95% CI [+0.26%, +1.30%]；但候选单历史 ROI 仍为 -6.0%
- 回测结论必须看 Brier/LogLoss/CLV/ROI，不能只看命中率

## 自动情报

- GitHub Actions `Auto intelligence signals` 已改为仅手动触发（不再定时）
- 使用 `API_FOOTBALL_KEY` Secret 拉取伤停、近期战绩，用 ESPN 公开接口计算新闻情绪
- 输出 `web/public/data/signals.json`，页面自动加载；手动“情报”仍可覆盖
- 伤停按角色加权：普通伤停 1.0、questionable 0.5；关键球员额外 +1.5
- 关键球员名单在 `data/player_roles.json`，按中文或英文队名配置；3 名替补不再直接等于 3 级
- `signals.json` 会写入 `match_date`；页面发现情报日期与比赛日不一致时自动忽略并提示
- 免费 API-Football 额度约 100 请求/天，因此不要每 15 分钟跑；赔率仍然是实时/每 5 分钟
- 首次手动运行：复制 `.github/workflows/signals.yml` 的 workflow_dispatch，或本地 `API_FOOTBALL_KEY=... python engine/fetch_signals.py`

## 日期与数据源一致性

- `pipeline.py --date today`、`export.py`、`fetch_signals.py` 统一按北京时间（Asia/Shanghai）
- `meta.json` 同时记录 `generated_at`、`match_date`、`fixture_count`、`unpriced_count`、`source_counts`
- 未开售胜平负的场次不会伪造概率：仍计入赛程数，但页面会标注“未开售胜平负”
- `today.json` 每条记录带 `match_date`
- 页面顶部显示比赛日、生成时间和赔率来源分布（sporttery / espn / local_csv）
- 自动情报只接受与当前比赛日一致的 `match_date`，避免跨日把旧伤停套到新比赛

## 数据抓取与备用源

- 首选竞彩官网 `uniform` / `jc` 接口
- 海外 GitHub runner 直连失败时，自动改用 **ESPN 公开 scoreboard**（DraftKings moneyline，无需 key）作为备用赔率源
- 两条在线源都失败时，打印每个源的具体错误，并回退 `data/odds.csv`
- 手动指定：`python engine/pipeline.py --source espn` 或 `--source sporttery`
- 输出 `probabilities.csv` 会带 `source` 列，页面详情会标注“赔率来源”

## 资金方案与风险控制

- 页面表格上方输入“投资金额”，选择单关 / 2串1 / 3串1 / 4串1 / 混合，点击“生成最优方案”
- 单关：按 `EV × 模型概率` 排序，只取前 1~3 场精品；凯利加权，每注 2 元整数倍，不强行花完预算
- 平局偏态：平局总仓位受档位上限约束，有正 EV 的主胜/客胜时优先分散
- 平局校正：双方同时被降权时去掉“共同变弱”的对称分量，避免平局概率被动抬高
- 表格主胜/平局/客胜列同时显示市场概率与模型概率；上方说明“市场在上、模型在下”
- 串关：不同比赛生成组合，联合概率/赔率相乘，集中前 2~3 组，不铺满
- 混合：70% 单关（最多 2 场）+ 30% 2串1 或 3串1
- 统一引擎：上方资金方案与下方资金规划共用同一份方案，风险档位、本金上限、熔断和蒙特卡洛都作用于同一结果
- Python 权威实现：`engine/optimizer.py`；MCP 工具：`generate_portfolio`
- 前端是同一算法的浏览器版本（纯静态页面无法直接调用 Python）
- 金额按 2 元整数倍分配；未分配金额显示“保留资金（未达最佳击球区）”
- 防爆仓过滤：单场 EV >30%、模型概率比市场高 >15pp、或赔率 >5.0 且模型概率 ≤30%，直接过滤不推荐

风险档位定义在 `engine/risk.py`，前端镜像在 `index.html`：

- 保守：1/4 凯利，单场 ≤3%，单日 ≤15%
- 均衡：1/2 凯利，单场 ≤5%，单日 ≤30%
- 激进：全额凯利（封顶），单场 ≤10%，单日 ≤50%
- 熔断：当日亏损、当前回撤、连续亏损达到档位阈值时拒绝生成新方案

## 赛果结算与 ROI

- 实际下注写入 `data/ledger.csv`：`date,match_id,home_team,away_team,outcome,odds,stake,result,source,mode,note,closing_odds`
- `result` 支持 `win / loss / void / pending`
- 运行 `python engine/settlement.py` 生成 `web/public/data/ledger.json`
- 页面显示已结算笔数、ROI、盈亏、胜率、当前回撤、连败、CLV
- 熔断读取该账本；没有已结算记录时不会触发
- 可直接追加：`python engine/settlement.py --add 2026-12-09 2043342 home 2.40 20 win`

## 过滤审计与自动结算

- `python engine/audit_filters.py` 生成 `data/filter_audit.csv` 和 `web/public/data/filter_audit.json`
- 记录每个方向的模型/市场概率、EV、Edge、过滤原因、下注赔率
- `python engine/settle_results.py` 自动从 ESPN 拉赛果，回填：
  - `actual_result`
  - `closing_odds`
  - `clv`
- 竞彩收盘线：定时运行 `run_snapshot.bat`（Windows 任务计划程序，建议赛前 60/30/10 分钟）
- 快照写入 `data/odds_snapshots.csv`；`engine/update_closing.py` 只使用 `is_closing=1` 的快照回填 CLV
- 历史竞彩赔率没有公开归档；历史回测使用 football-data.co.uk 的 B365/收盘赔率作为代理，实盘 CLV 使用竞彩快照
- 被过滤单和候选单都会保留，便于回看阈值是否误杀
- 页面“过滤审计”面板显示候选/过滤数量、已结算命中数、CLV 平均
- 历史审计：`python engine/audit_history.py`，当前 13,596 个方向；候选 948 个 ROI -6.0%，过滤 12,648 个 ROI -7.1%
- 这份审计说明当前模型候选在历史样本上还没有稳定正收益，不能把过滤当作盈利保证
- 自动结算也支持 `data/ledger.csv` 中 `pending` 的真实下注
- 运行 `python run_local.py` 时会自动执行审计与结算步骤

## 体彩 TTG 手动录单

- 每场比赛点“录单”，输入实体店 0/1/2/3/4/5/6/7+ 总进球赔率
- 用本场泊松分布概率计算每个数字的真实 EV
- 风控：概率 <20% 或赔率 >6.00 的选项直接拦截
- 概率 <30% 的选项即使正 EV，单注投入最多 2 元
- 被拦截选项显示灰色和“极端小概率事件，风控已拦截，不建议重仓”
- 自动标记最高 EV 数字，并按当前本金/风险档位给出建议投入
- 未录入真实赔率时只展示“本场最可能进球数”，不生成虚假正 EV
- 后端对应函数：`engine.optimizer.evaluate_exact_goals()`

## 大小球 2.5 双核

- `engine/totals.py` 用 Dixon-Coles 的 λ 计算总进球 0/1/2/3/4/5/6/7+ 概率
- 累加得到大 2.5 / 小 2.5 概率，并输出精准进球数最高项
- 赔率优先抓 ESPN/DraftKings；取不到时使用模型公平赔率并标记 `model_fair`
- `optimizer.py` 不再把大/小 2.5 放进资金方案；国内体彩无直接选项且拆票成本高
- 资金方案只保留胜平负；精准进球数必须由用户手动录入真实 TTG 赔率且 EV>0 才进入
- 前端表格保留“大小球 2.5”概率展示，但不再生成购买推荐
- 体彩翻译：
  - 小 2.5 = 总进球 0、1、2
  - 大 2.5 = 总进球 3、4、5、6、7+
  - 精准进球数 = 直接买对应总进球数（仅手动录单）

## 聪明钱 / CLV

- `python engine/smart_money.py --snapshot --signals`：记录当前赔率并生成资金异动信号
- 记录字段：开盘、赛前 2 小时、主胜赔率变化
- 主胜赔率从开盘到赛前 2 小时跌幅 ≥10%：生成“主胜资金异动”跟单标签
- 前端显示橙色“🔥 主胜资金异动”标签和验证仓跟单卡片
- 历史回测：`python engine/smart_money.py --backtest`
  - 使用 `history_matches.csv` 开盘/收盘价（收盘作为赛前价格代理）
  - 只买主胜跌幅 ≥10% 的比赛
  - 当前结果：412 个信号，胜率 33.3%，ROI -9.89%，最终 665.82 元
  - **当前仍为负收益，严禁实盘**

## CLV 收盘线价值

- `pipeline.py` 每次抓取后追加 `data/odds_history.csv` 快照
- `engine/clv_analyzer.py` 比对同场最早/最新赔率，跌幅 ≥8% 标记聪明钱异动
- 输出 `web/public/data/clv_signals.json`
- 前端比赛表新增“资金异动”列，异动显示绿色 🔥
- `optimizer.py` 对异动方向增加资金优先级
- CLV 回测：`python engine/backtest.py --clv`

当前 CLV 回测：

```text
信号 643 场
胜率 26.7%
ROI -26.24%
最终本金 48.71 元
```

结论：CLV 异动单买历史仍为负收益，不能实盘。

## Git 安全与 SSL

如果 `git fetch` 报 SSL 错误：

```powershell
git config --global http.sslBackend openssl
git fetch origin
```

不要把 PAT 明文写进 remote URL。推荐：

```powershell
git remote set-url origin https://github.com/lichengzhi818/footballskill.git
git config --global credential.helper manager
```

下次 push 会由 Git Credential Manager 安全保存凭据；也可以改用 SSH：

```powershell
git remote set-url origin git@github.com:lichengzhi818/footballskill.git
```

## 本地运行

```powershell
pip install -r requirements.txt
```

日常更新直接双击 `run_local.bat`，或：

```powershell
python run_local.py              # 抓取 + 导出 + commit + push
python run_local.py --no-git     # 只抓取/导出
python run_local.py --no-push    # 提交但不推送
```

`run_local.bat` 会自动选择已安装 `httpx` 的 Python，并保留窗口显示错误。

手动调试：

```powershell
python engine/pipeline.py --date today
python engine/export.py
python engine/settlement.py
python -m http.server 8000 --directory web/public
# http://127.0.0.1:8000/
```

## 单文件离线版

```powershell
python engine/standalone.py   # 生成 football-dashboard.html，可双击打开
```

## 测试

```powershell
python tests/test_pipeline_date.py
python tests/test_single.py
python tests/test_form.py
python tests/test_ml.py
python tests/test_settlement_dashboard.py
python tests/test_predictor.py
python tests/test_news.py
python tests/test_gate.py
python tests/test_history.py
python tests/test_optimizer.py
python tests/test_audit.py
python tests/test_settlement.py
python tests/test_signals.py
python tests/test_end_to_end.py
```

`test_pipeline_date.py` 覆盖“当天 + 次日 08:00 前”的竞彩业务日窗口；其余测试覆盖资金、结算、伤停角色与端到端。
