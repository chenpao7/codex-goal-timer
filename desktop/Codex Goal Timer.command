#!/bin/bash
# codex-goal-timer 桌面入口：双击后依次问「时间」「目标」「目录」，然后交给常驻 server 定时。
set -u

HERE="$(cd "$(dirname "$0")" && pwd)"
PY="$HERE/../codex_goal_timer.py"
DEFAULT_CWD="${CODEX_GOAL_DEFAULT_CWD:-$HOME}"

[ -f "$PY" ] || { osascript -e 'display dialog "找不到 codex_goal_timer.py（应在本目录上一级）" buttons {"好"} default button 1 with icon stop'; exit 1; }

ask() { osascript -e "display dialog \"$1\" default answer \"$2\" with title \"codex-goal-timer\" buttons {\"取消\", \"下一步\"} default button \"下一步\"" 2>/dev/null; }
# 返回格式：button returned:下一步, text returned:xxx
field() { printf '%s' "$1" | sed -n 's/.*text returned:\(.*\)$/\1/p'; }

R1="$(ask "多久之后开始？支持 3h / 90m / 45（秒）/ 2026-12-03 09:00" "3h")" || exit 1
WHEN="$(field "$R1")"
[ -n "$WHEN" ] || exit 1

R2="$(ask "目标（等价于 TUI 里的 /goal ...）" "")" || exit 1
GOAL="$(field "$R2")"
[ -n "$GOAL" ] || { osascript -e 'display dialog "目标不能为空" buttons {"好"} default button 1 with icon stop'; exit 1; }

R3="$(ask "在哪个目录里跑？" "$DEFAULT_CWD")" || exit 1
CWD="$(field "$R3")"
[ -d "$CWD" ] || { osascript -e 'display dialog "目录不存在：" '"$CWD"' buttons {"好"} default button 1 with icon stop'; exit 1; }

if printf '%s' "$WHEN" | grep -qE '^[0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}(:[0-9]{2})?$'; then
  OUT="$(python3 "$PY" schedule --at "$WHEN" --goal "$GOAL" --cwd "$CWD" 2>&1)"
else
  OUT="$(python3 "$PY" schedule --delay "$WHEN" --goal "$GOAL" --cwd "$CWD" 2>&1)"
fi

if printf '%s' "$OUT" | grep -q '"ok": true'; then
  osascript -e 'display notification "定时任务已排队" with title "codex-goal-timer"' >/dev/null 2>&1
  osascript -e 'display dialog "已排队：'"$WHEN"' 后执行\n\n'"$(printf '%s' "$GOAL" | sed 's/"/\\"/g' | cut -c1-120)"'" buttons {"好"} default button 1 with title "codex-goal-timer"' >/dev/null 2>&1
else
  osascript -e 'display dialog "提交失败：\n'"$(printf '%s' "$OUT" | sed 's/"/\\"/g' | cut -c1-400)"'" buttons {"好"} default button 1 with icon stop' >/dev/null 2>&1
fi
