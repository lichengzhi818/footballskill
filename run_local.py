"""本地抓取 + 导出 + 提交 + 推送（Windows 双击 run_local.bat 即可）。

流程：
    1. python engine/pipeline.py --date today
    2. python engine/export.py
    3. python engine/settlement.py
    4. git add / commit / pull --rebase / push

可选：
    python run_local.py --no-git   只抓取和导出，不提交
    python run_local.py --no-push  提交但不推送
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
TODAY_JSON = ROOT / "web" / "public" / "data" / "today.json"


def run(command: list[str], *, check: bool = True) -> subprocess.CompletedProcess:
    print("\n[run] " + " ".join(command), flush=True)
    return subprocess.run(command, cwd=ROOT, check=check)


def main() -> int:
    parser = argparse.ArgumentParser(description="本地竞彩抓取与发布")
    parser.add_argument("--no-git", action="store_true", help="只抓取/导出，不提交")
    parser.add_argument("--no-push", action="store_true", help="提交但不推送")
    args = parser.parse_args()

    print("=" * 60)
    print("footballskill 本地更新")
    print("=" * 60)

    run([sys.executable, "engine/snapshot_odds.py"])
    # 先结算昨日推单，再抓今天，避免今天的比赛污染昨日账本。
    run([sys.executable, "engine/settlement.py"])
    pipeline_command = [
        sys.executable, "engine/pipeline.py", "--date", "today", "--predict",
    ]
    if os.environ.get("DEEPSEEK_API_KEY", "").strip():
        pipeline_command.append("--news")
    else:
        print("\n[skip] DEEPSEEK_API_KEY 未设置，跳过赛前 AI 情报（不影响赔率）")
    run(pipeline_command)
    run([sys.executable, "engine/export.py"])
    run([sys.executable, "engine/record_plan.py", "--scheme", "balanced"])
    run([sys.executable, "engine/audit_filters.py"])
    run([sys.executable, "engine/update_closing.py"])
    run([sys.executable, "engine/settle_results.py"])
    run([sys.executable, "engine/settlement.py"])
    run([sys.executable, "engine/confidence_calibration.py"])
    run([sys.executable, "engine/gate.py"])

    try:
        rows = json.loads(TODAY_JSON.read_text(encoding="utf-8"))
        print(f"\n已生成 {len(rows)} 场：web/public/data/today.json")
        for row in rows[:12]:
            print(f"  {row.get('match_id')}  {row.get('home_team')} vs {row.get('away_team')}  "
                  f"[{row.get('market_source') or '?'}]")
    except Exception as exc:
        print(f"读取 today.json 失败：{exc}")
        return 1

    if args.no_git:
        print("\n--no-git：跳过 git 操作。")
        return 0

    git = shutil.which("git")
    if not git:
        bundled = ROOT / ".tools" / "mingit" / "cmd" / "git.exe"
        if bundled.is_file():
            git = str(bundled)
    if not git:
        print("找不到 git，请先安装 Git for Windows 并加入 PATH。")
        return 1

    paths = [
        "web/public/data",
        "data/odds.csv",
        "data/ledger.csv",
        "data/pipeline_meta.json",
        "data/filter_audit.csv",
        "data/odds_snapshots.csv",
        "web/public/data/filter_audit.json",
        "output/probabilities.csv",
    ]
    run([git, "add", *paths])

    status = subprocess.run(
        [git, "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True
    ).stdout.strip()
    if not status:
        print("\n没有数据变化，跳过提交。")
    else:
        stamp = datetime.now().strftime("%Y-%m-%d %H:%M")
        run([git, "commit", "-m", f"chore: local odds update {stamp}"])

    if args.no_push:
        print("\n--no-push：跳过推送。")
        return 0

    # 远端可能已有 CI 自动提交，先 rebase 再推，避免 non-fast-forward。
    run([git, "fetch", "origin"])
    run([git, "pull", "--rebase", "--autostash", "origin", "main"])
    run([git, "push", "origin", "HEAD:main"])
    print("\n完成：已推送到 GitHub，Pages 工作流会自动部署。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
