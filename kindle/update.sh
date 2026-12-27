#!/bin/sh
#
# Kindle Paperwhite 1 (EY21, 韌體 5.6.1.1) 每日作業與課表看板更新腳本
#
# 單次週期：
#   0. 啟動時（KUAL 關閉後）先以 eips 顯示快取的 board_cur.png，不必等 Wi-Fi 就有畫面
#   1. 啟用 Wi-Fi 並等待連線（最多 60 秒，逾時保留現有畫面）
#   2. 以靜態編譯的 curl 下載 board.png，並利用 HTTP Date 標頭校準時鐘
#   3. 驗證 PNG 檔頭與大小 → 比對 md5（有變更或每 4 次定期全刷才 eips 刷圖）
#   4. 透過 GAS Web App 回報當下電量（伺服器時間即看板顯示的 Sync 時間）
#   5. 關閉 Wi-Fi，依台灣時間計算睡眠秒數後 rtcwake 休眠
#   6. 看板模式期間由 /mnt/us/bin/board_guard 獨佔觸控與電源鍵（EVIOCGRAB）：
#      觸控完全無反應；按電源鍵寫入 /tmp/board_exit_request，本腳本結束看板模式並恢復 Kindle 介面
#
# 前置假設：
#   * 已越獄、安裝 KUAL 與 MRPI
#   * 已置入 ARM (armel) 靜態編譯且支援 TLS 1.2+ 的 curl 於 /mnt/us/bin/curl
#   * 已置入 ARM 靜態編譯的 board_guard 於 /mnt/us/bin/board_guard（原始碼 kindle/tools/board_guard.c）
#   * 本檔放置於 /mnt/us/dashboard/update.sh 且可執行（chmod +x）
#
# 圖檔直接由看板 GitHub 專案（公開儲存庫）的 board-assets 分支提供，
# 不需要任何網站或 GitHub Pages（raw.githubusercontent.com 的快取約 5 分鐘）。
# 安裝後請把下方 BOARD_URL 的 REPLACE_GITHUB_OWNER / REPLACE_GITHUB_REPO /
# REPLACE_WITH_16_CHAR_TOKEN 換成實際值（TOKEN = GitHub Secret BOARD_PATH_TOKEN），
# 並把 REPORT_URL 的 REPLACE_WEB_APP_URL / REPLACE_CSV_TOKEN 換成 GAS Web App 網址
# 與指令碼屬性 CSV_TOKEN（Sync 時間與電量由雲端渲染在圖片底部狀態列）。

# ===== 變數定義 =======================================================
BOARD_URL="https://raw.githubusercontent.com/REPLACE_GITHUB_OWNER/REPLACE_GITHUB_REPO/board-assets/kindle/REPLACE_WITH_16_CHAR_TOKEN/board.png"
REPORT_URL="REPLACE_WEB_APP_URL?action=report&key=REPLACE_CSV_TOKEN"
CURL_BIN="/mnt/us/bin/curl"
CA_BUNDLE="/mnt/us/bin/ca-bundle.crt"   # 現代根憑證包（Kindle 內建憑證過舊，需 --cacert 指定）
IMG_TMP="/tmp/board_new.png"
IMG_CUR="/mnt/us/dashboard/board_cur.png"
HEADER_TMP="/tmp/board_headers.txt"
BOARD_GUARD_BIN="/mnt/us/bin/board_guard"
# =====================================================================

SCRIPT_VERSION="v2.7.4-power-exit-2"
STATE_DIR="/mnt/us/dashboard"
LOG_FILE="$STATE_DIR/update.log"
PID_FILE="/tmp/board.pid"
GUARD_PID_FILE="/tmp/board_guard.pid"
GUARD_LOG="$STATE_DIR/board_guard.log"
EXIT_FLAG="/tmp/board_exit_request"
TOUCH_FLAG="/tmp/board_touch_event"

# 由 main() 在啟動時自動解析的系統工具路徑（KUAL 背景程序的 PATH 不含 /usr/sbin）
EIPS_BIN=""
GASGAUGE_BIN=""
BOARD_GUARD=""

# 台灣時區（POSIX TZ 格式：CST-8 = UTC+8，無日光節約）
TZ_TW="CST-8"

FORCE_REFRESH_EVERY=4   # 連續幾次內容未變仍強制全刷一次（除殘影）
STARTUP_DRAW_DELAY=4    # 啟動後稍等 KUAL 關閉並重繪書庫畫面，再用 eips 顯示快取看板
POST_DRAW_REDRAW_DELAY=20  # 顯示看板後等 20 秒再重新 eips -g 一次，覆蓋 Kindle 狀態列更新黑條
DRAWN_THIS_CYCLE=0      # 本輪是否顯示過看板（下載更新或啟動快取）
WIFI_WAIT_SEC=60        # 等待 Wi-Fi 取得 IP 的上限秒數（關閉後重新啟用無線約需 20～40 秒）
WIFI_POLL_SEC=2         # 輪詢間隔秒數
CURL_MAX_TIME=20        # curl --max-time 秒數
MIN_PNG_BYTES=5000      # 小於此大小的檔案視為無效

# ===== 日誌 ===========================================================

log() {
    printf '[%s] %s\n' "$(date '+%Y-%m-%d %H:%M:%S' 2>/dev/null)" "$*" >> "$LOG_FILE" 2>/dev/null
}

rotate_log() {
    # 避免 log 無限成長：超過約 200KB 時只保留最後 400 行
    if [ -f "$LOG_FILE" ]; then
        local size
        size=$(wc -c < "$LOG_FILE" 2>/dev/null | tr -d ' ')
        case "$size" in
            ''|*[!0-9]*) return 0 ;;
        esac
        if [ "$size" -gt 200000 ]; then
            tail -n 400 "$LOG_FILE" > "$LOG_FILE.tmp" 2>/dev/null && mv "$LOG_FILE.tmp" "$LOG_FILE" 2>/dev/null
        fi
    fi
}

# ===== Wi-Fi ==========================================================

wifi_on() {
    lipc-set-prop com.lab126.cmd wirelessEnable 1 >/dev/null 2>&1
}

wifi_off() {
    lipc-set-prop com.lab126.cmd wirelessEnable 0 >/dev/null 2>&1
}

wifi_connected() {
    ifconfig wlan0 2>/dev/null | grep -q "inet addr"
}

# USB 接電腦或接充電器時（isCharging=1）暫停更新與休眠，讓裝置可正常操作與掛載 USB
is_charging() {
    local chg
    chg=$(lipc-get-prop com.lab126.powerd isCharging 2>/dev/null | tr -d ' \r\n')
    [ "$chg" = "1" ] || [ "$chg" = "true" ]
}

# 依序嘗試候選路徑，回傳第一個可用者（絕對路徑或 PATH 中的指令）
resolve_bin() {
    local c
    for c in "$@"; do
        case "$c" in
            /*)
                if [ -x "$c" ]; then printf '%s\n' "$c"; return 0; fi
                ;;
            *)
                if command -v "$c" >/dev/null 2>&1; then command -v "$c"; return 0; fi
                ;;
        esac
    done
    return 1
}

eips_cmd() {
    [ -n "$EIPS_BIN" ] || return 1
    "$EIPS_BIN" "$@"
}

# ===== 看板模式輸入守衛（board_guard）與 UI 恢復 ======================

exit_requested() {
    [ -f "$EXIT_FLAG" ]
}

# 等待 N 秒，每秒檢查是否收到退出請求；收到回傳 1
wait_or_exit() {
    local remaining
    remaining="$1"
    while [ "$remaining" -gt 0 ]; do
        if exit_requested; then
            return 1
        fi
        sleep 1
        remaining=$((remaining - 1))
    done
    return 0
}

stop_board_guard() {
    local gp
    if [ -f "$GUARD_PID_FILE" ]; then
        gp=$(cat "$GUARD_PID_FILE" 2>/dev/null | tr -d ' \r\n')
        if [ -n "$gp" ] && kill -0 "$gp" 2>/dev/null; then
            kill "$gp" 2>/dev/null
            sleep 1
            kill -9 "$gp" 2>/dev/null
        fi
        rm -f "$GUARD_PID_FILE"
    fi
    for gp in $(ps 2>/dev/null | awk '/board_guard/ && !/awk/ {print $1}'); do
        kill "$gp" 2>/dev/null
    done
}

start_board_guard() {
    local gp latest
    stop_board_guard
    rm -f "$EXIT_FLAG" "$TOUCH_FLAG"
    : > "$GUARD_LOG" 2>/dev/null
    if [ -z "$BOARD_GUARD" ] || [ ! -x "$BOARD_GUARD" ]; then
        log "警告：找不到可執行的 board_guard（$BOARD_GUARD_BIN），觸控事件可能仍會被 framework 接收"
        return 1
    fi
    "$BOARD_GUARD" >/dev/null 2>>"$GUARD_LOG" &
    gp=$!
    echo "$gp" > "$GUARD_PID_FILE" 2>/dev/null
    sleep 1
    if kill -0 "$gp" 2>/dev/null; then
        log "看板輸入守衛已啟動（pid $gp，$BOARD_GUARD）：觸控已攔截、電源鍵可退出看板模式"
        if [ -s "$GUARD_LOG" ]; then
            latest=$(tail -n 1 "$GUARD_LOG" 2>/dev/null | tr -d '\r\n')
            [ -n "$latest" ] && log "守衛：$latest"
        fi
        return 0
    fi
    log "看板輸入守衛啟動失敗（pid $gp 已結束），請查看 $GUARD_LOG"
    rm -f "$GUARD_PID_FILE"
    return 1
}

ensure_board_guard() {
    local gp
    gp=$(cat "$GUARD_PID_FILE" 2>/dev/null | tr -d ' \r\n')
    if [ -n "$gp" ] && kill -0 "$gp" 2>/dev/null; then
        return 0
    fi
    log "偵測到看板輸入守衛未執行，重新啟動"
    start_board_guard
}

ui_suppress() {
    if lipc-set-prop com.lab126.pillow disableEnablePillow disable >/dev/null 2>&1; then
        log "已停用 Kindle Pillow 狀態列"
    else
        log "警告：無法停用 Pillow（disableEnablePillow 可能不支援）"
    fi
}

ui_restore() {
    local rc_pillow rc_ss rc_home
    lipc-set-prop com.lab126.pillow disableEnablePillow enable >/dev/null 2>&1
    rc_pillow=$?
    lipc-set-prop com.lab126.powerd preventScreenSaver 0 >/dev/null 2>&1
    rc_ss=$?
    lipc-set-prop com.lab126.appmgrd start app://com.lab126.booklet.home >/dev/null 2>&1
    rc_home=$?
    log "已恢復 Kindle 介面（Pillow enable rc=$rc_pillow、preventScreenSaver 0 rc=$rc_ss、回首頁 rc=$rc_home）"
}

exit_board_mode() {
    log "收到電源鍵退出請求：結束看板模式並恢復 Kindle 介面"
    stop_board_guard
    wifi_off
    ui_restore
    rm -f "$EXIT_FLAG" "$TOUCH_FLAG" "$PID_FILE" 2>/dev/null
    ( echo 0 > /sys/class/rtc/rtc1/wakealarm ) 2>/dev/null
    exit 0
}

wait_for_wifi() {
    local waited
    waited=0
    while [ "$waited" -lt "$WIFI_WAIT_SEC" ]; do
        if exit_requested; then
            return 2
        fi
        if wifi_connected; then
            return 0
        fi
        # 有時第一次 wirelessEnable 1 沒生效（wlan0 尚未出現），每 10 秒重送一次啟用指令
        if [ "$waited" -gt 0 ] && [ $((waited % 10)) -eq 0 ]; then
            wifi_on
        fi
        sleep "$WIFI_POLL_SEC"
        waited=$((waited + WIFI_POLL_SEC))
    done
    wifi_connected
}

# ===== 時鐘校準 =======================================================

# 把 HTTP Date 標頭 "Sat, 20 Dec 2026 10:30:00 GMT" 轉成 "2026-12-20 10:30:00"
parse_http_date() {
    local parsed day mon year tm m
    parsed=$(printf '%s\n' "$1" | sed -n 's/^[A-Za-z]*, *\([0-9][0-9]*\) *\([A-Za-z][A-Za-z][A-Za-z]\) *\([0-9][0-9][0-9][0-9]\) *\([0-9][0-9]:[0-9][0-9]:[0-9][0-9]\).*/\1 \2 \3 \4/p')
    [ -n "$parsed" ] || return 1
    set -- $parsed
    day="$1"
    mon="$2"
    year="$3"
    tm="$4"
    case "$mon" in
        Jan) m=01 ;;
        Feb) m=02 ;;
        Mar) m=03 ;;
        Apr) m=04 ;;
        May) m=05 ;;
        Jun) m=06 ;;
        Jul) m=07 ;;
        Aug) m=08 ;;
        Sep) m=09 ;;
        Oct) m=10 ;;
        Nov) m=11 ;;
        Dec) m=12 ;;
        *) return 1 ;;
    esac
    case "$day" in
        ?) day="0$day" ;;
    esac
    printf '%s-%s-%s %s\n' "$year" "$m" "$day" "$tm"
}

sync_clock_from_headers() {
    local date_hdr utc_time compact
    [ -f "$HEADER_TMP" ] || return 1
    # 重新導向時標頭檔會有多個 Date:，取最後一個（最終回應）
    date_hdr=$(grep -i '^date:' "$HEADER_TMP" 2>/dev/null | tail -n 1 | sed 's/^[Dd][Aa][Tt][Ee]:[[:space:]]*//' | tr -d '\r')
    [ -n "$date_hdr" ] || return 1
    utc_time=$(parse_http_date "$date_hdr") || return 1

    if date -u -s "$utc_time" >/dev/null 2>&1; then
        log "系統時鐘已校準為 $utc_time UTC"
        return 0
    fi

    # 後備：部分 BusyBox date 只接受緊湊格式 MMDDhhmmCCYY.ss
    compact=$(printf '%s' "$utc_time" | sed 's/^\([0-9][0-9][0-9][0-9]\)-\([0-9][0-9]\)-\([0-9][0-9]\) \([0-9][0-9]\):\([0-9][0-9]\):\([0-9][0-9]\)$/\2\3\4\5\1.\6/')
    if [ -n "$compact" ] && [ "$compact" != "$utc_time" ] && date -u -s "$compact" >/dev/null 2>&1; then
        log "系統時鐘已校準為 $utc_time UTC（緊湊格式）"
        return 0
    fi

    log "系統時鐘校準失敗（Date: $date_hdr）"
    return 1
}

# ===== 檔案驗證 =======================================================

# PNG 檔頭 8 bytes (\x89PNG\r\n\x1a\n) 的 md5（以 md5sum 比對，不依賴 BusyBox od 參數相容性）
PNG_SIG_MD5="e9dd2797018cad79186e03e8c5aec8dc"

png_header_md5() {
    # 注意：Kindle 的 BusyBox head 不支援 -c（會輸出空字串），一定要用 dd
    dd if="$1" bs=1 count=8 2>/dev/null | md5sum 2>/dev/null | cut -d' ' -f1
}

is_valid_png() {
    local f size sig
    f="$1"
    [ -f "$f" ] || return 1
    size=$(wc -c < "$f" 2>/dev/null | tr -d ' ')
    case "$size" in
        ''|*[!0-9]*) log "PNG 驗證失敗：無法取得檔案大小"; return 1 ;;
    esac
    if [ "$size" -le "$MIN_PNG_BYTES" ]; then
        log "PNG 驗證失敗：檔案太小（${size} bytes <= ${MIN_PNG_BYTES}）"
        return 1
    fi
    sig=$(png_header_md5 "$f")
    if [ "$sig" != "$PNG_SIG_MD5" ]; then
        log "PNG 驗證失敗：檔頭不符（md5=${sig:-空}，size=${size}）"
        return 1
    fi
    return 0
}

# ===== 回報電量與同步時間（GAS Web App） ==============================
# 看板底部狀態列的 Sync 時間與電量由雲端直接渲染在圖片上（方案 A）；
# Kindle 每次連網更新時回報當下電量給 GAS，GAS 記錄伺服器時間，
# 下次產圖時 workflow 讀取 status 端點並寫入 footer（電量為更新當時的值，非即時）。

report_battery() {
    local bat url out rc
    case "$REPORT_URL" in
        ""|*REPLACE_*)
            log "未設定 REPORT_URL（仍為預留值），略過電量回報"
            return 0
            ;;
    esac
    if [ ! -x "$CURL_BIN" ]; then
        log "找不到 curl，略過電量回報"
        return 0
    fi

    bat=""
    if [ -n "$GASGAUGE_BIN" ]; then
        bat=$("$GASGAUGE_BIN" -s 2>/dev/null | tr -d '% ')
    fi
    case "$bat" in
        ''|*[!0-9]*) log "無法取得有效電量（${bat:-空}），略過回報"; return 0 ;;
    esac
    if [ "$bat" -lt 0 ] || [ "$bat" -gt 100 ]; then
        log "電量數值超出範圍（${bat}），略過回報"
        return 0
    fi

    url="${REPORT_URL}&bat=${bat}"
    if [ -s "$CA_BUNDLE" ]; then
        out=$("$CURL_BIN" -sSL --max-time "$CURL_MAX_TIME" --cacert "$CA_BUNDLE" "$url" 2>&1)
    else
        out=$("$CURL_BIN" -sSL --max-time "$CURL_MAX_TIME" "$url" 2>&1)
    fi
    rc=$?
    if [ "$rc" -eq 0 ]; then
        log "已回報電量 ${bat}%（回應：${out}）"
    else
        log "回報電量失敗（curl 結束碼 $rc）：${out}"
    fi
}

# ===== 顯示圖片（eips 全刷並記錄結果） ================================

draw_board_image() {
    local img tag clear_out clear_rc out rc
    img="$1"
    tag="$2"
    clear_out=$(eips_cmd -c 2>&1)
    clear_rc=$?
    if [ "$clear_rc" -ne 0 ]; then
        log "eips -c 失敗（rc=$clear_rc，$tag）：${clear_out:-無輸出}"
    fi
    sleep 1
    out=$(eips_cmd -g "$img" 2>&1)
    rc=$?
    if [ "$rc" -eq 0 ]; then
        sleep 1
        DRAWN_THIS_CYCLE=1
        log "eips -g 顯示成功（$tag）：$img"
    else
        log "eips -g 顯示失敗（rc=$rc，$tag，EIPS_BIN=${EIPS_BIN:-未找到}）：${out:-無輸出}"
    fi
    return "$rc"
}

# 顯示看板後，Wi-Fi 開關會讓 Kindle framework 更新狀態列（畫面最左側黑條）。
# 等狀態變化穩定（20 秒）後再用 eips -g 重新顯示目前看板一次，把黑條覆蓋掉。
redraw_board_after_status_settle() {
    local out rc
    if [ "${DRAWN_THIS_CYCLE:-0}" != "1" ]; then
        return 0
    fi
    DRAWN_THIS_CYCLE=0
    if [ -z "$EIPS_BIN" ] || [ ! -f "$IMG_CUR" ]; then
        return 0
    fi
    log "等待 ${POST_DRAW_REDRAW_DELAY} 秒後重新顯示看板（覆蓋狀態列黑條）"
    if ! wait_or_exit "$POST_DRAW_REDRAW_DELAY"; then
        return 1
    fi
    out=$(eips_cmd -g "$IMG_CUR" 2>&1)
    rc=$?
    if [ "$rc" -eq 0 ]; then
        log "延遲重繪成功（$IMG_CUR）"
    else
        log "延遲重繪失敗（rc=$rc）：${out:-無輸出}"
    fi
}

# ===== 下載、驗證、刷新 ===============================================

process_download() {
    local rc err_line new_md5 cur_md5 need_refresh reason
    rm -f "$IMG_TMP" "$HEADER_TMP" "$STATE_DIR/curl_error.log"

    if [ -s "$CA_BUNDLE" ]; then
        "$CURL_BIN" -sSL --max-time "$CURL_MAX_TIME" --cacert "$CA_BUNDLE" -D "$HEADER_TMP" -o "$IMG_TMP" "$BOARD_URL" 2> "$STATE_DIR/curl_error.log"
    else
        "$CURL_BIN" -sSL --max-time "$CURL_MAX_TIME" -D "$HEADER_TMP" -o "$IMG_TMP" "$BOARD_URL" 2> "$STATE_DIR/curl_error.log"
    fi
    rc=$?
    if [ "$rc" -ne 0 ]; then
        err_line=$(head -n 2 "$STATE_DIR/curl_error.log" 2>/dev/null | tr '\n' ' ')
        log "下載看板圖片失敗（curl 結束碼 $rc）：$err_line"
        rm -f "$IMG_TMP"
        return 1
    fi

    # 保留一份下載原始檔供檢查（是否下載成功、格式是否正確），不論驗證結果都留著
    cp -f "$IMG_TMP" "$STATE_DIR/last_download.bin" 2>/dev/null

    sync_clock_from_headers

    if ! is_valid_png "$IMG_TMP"; then
        log "下載檔案未通過 PNG 驗證，保留現有畫面"
        rm -f "$IMG_TMP"
        return 1
    fi
    log "看板 PNG 驗證通過（$(wc -c < "$IMG_TMP" 2>/dev/null | tr -d ' ') bytes）"

    new_md5=$(md5sum "$IMG_TMP" 2>/dev/null | cut -d' ' -f1)
    cur_md5=""
    [ -f "$IMG_CUR" ] && cur_md5=$(md5sum "$IMG_CUR" 2>/dev/null | cut -d' ' -f1)
    checks_since_refresh=$((checks_since_refresh + 1))

    if [ -z "$new_md5" ]; then
        log "無法計算 md5，略過本輪更新"
        checks_since_refresh=$((checks_since_refresh - 1))
        rm -f "$IMG_TMP"
        return 1
    fi

    need_refresh=0
    reason=""
    if [ "$new_md5" != "$cur_md5" ]; then
        need_refresh=1
        reason="內容變更"
    elif [ "${FORCE_FIRST_DRAW:-0}" = "1" ]; then
        need_refresh=1
        reason="首次下載強制繪製"
    elif [ "$checks_since_refresh" -ge "$FORCE_REFRESH_EVERY" ]; then
        need_refresh=1
        reason="每 ${FORCE_REFRESH_EVERY} 次定期全刷除殘影"
    fi

    if [ "$need_refresh" = "1" ]; then
        log "更新畫面（$reason）"
        if draw_board_image "$IMG_TMP" "下載更新"; then
            mv -f "$IMG_TMP" "$IMG_CUR"
            checks_since_refresh=0
            FORCE_FIRST_DRAW=0
        else
            log "保留舊圖，下一輪再試"
            rm -f "$IMG_TMP"
        fi
    else
        log "看板內容未變更（md5 $new_md5），無需重繪"
        rm -f "$IMG_TMP"
    fi
    return 0
}

# ===== 睡眠時間計算 ===================================================

compute_sleep_seconds() {
    local hm hour minute now_sec target next_hour next_min mode
    hm=$(TZ="$TZ_TW" date '+%H %M' 2>/dev/null)
    set -- $hm
    hour="${1:-0}"
    minute="${2:-0}"
    # 去除前導 0，避免 ash 以八進位解讀（例如 08）
    hour=${hour#0}
    minute=${minute#0}
    case "$hour" in ''|*[!0-9]*) hour=0 ;; esac
    case "$minute" in ''|*[!0-9]*) minute=0 ;; esac
    now_sec=$((hour * 3600 + minute * 60))

    # 更新時段 05:00–22:59：每 30 分鐘一次，喚醒時間對齊 :10 與 :40
    # 夜間 23:00–隔日 04:59：不更新，睡到隔日 05:10（讓 05:00 的雲端產圖先完成）
    if [ "$hour" -ge 5 ] && [ "$hour" -lt 23 ]; then
        if [ "$minute" -lt 10 ]; then
            next_hour=$hour
            next_min=10
        elif [ "$minute" -lt 40 ]; then
            next_hour=$hour
            next_min=40
        else
            next_hour=$((hour + 1))
            next_min=10
        fi
        if [ "$next_hour" -ge 23 ]; then
            # 22:40 之後到下一個 05:10 不更新
            mode="night"
            target=$((5 * 3600 + 10 * 60))
            SLEEP_SEC=$((86400 - now_sec + target))
        else
            mode="active"
            target=$((next_hour * 3600 + next_min * 60))
            SLEEP_SEC=$((target - now_sec))
        fi
    else
        # 23:00–04:59：不更新，睡到 05:10
        mode="night"
        target=$((5 * 3600 + 10 * 60))
        if [ "$hour" -ge 23 ]; then
            SLEEP_SEC=$((86400 - now_sec + target))
        else
            SLEEP_SEC=$((target - now_sec))
        fi
    fi

    if [ "$SLEEP_SEC" -lt 60 ]; then
        SLEEP_SEC=60
    fi

    log "休眠規劃：mode=$mode now=$(printf '%02d:%02d' "$hour" "$minute") sleep=${SLEEP_SEC}s"
}

# ===== 主迴圈 =========================================================

# 休眠到排程時間；收到電源鍵退出請求回傳 1，正常醒來（含 USB／充電）回傳 0
sleep_until_schedule() {
    local rtc_out rtc_rc sleep_start now elapsed
    while :; do
        if exit_requested; then
            return 1
        fi
        if is_charging; then
            return 0
        fi
        ensure_board_guard
        compute_sleep_seconds
        rm -f "$TOUCH_FLAG"
        sleep_start=$(date +%s 2>/dev/null)
        case "$sleep_start" in ''|*[!0-9]*) sleep_start=0 ;; esac
        rtc_out=$(rtcwake -d /dev/rtc1 -m mem -s "$SLEEP_SEC" 2>&1)
        rtc_rc=$?
        if [ "$rtc_rc" -eq 0 ]; then
            log "rtcwake 完成，裝置已醒來"
        else
            log "rtcwake -d /dev/rtc1 失敗（rc=$rtc_rc）：$rtc_out"
            rtc_out=$(rtcwake -m mem -s "$SLEEP_SEC" 2>&1)
            rtc_rc=$?
            if [ "$rtc_rc" -eq 0 ]; then
                log "rtcwake（系統預設 RTC）完成，裝置已醒來"
            else
                log "rtcwake（系統預設 RTC）失敗（rc=$rtc_rc）：$rtc_out；sleep 5 秒後重試"
                wait_or_exit 5 || return 1
                continue
            fi
        fi
        # 醒來後留 1 秒讓 board_guard 讀取喚醒事件並寫入退出／觸控旗標
        sleep 1
        if exit_requested; then
            return 1
        fi
        if is_charging; then
            log "休眠中被 USB／充電喚醒，回到待命迴圈"
            return 0
        fi
        now=$(date +%s 2>/dev/null)
        case "$now" in ''|*[!0-9]*) now="$sleep_start" ;; esac
        elapsed=$((now - sleep_start))
        if [ "$elapsed" -lt $((SLEEP_SEC - 60)) ]; then
            if [ -f "$TOUCH_FLAG" ]; then
                log "偵測到觸控喚醒（${elapsed} 秒 < 預計 ${SLEEP_SEC} 秒，觸控已由守衛攔截），不更新、重新休眠"
                rm -f "$TOUCH_FLAG"
            else
                log "偵測到電源鍵喚醒（${elapsed} 秒 < 預計 ${SLEEP_SEC} 秒），退出看板模式"
                return 1
            fi
            wait_or_exit 2 || return 1
            continue
        fi
        log "3 秒後進入下一輪"
        return 0
    done
}

on_signal() {
    log "收到終止訊號，結束看板更新迴圈 (pid $$)"
    wifi_off
    stop_board_guard
    ui_restore
    rm -f "$EXIT_FLAG" "$TOUCH_FLAG" "$PID_FILE" 2>/dev/null
    exit 0
}

main() {
    local chg_raw wlan_info wifi_rc

    mkdir -p "$STATE_DIR" 2>/dev/null
    echo "$$" > "$PID_FILE" 2>/dev/null
    log "===== update.sh 啟動 (pid $$，版本 $SCRIPT_VERSION) ====="
    rotate_log

    # 先攔截觸控與電源鍵（KUAL 關閉後到看板繪製前的空窗也不讓觸控傳到 framework）
    BOARD_GUARD=$(resolve_bin /mnt/us/bin/board_guard /usr/bin/board_guard /usr/sbin/board_guard board_guard) || BOARD_GUARD=""
    if [ -n "$BOARD_GUARD" ]; then
        log "board_guard 路徑：$BOARD_GUARD"
    fi
    start_board_guard

    # 停用螢幕保護程式，避免休眠期間被待機畫面覆蓋
    lipc-set-prop com.lab126.powerd preventScreenSaver 1 >/dev/null 2>&1

    if [ ! -x "$CURL_BIN" ]; then
        log "警告：找不到可執行的 curl：$CURL_BIN"
    else
        log "curl 版本：$("$CURL_BIN" -V 2>&1 | head -n 1)"
    fi

    # KUAL 背景程序的 PATH 只有 /usr/bin:/bin，系統工具常在 /usr/sbin → 逐一解析絕對路徑
    EIPS_BIN=$(resolve_bin eips /usr/sbin/eips /usr/bin/eips /bin/eips /sbin/eips /usr/local/bin/eips) || EIPS_BIN=""
    GASGAUGE_BIN=$(resolve_bin gasgauge-info /usr/bin/gasgauge-info /usr/sbin/gasgauge-info /bin/gasgauge-info) || GASGAUGE_BIN=""
    if [ -n "$EIPS_BIN" ]; then
        log "eips 路徑：$EIPS_BIN"
    else
        log "警告：找不到 eips（已嘗試 /usr/sbin/eips、/usr/bin/eips 等）"
    fi
    if [ -n "$GASGAUGE_BIN" ]; then
        log "gasgauge-info 路徑：$GASGAUGE_BIN"
    else
        log "警告：找不到 gasgauge-info"
    fi

    # 診斷用：記錄輸入裝置（power 鍵不在 evdev 時可從這裡查）
    if [ -r /proc/bus/input/devices ]; then
        cp /proc/bus/input/devices "$STATE_DIR/input_devices.txt" 2>/dev/null
        log "輸入裝置：$(ls /dev/input/event* 2>/dev/null | tr '\n' ' ')"
    fi

    checks_since_refresh=0
    CHARGING_IDLE=0
    LAST_CHG_RAW=""
    FORCE_FIRST_DRAW=1

    # 從 KUAL 啟動時，KUAL 關閉後會把畫面重繪回書庫；稍等片刻再停用 Pillow 並直接顯示快取看板，
    # 讓使用者不必等 Wi-Fi 下載（之後下載到相同圖片就不必再全刷；不同則會更新）。
    sleep "$STARTUP_DRAW_DELAY"
    ui_suppress
    if [ -n "$EIPS_BIN" ] && [ -f "$IMG_CUR" ]; then
        if is_valid_png "$IMG_CUR"; then
            if draw_board_image "$IMG_CUR" "啟動顯示快取"; then
                FORCE_FIRST_DRAW=0
                checks_since_refresh=0
            fi
        else
            log "快取看板 $IMG_CUR 未通過 PNG 驗證，改由下載後再繪製"
        fi
    else
        log "沒有可用的快取看板（EIPS_BIN=${EIPS_BIN:-未找到}），改由下載後再繪製"
    fi

    while :; do
        rotate_log
        if exit_requested; then
            exit_board_mode
        fi
        ensure_board_guard

        # 記錄充電／USB 狀態變化（診斷用）
        chg_raw=$(lipc-get-prop com.lab126.powerd isCharging 2>&1 | tr -d '\r\n')
        if [ "$chg_raw" != "$LAST_CHG_RAW" ]; then
            log "powerd isCharging=$chg_raw"
            LAST_CHG_RAW="$chg_raw"
        fi

        # USB 接電腦或接充電器時：不連網、不休眠，保持裝置可正常操作／掛載 USB
        if is_charging; then
            if [ "$CHARGING_IDLE" != "1" ]; then
                CHARGING_IDLE=1
                log "偵測到 USB／充電連線：暫停更新與休眠（拔除後自動恢復）"
            fi
            wait_or_exit 5 || exit_board_mode
            continue
        fi
        if [ "$CHARGING_IDLE" = "1" ]; then
            CHARGING_IDLE=0
            log "已拔除 USB／充電線：恢復看板更新迴圈"
        fi

        wifi_on
        wait_for_wifi
        wifi_rc=$?
        if [ "$wifi_rc" -eq 2 ] || exit_requested; then
            exit_board_mode
        fi
        if [ "$wifi_rc" -eq 0 ]; then
            log "Wi-Fi 已連線"
            process_download
            report_battery
        else
            wlan_info=$(ifconfig wlan0 2>/dev/null | tr '\n' ' ' | cut -c1-140)
            log "Wi-Fi 連線逾時（等待 ${WIFI_WAIT_SEC} 秒），保留現有畫面；wlan0: ${wlan_info:-無輸出}"
        fi
        wifi_off
        if exit_requested; then
            exit_board_mode
        fi
        # Wi-Fi 狀態變化後等 20 秒再重繪看板，覆蓋 Kindle 狀態列更新造成的左側黑條
        redraw_board_after_status_settle
        if exit_requested; then
            exit_board_mode
        fi

        # 更新途中若插上 USB／充電線，就不進入休眠，回到迴圈開頭待命
        if is_charging; then
            log "偵測到 USB／充電連線，本輪不快眠"
            continue
        fi

        if ! sleep_until_schedule; then
            exit_board_mode
        fi
        sleep 3
    done
}

trap on_signal TERM INT
trap '' HUP
main
