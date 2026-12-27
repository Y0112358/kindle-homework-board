#!/bin/sh
# KUAL — Start Homework Board
# 背景啟動 /mnt/us/dashboard/update.sh，並把 PID 記錄到 /tmp/board.pid
# 若已有舊的 update.sh 在執行（例如先前的測試），會先結束它再啟動最新版。

SCRIPT="/mnt/us/dashboard/update.sh"
PID_FILE="/tmp/board.pid"
GUARD_PID_FILE="/tmp/board_guard.pid"
EXIT_FLAG="/tmp/board_exit_request"
TOUCH_FLAG="/tmp/board_touch_event"
LOG_FILE="/mnt/us/dashboard/update.log"

log_start() {
    printf '[%s] start.sh: %s\n' "$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null)" "$*" >> "$LOG_FILE" 2>/dev/null
}

stop_existing() {
    p="$1"
    [ -n "$p" ] || return 0
    if kill -0 "$p" 2>/dev/null; then
        log_start "結束殘留的 update.sh（pid $p）"
        kill "$p" 2>/dev/null
        sleep 2
        kill -9 "$p" 2>/dev/null
    fi
}

stop_board_guard() {
    p="$1"
    [ -n "$p" ] || return 0
    if kill -0 "$p" 2>/dev/null; then
        kill "$p" 2>/dev/null
        sleep 1
        kill -9 "$p" 2>/dev/null
    fi
}

log_start "收到 KUAL 啟動請求"

if [ ! -f "$SCRIPT" ]; then
    log_start "找不到 $SCRIPT"
    echo "Homework Board: $SCRIPT not found"
    { /usr/sbin/eips 8 20 "  Homework Board: update.sh not found  " || /usr/bin/eips 8 20 "  Homework Board: update.sh not found  "; } >/dev/null 2>&1
    exit 1
fi

# 結束任何殘留的舊 update.sh（PID 檔 + ps 掃描雙重保險）
if [ -f "$PID_FILE" ]; then
    stop_existing "$(cat "$PID_FILE" 2>/dev/null)"
    rm -f "$PID_FILE"
fi
for p in $(ps 2>/dev/null | awk '/\/mnt\/us\/dashboard\/update\.sh/ && !/awk/ {print $1}'); do
    [ "$p" = "$$" ] || stop_existing "$p"
done

# 結束殘留的 board_guard（會自動釋放觸控／電源鍵 grab），清除舊的退出旗標
if [ -f "$GUARD_PID_FILE" ]; then
    stop_board_guard "$(cat "$GUARD_PID_FILE" 2>/dev/null | tr -d ' \r\n')"
    rm -f "$GUARD_PID_FILE"
fi
for p in $(ps 2>/dev/null | awk '/board_guard/ && !/awk/ {print $1}'); do
    stop_board_guard "$p"
done
rm -f "$EXIT_FLAG" "$TOUCH_FLAG"

[ -f /mnt/us/bin/board_guard ] && chmod +x /mnt/us/bin/board_guard 2>/dev/null

mkdir -p /mnt/us/dashboard 2>/dev/null

# 先停用螢幕保護程式，避免啟動瞬間被待機畫面覆蓋
lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1

# 背景啟動；update.sh 會自行寫入 /mnt/us/dashboard/update.log
/bin/sh "$SCRIPT" >/dev/null 2>&1 &
NEW_PID=$!
echo "$NEW_PID" > "$PID_FILE"
log_start "已啟動 update.sh（pid $NEW_PID）"
echo "Homework Board started (PID $NEW_PID)"
exit 0
