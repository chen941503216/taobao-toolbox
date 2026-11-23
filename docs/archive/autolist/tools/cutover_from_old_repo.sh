#!/bin/bash
# 从旧仓库 ~/电商工具箱 切到本仓库：把运行台账/状态表复制过来（2026-11-09）。
# 台账是防重复发布的依据（哪些品已发、宝贝ID、结果不明待对账），切换前必须带过来。
#
# 用法（先确认旧仓库里没有任何跑批程序在跑）：
#   bash tools/cutover_from_old_repo.sh          # 只列出要复制的文件
#   bash tools/cutover_from_old_repo.sh --apply  # 真的复制
# 本仓库已有同名台账时不覆盖，直接停下（避免把新数据盖成旧的）。
set -euo pipefail
OLD="$HOME/电商工具箱/scripts"
NEW="$(cd "$(dirname "$0")/.." && pwd)/scripts"
FILES=(publish_ledger.jsonl preupload_ledger.jsonl detail_ledger.jsonl pipeline_manifest.jsonl pipeline_events.jsonl)

if pgrep -fl "publish_real|preupload|pipeline.py|collect_detail|collect_from_hlg" >/dev/null; then
  echo "有跑批程序还在跑，先停下再切换："; pgrep -fl "publish_real|preupload|pipeline.py|collect_detail|collect_from_hlg"; exit 1
fi
for f in "${FILES[@]}"; do
  [ -f "$OLD/$f" ] || { echo "旧仓库没有 $f，跳过"; continue; }
  if [ -e "$NEW/$f" ]; then echo "本仓库已有 $f，不覆盖，停下"; exit 1; fi
  echo "$f  $(wc -l < "$OLD/$f" | tr -d ' ') 行"
done
if [ "${1:-}" != "--apply" ]; then echo "（只列清单；加 --apply 才复制）"; exit 0; fi
for f in "${FILES[@]}"; do [ -f "$OLD/$f" ] && cp -p "$OLD/$f" "$NEW/$f"; done
echo "已复制。之后只在本仓库跑批，旧仓库不要再跑（两边台账会分叉，可能重复发布）。"
