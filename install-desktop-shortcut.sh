#!/usr/bin/env bash
# 把桌面入口挂到 ~/Desktop（符号链接，不复制，改了脚本立即生效）。
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
SRC="$HERE/desktop/Codex Goal Timer.command"
DST="$HOME/Desktop/Codex Goal Timer.command"

chmod +x "$SRC" "$HERE/codex_goal_timer.py"
ln -sfn "$SRC" "$DST"
echo "已创建：$DST -> $SRC"
echo "双击它，依次输入「时间」「目标」「目录」即可。"
