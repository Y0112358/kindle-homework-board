#!/bin/sh
# KUAL — Start Homework Board
# 背景啟動 /mnt/us/dashboard/update.sh，並把 PID 記錄到 /tmp/board.pid

SCRIPT="/mnt/us/dashboard/update.sh"
PID_FILE="/tmp/board.pid"
LOG_FILE="/mnt/us/dashboard/update.log"

echo "[$(date '+%Y-%m-%d %H:%M:%S')] start.sh: 收到 KUAL 啟動請求" >> "$LOG_FILE" 2>/dev/null

if [ ! -f "$SCRIPT" ]; then
    echo "[$(date '+%Y-%m-%d %H:%M:%S')] start.sh: 找不到 $SCRIPT" >> "$LOG_FILE" 2>/dev/null
    echo "Homework Board: $SCRIPT not found"
    eips 8 20 "  Homework Board: update.sh not found  " >/dev/null 2>&1
    exit 1
fi

if [ -f "$PID_FILE" ]; then
    OLD_PID=$(cat "$PID_FILE" 2>/dev/null)
    if [ -n "$OLD_PID" ] && kill -0 "$OLD_PID" 2>/dev/null; then
        echo "Homework Board is already running (PID $OLD_PID)"
        exit 0
    fi
    rm -f "$PID_FILE"
fi

mkdir -p /mnt/us/dashboard 2>/dev/null

# 先停用螢幕保護程式，避免啟動瞬間被待機畫面覆蓋
lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1

# 背景啟動；update.sh 會自行寫入 /mnt/us/dashboard/update.log
/bin/sh "$SCRIPT" >/dev/null 2>&1 &
NEW_PID=$!
echo "$NEW_PID" > "$PID_FILE"

echo "Homework Board started (PID $NEW_PID)"
exit 0
