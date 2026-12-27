#!/bin/sh
# KUAL — Stop Homework Board
# 依 /tmp/board.pid 終止 update.sh 並恢復系統正常運作（供充電、除錯或退出看板模式）

PID_FILE="/tmp/board.pid"
GUARD_PID_FILE="/tmp/board_guard.pid"
EXIT_FLAG="/tmp/board_exit_request"
TOUCH_FLAG="/tmp/board_touch_event"
stopped=0

kill_pid() {
    p="$1"
    [ -n "$p" ] || return 0
    if kill -0 "$p" 2>/dev/null; then
        kill "$p" 2>/dev/null
        sleep 1
        kill -9 "$p" 2>/dev/null
        stopped=1
    fi
}

if [ -f "$PID_FILE" ]; then
    kill_pid "$(cat "$PID_FILE" 2>/dev/null)"
    rm -f "$PID_FILE"
fi

# 保險：清除任何殘留的 update.sh 程序（剛好由 start.sh 啟動但 PID 檔遺失時）
for p in $(ps 2>/dev/null | awk '/\/mnt\/us\/dashboard\/update\.sh/ && !/awk/ {print $1}'); do
    [ "$p" = "$$" ] || kill_pid "$p"
done

# 結束看板輸入守衛（停止 update.sh 時 on_signal 已嘗試清理；這裡再保險一次）
if [ -f "$GUARD_PID_FILE" ]; then
    gp=$(cat "$GUARD_PID_FILE" 2>/dev/null | tr -d ' \r\n')
    if [ -n "$gp" ] && kill -0 "$gp" 2>/dev/null; then
        kill "$gp" 2>/dev/null
        sleep 1
        kill -9 "$gp" 2>/dev/null
    fi
    rm -f "$GUARD_PID_FILE"
fi
for p in $(ps 2>/dev/null | awk '/board_guard/ && !/awk/ {print $1}'); do
    kill "$p" 2>/dev/null
done
rm -f "$EXIT_FLAG" "$TOUCH_FLAG"

# 終止可能仍卡在 rtcwake 的子程序，並清除喚醒鬧鐘
for p in $(ps 2>/dev/null | awk '/rtcwake/ && !/awk/ {print $1}'); do
    kill "$p" 2>/dev/null
done
( echo 0 > /sys/class/rtc/rtc1/wakealarm ) 2>/dev/null

# 恢復系統正常運作：重新啟用 Pillow／螢幕保護程式並重繪書庫首頁
lipc-set-prop com.lab126.pillow disableEnablePillow enable >/dev/null 2>&1
lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1
lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1

if [ "$stopped" = "1" ]; then
    echo "Homework Board stopped"
else
    echo "Homework Board was not running"
fi
exit 0
