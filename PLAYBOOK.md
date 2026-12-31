# Kindle 電子紙看板專案執行手冊（PLAYBOOK）

> 目的：把這個專案「怎麼跑起來、為什麼這樣設計、哪些地方踩過坑、下次同類專案如何重用」整理成一份可獨立閱讀的執行文件。
> 對應的安裝步驟與目前版面規格仍以 [README.md](README.md)、[SPEC_Layout_kindle.md](SPEC_Layout_kindle.md) 為準；完整變更歷史見 [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md)。

---

## 0. 一頁總覽

**成品**：閒置的 Kindle Paperwhite 1（EY21，韌體 5.6.1.1）變成一張低功耗的作業／行程看板。
Kindle 端不做資料處理，只負責：定時醒來 → 下載雲端 `board.png` → `eips` 顯示 → 回報電量 → `rtcwake` 休眠；看板模式期間攔截觸控，按電源鍵退出。

### 0.1 元件名稱與職責

| 名稱 | 技術 | 職責 |
| :--- | :--- | :--- |
| **DayPilot** | 外部 App＋Firebase Firestore `daypilot-608e2` | 行程、完成紀錄、準備物品、ToDo 的唯一來源 |
| **GAS 中控台** | Google Apps Script Web App＋Google Sheets | 提供手機管理網頁、CSV／report／status 端點、每整點與接續每 15 分鐘（:00／:15／:30／:45）把 DayPilot 同步進 Sheets，並在同步成功後自動 `workflow_dispatch` 觸發 Renderer 產圖；**不自行渲染圖片** |
| **Renderer（產圖器）** | GitHub Actions＋Python（Jinja2、resvg-py、Pillow） | 讀 GAS CSV、Open-Meteo、Kindle 狀態 → 產 `board.png` → 發佈到 `board-assets` 分支 |
| **Kindle 看板** | PW1＋`update.sh`＋KUAL＋`board_guard` | 定時抓圖、顯示、回報電量、休眠、攔截輸入、電源鍵退出 |

### 0.2 資料流

```text
DayPilot App ──Firestore save/main.fields.data（JSON 字串）──▶ GAS 中控台
                                                               │
手機瀏覽器 ──PIN──▶ GAS Web App（管理介面）                     │
                      │ google.script.run                       ▼
                      └──────────────▶ Google Sheets（Tasks／Schedule，整合匯流排）
                                                   │
                                                   │ action=csv&sheet=...&key=CSV_TOKEN
                                                   ▼
GitHub Actions（GAS 每整點／:15／:30／:45 自動 workflow_dispatch＋手動按鈕）
  ├─ Open-Meteo 天氣 → /tmp/weather.json
  ├─ GAS action=status → /tmp/kindle_status.json
  └─ render_board.py → /tmp/board.png（758×1024 L）→ board-assets 分支
                                                   │
                                                   ▼
                    Kindle：raw.githubusercontent.com 下載 → eips 顯示 → action=report 回報電量 → rtcwake 休眠
```

### 0.3 目前基準（2026-12-31）

- GAS 部署版本：**33**（`clasp` 專案綁在 `gas/`）
- Renderer：1024×758 橫式設計 → 758×1024 灰階、`BOARD_ROTATE=270`、`BOARD_LEFT_MARGIN=40`；22:30（含）切換明日行程／氣象
- Kindle 腳本：`update.sh` 標記 `v2.7.4-power-exit-2`；`board_guard` 靜態 ARM EABI5
- 自動測試：Node 21 項、Python 102 項
- 備份：`<workdir>/backups/` 下同時保留原始碼 zip 與 git bundle（見 §6.5）

---

## 1. 執行時序與更新頻率

| 時間（Asia/Taipei） | 執行者 | 行為 |
| :--- | :--- | :--- |
| 05:00–22:59 的整點與接續每 15 分鐘（:00／:15／:30／:45，最後 22:45） | GAS 時間觸發器 `syncDayPilot`（每分鐘觸發＋`dpScheduledSyncGate_` slot 閘門） | 讀 Firestore → 更新 `Schedule.periods/items`、`Tasks` 的 `dp_todo_` 列；**成功寫入後**由 `dpSyncEntry_` 呼叫 `codeMaybeDispatchScheduledBoard_()` 在該 15 分鐘時段自動 `workflow_dispatch` 一次看板產圖（未設定 GH 屬性則跳過；同步失敗不 dispatch） |
| 05:00–22:59 隨 GAS dispatch | GitHub Actions `kindle-board.yml` | 抓 CSV／天氣／Kindle 狀態 → 渲染 → 更新 `board-assets` 的 `board.png`（約 25–90 秒完成；已移除 GitHub schedule cron） |
| 05:10、05:40、…、22:40 | Kindle `update.sh` | 喚醒抓圖（延續每 30 分鐘省電設計；抓最近一次 :00／:30 已產出的 `board.png`，各有約 10 分鐘緩衝，避開 raw 快取與 workflow 延遲） |
| 22:30（含）之後 | Renderer 判斷 | 右欄標題由「今日行程」切為「明日行程」（氣象同步切換；週日 22:30 後為「下週一行程」）；22:29 仍為今日行程 |
| 22:40 之後 | Kindle | 直接睡到隔日 05:10（夜間不更新；22:30 與 22:45 的產圖皆為明日行程） |
| 23:00–04:59 | GAS 觸發器／自動 dispatch | 不同步、不產圖、不觸發 |
| 隨時 | GAS 網頁「重新整理」 | `refreshDayPilot` → `dpSyncEntry_(true)` 立即同步，不受時段限制；同步成功後 force 立即 `workflow_dispatch` 產圖（即使夜間或同 slot 已 dispatch） |
| 隨時 | GAS 網頁「立即更新看板」 | `triggerBoardRender` → GitHub `workflow_dispatch`，30 秒冷卻 |
| 充電／USB 連接時 | Kindle | `isCharging=1`：不連網、不休眠、每 5 秒待命（觸控仍被攔截）；拔線恢復 |

> 為什麼 Kindle 在 :10/:40 抓圖：Kindle 每 30 分鐘喚醒是省電設計；GAS 在 :00／:15／:30／:45 同步並 dispatch 產圖，Kindle 於 :10 抓 :00 的圖、:40 抓 :30 的圖，各有 10 分鐘緩衝可避開 GitHub Actions 佇列與 raw CDN 約 5 分鐘快取。footer 的 Sync 時間是「Kindle 最後一次成功回報」的時間，因此會落後當下時間約一個喚醒週期（23:00–05:00 不更新，清晨第一次抓到的新圖會顯示前一日晚間的回報時間，下一次 05:40 抓圖才顯示當日 05:10 的回報）。
>
> Apps Script 的 `everyMinutes(15)` 不保證對齊整點（實際會落在任意偏移分鐘，例如 :11／:26／:41／:56），所以觸發器改為 `everyMinutes(1)`，由 `dpScheduledSyncGate_()` 以 15 分鐘 slot 去重，只在每個 slot 的第一個執行分鐘做事（正常 :00／:15／:30／:45；Google 排程若稍延遲則在該 slot 的第一個執行分鐘補跑）。

---

## 2. 核心不變量與設計原則

1. **單一資料來源**：Kindle 看板資料全部來自 Google Sheets；Sheets 由 GAS 從 DayPilot 同步或由網頁操作寫入；GAS 不產圖（只負責同步與 dispatch），Renderer 不改資料。
2. **DayPilot 是行程／任務母資料**：GAS 只用唯讀服務帳戶讀 Firestore；不嘗試從 GAS 寫回 DayPilot（實測唯讀角色寫入為 `403 PERMISSION_DENIED`，且 App 本地存檔可能覆寫雲端）。GAS 網頁因此是**唯讀**清單（只保留拖曳排序改列順序）。
3. **整合匯流排是 Sheets**：欄位固定、以純文字 `@` 寫入、`=` 開頭加單引號；日期字串 `YYYY-MM-DD` 或 `DAILY`；旗標欄位用核取方塊。
4. **ID 前綴治理**：DayPilot 同步管理的列 id 以 `dp_` 開頭（ToDo 為 `dp_todo_`）；同步只清除／更新 `dp_` 列，其他列（歷史手動列）絕不動。網頁與 CSV 只輸出 `dp_todo_` 列。
5. **同步失敗不破壞現有資料**：Firestore 讀取失敗、格式錯誤時不寫任何表；天氣抓取失敗只 warning、不加雨傘、其餘照常同步。
6. **時區明確**：所有排程與日期計算以 `Asia/Taipei` 為準；Kindle 以 HTTP `Date:` 校正時鐘（裝置 RTC 會漂移）。
7. **看板影像是「快照」**：footer 的 Sync 時間與電量是 Kindle **最後一次成功回報**的伺服器時間與電量，不代表即時電量；LOG 頁的 20 筆回報紀錄用於診斷。
8. **Kindle 端不解析業務邏輯**：不畫文字、不排版，只 `eips -g` 顯示 PNG；所有變動由 Renderer 處理。
9. **Kindle 看板模式要完全封閉輸入**：`board_guard` 用 `EVIOCGRAB` 獨佔觸控裝置；Pillow 停用；電源鍵是唯一退出方式（PW1 沒有 evdev 電源鍵，用「非排程、非充電、無觸控旗標的提早醒來」判定）。
10. **秘密不進 repo**：`APP_PIN`、`CSV_TOKEN`、`DAY_PILOT_SA_KEY`、`GH_TOKEN`、`BOARD_PATH_TOKEN` 只放 Script Properties／GitHub Secrets／實機 `update.sh`／本機 deployment 檔；repo 內 `update.sh` 只留 `REPLACE_*` 佔位。

---

## 3. 從零建置的執行順序（Playbook）

### Phase 1：Google Sheet＋Apps Script 骨架

1. 新建 Google 試算表（例如「Kindle 作業看板」）。
2. 用 clasp 或編輯器建立綁定的 Apps Script 專案：
   ```bash
   cd gas
   clasp create --type sheets --title "Kindle 作業看板" --rootDir .
   clasp push --force
   ```
   `appsscript.json` 必須維持：`timeZone: Asia/Taipei`、`webapp.executeAs: USER_DEPLOYING`、`webapp.access: ANYONE_ANONYMOUS`。
3. 設定 Script Properties（至少 `APP_PIN`、`CSV_TOKEN`；DayPilot 相關見 Phase 2）。
4. 重新整理試算表 → 自訂選單「看板管理」出現 → 執行 `setupAll()` 或選單的「① 初始化」「② 每日重置」「③ DayPilot 每 15 分鐘同步」。
5. `Tasks` 欄位：`id, date, category, task, note, done`；`Schedule` 欄位：`weekday, periods, items`。`setupSheets()` 可重跑，只校正格式/驗證，不清資料。

### Phase 2：DayPilot 同步（Firestore 唯讀）

1. 在 Firebase 專案建立服務帳戶金鑰（角色 **Cloud Datastore 檢視者** 即可），取得 DayPilot 帳號 UID。
2. Script Properties 設定：

   | 屬性 | 必要性 | 說明 |
   | :--- | :---: | :--- |
   | `DAY_PILOT_SA_KEY` | 必要 | 整份 service account JSON 字串 |
   | `DAY_PILOT_UID` | 必要（或 EMAIL） | Firebase Auth UID |
   | `DAY_PILOT_EMAIL` | 選配 | 未填 UID 時查詢用 |
   | `WEATHER_LAT`／`WEATHER_LON` | 選配 | 雨傘規則與天氣座標，預設 `25.036`／`121.446` |

3. 執行選單「⟳ 立即同步 DayPilot 行程」授權 `UrlFetchApp`，再按「③ 安裝 DayPilot 每 15 分鐘同步」。
4. 驗證：`<WEB_APP_URL>?action=daypilot_status&key=<CSV_TOKEN>` 應有 `has_sa_key:true`、`sa_key_valid:true`、`has_uid:true`、`sync_trigger_count:1`；`action=daypilot_sync` 可立即強制同步。
5. Firestore 讀取路徑：`projects/daypilot-608e2/databases/(default)/documents/users/{UID}/save/main` → `fields.data.stringValue` 是 JSON 字串（不是 Firestore map）。`todos` key 不存在時視為空清單。

### Phase 3：GAS Web App 與網頁

1. 部署 Web App（Execute as Me／Anyone），記下 `/exec` 網址與 deploymentId；之後更新：
   ```bash
   cd gas
   clasp push --force
   clasp version "vNN 說明"
   clasp update-deployment <DEPLOYMENT_ID> -V <version> -d "說明"
   ```
   URL 不變；`clasp list-deployments` 確認 live deployment 指向新版本，而非只推到 `@HEAD`。
2. 端點（都用 `key=<CSV_TOKEN>` 驗證）：
   - `?action=csv&sheet=tasks`／`schedule` → Renderer 用 CSV
   - `?action=report&key=...&bat=0-100` → Kindle 回報電量與時間，寫入 Script Properties，回應 `OK`
   - `?action=status&key=...` → `{ok:true,battery,syncedAtMs}`
   - `?action=kindle_log&key=...` → 最近 20 筆回報
   - `?action=daypilot_status`／`daypilot_sync` → 同步診斷（含自動產圖 `board_auto_render_last_*`）／強制同步
3. 手機管理頁（`google.script.run`，PIN 存 `localStorage`）：
   - **待辦事項**：只顯示 `dp_todo_`，未完成在前、已完成在後；拖曳排序呼叫 `reorderTasks`；「⟳ 重新整理」呼叫 `refreshDayPilot`。
   - **每週行程**：行程與必帶物品唯讀。
   - **LOG**：`getBoardPreview(pin, force)` 透過 GitHub Contents API 取 `board-assets` 最新 `board.png` 轉正預覽（GAS Cache 5 分鐘，`force=true` 重抓）；下方 `getBoardData.kindleLog` 顯示最近 20 筆回報。
   - 右上「立即更新看板」呼叫 `triggerBoardRender`（需要 `GH_TOKEN`／`GH_REPO`，30 秒冷卻）。
4. 不要把 `/exec?key=...` 或 `board.png` 隱藏路徑貼進公開文件；GAS HTML 不要嵌入真的 token。

### Phase 4：GitHub 專案與 Actions

1. 建立看板儲存庫（**Public**，Kindle 才能免驗證下載 raw 圖）。
2. Secrets：`TASKS_CSV_URL`、`SCHEDULE_CSV_URL`（含 `key` 的 GAS CSV 網址）、`BOARD_PATH_TOKEN`（16 字元英數）。選配 `DEPLOY_PAT`（推到其他 repo 時）。
3. Variables（可省略）：`DEPLOY_REPO`、`DEPLOY_BRANCH`（預設 `board-assets`）、`BOARD_ROTATE`（270）、`BOARD_LEFT_MARGIN`（40）、`WEATHER_PLACE`、`WEATHER_LAT`、`WEATHER_LON`。
4. `.github/workflows/kindle-board.yml` 流程：checkout → 驗證 secrets → Python 3.12＋依賴 → 字型準備 → Python 測試 → 抓天氣（失敗 fallback 空 JSON）→ 抓 Kindle status（失敗 fallback `{}`）→ 執行 renderer → 成功才更新 `board-assets` 分支單一 commit（SHA-256 相同就跳過）。觸發來源為 GAS 每整點／:15／:30／:45 同步成功後的自動 `workflow_dispatch`（`GH_TOKEN` 需 Actions: read and write）與手動按鈕；已移除 GitHub schedule cron。
5. 首次可手動 `workflow_dispatch`；確認 `board-assets` 分支只有一個 commit，raw URL 回 `200 image/png`。

### Phase 5：本機 Renderer 開發

```bash
pip install -r renderer/requirements.txt
python -m unittest discover -s renderer/tests -p "test_*.py" -v
node tests/daypilot_sync_test.js

python renderer/render_board.py \
  --tasks-file renderer/tests/fixtures/tasks_sample.csv \
  --schedule-file renderer/tests/fixtures/schedule_sample.csv \
  --weather-file dist/weather.json \
  --preview dist/preview.png --output dist/board.png \
  --now 2026-12-21T15:59
```

- 主要環境變數：`TASKS_CSV_URL`、`SCHEDULE_CSV_URL`、`OUTPUT_PATH`、`PREVIEW_PATH`、`WEATHER_JSON_PATH`、`KINDLE_STATUS_JSON_PATH`、`BOARD_ROTATE`、`BOARD_LEFT_MARGIN`、`FONT_*_PATH`。
- 輸出：Kindle PNG 758×1024、mode L、8-bit 灰階、旋轉 270；預覽 PNG 1024×758 未旋轉。
- 改版面時先改 `renderer/render_board.py` 幾何／字型常數與 `renderer/templates/board.svg.j2`，同步更新 `renderer/tests/test_render_board.py`，再看 `--preview` 圖確認不重疊；所有座標以 `LEFT_MARGIN` 參數化。

### Phase 6：Kindle 準備與部署

前置：已越獄 KUAL／MRPI、`/mnt/us/bin/curl`（armel 靜態 TLS1.2+）、`/mnt/us/bin/ca-bundle.crt`、`/mnt/us/bin/board_guard`（靜態 ARM）。

```sh
# 跨編譯 board_guard（WSL/Ubuntu + musl.cc arm-linux-musleabi-cross）
arm-linux-musleabi-gcc -O2 -Wall -Wextra -static -no-pie -s \
  -o kindle/bin/board_guard kindle/tools/board_guard.c
```

部署到 Kindle（USB 磁碟）：

1. `update.sh` 放 `/mnt/us/dashboard/update.sh`：把 `BOARD_URL`、`REPORT_URL` 的 `REPLACE_*` 換成實機值（可從 device 現有檔或 `kindle_deploy/update.sh` 取）；保持 LF 換行。
2. `/mnt/us/bin/board_guard`、KUAL `config.xml`／`menu.json`／`start.sh`／`stop.sh` 放 `/mnt/us/extensions/homework-board/`。
3. 權限：`chmod +x`（FAT 磁碟若無法保留，start.sh 會再 chmod）。
4. 更新後必須在 KUAL 重新按 **Start Homework Board**（`start.sh` 會先殺舊 `update.sh` 與 `board_guard`）；只覆蓋檔案不會換掉已載入記憶體的舊程序。
5. 驗證：`update.log` 開頭應有 `版本 v2.7.4-power-exit-2`、`看板輸入守衛已啟動`、`守衛：guard: grabbed /dev/input/event0 (touch) name="cyttsp"`；`board_guard.log` 記錄抓到的輸入裝置。
6. 退出看板模式：在**未接 USB／充電線**且裝置已進入休眠（啟動後約 30–40 秒）時按一下電源鍵；log 會出現 `偵測到電源鍵喚醒…退出看板模式` 與 `已恢復 Kindle 介面（...）`，畫面回首頁。插著 USB 時裝置會保持清醒待命，不會觸發提早醒來判定。

### Phase 7：上線驗收清單

- [ ] `action=daypilot_status` 正常、`daypilot_sync` 可更新 Schedule／Tasks
- [ ] GAS 網頁手機版：PIN 登入、待辦（拖曳、重新整理）、每週行程、LOG 預覽與活動紀錄
- [ ] GitHub Actions 手動 dispatch 成功，raw `board.png` 200、尺寸 758×1024、mode L
- [ ] GAS 定時同步後自動 dispatch 成功（`daypilot_status` 的 `last_sync_at` 與 `board_auto_render_last_at` 落在 :00／:15／:30／:45 附近、`board_auto_render_last_slot` 每 15 分鐘推進、`_last_error` 為空；GitHub Actions 出現非手動的 `workflow_dispatch` run）
- [ ] Kindle 抓圖成功、畫面正確、footer Sync 時間與電量更新
- [ ] Kindle 看板模式亂點無反應；電源鍵退出回首頁；重新從 KUAL 啟動正常
- [ ] 23:00–05:00 不更新、白天每 30 分鐘抓圖、GAS 於每整點／:15／:30／:45 同步並自動產圖；22:30（含）起標題與氣象切換為明日
- [ ] 天氣失敗時看板仍產圖；DayPilot 失敗時表格不被清空

---

## 4. 各元件實作細節

### 4.1 `gas/Code.gs`（GAS 後端）

- 公開 RPC 都回 `{ok:true,data:...}` 或 `{ok:false,error:'...'}`；第一個參數 pin 用 `assertPin_` 比對 `APP_PIN`。
- 目前保留的 RPC：`verifyPin`、`getBoardData`、`reorderTasks`、`refreshDayPilot`、`getBoardPreview`、`triggerBoardRender`。舊的任務 CRUD／排程編輯 RPC 已在清理時移除。
- `getBoardData`：`readTasks_` → 只留 `id` 以 `dp_todo_` 開頭的列 → 未完成／已完成分組（同組維持列順序）→ 回傳 `{today,tasks,schedule,kindleLog}`。
- `reorderTasks(pin, ids)`：ScriptLock 下找指定 id 的列位置，只把整列內容搬到原選定位置（未知 id 略過、重複去重、順序相同不寫）；不動其他列與空白列。
- `refreshDayPilot(pin)`：`dpSyncEntry_(true)` 強制立即同步；成功後 force dispatch 看板產圖；失敗寫 `DAY_PILOT_LAST_ERROR`。
- `getBoardPreview(pin, force)`：需 `GH_REPO`；列出 `contents/kindle?ref=board-assets` 找 16 碼目錄 → 讀 `board.png` base64；`GH_TOKEN` 無 Contents 權限時自動匿名讀公開 repo；成功寫 CacheService 5 分鐘（force 略過）。
- `triggerBoardRender(pin)`：驗 PIN 後呼叫共用 `codeDispatchBoardWorkflow_(props)`（`GH_TOKEN`＋`GH_REPO` → Actions `workflow_dispatch`，可選 `GH_WORKFLOW_ID`／`GH_REF`）。
- `codeMaybeDispatchScheduledBoard_(now, force)`：由 `dpSyncEntry_` 在成功寫入 Sheets 後呼叫（所有同步路徑共用）；`force=false`（定時同步）台灣時間 05:00–22:59 才動作，以 `yyyyMMdd-HH-quarter` 為 15 分鐘 slot 存入 `BOARD_AUTO_RENDER_LAST_SLOT` 去重（同時段重複觸發不重送）；`force=true`（網頁重新整理／選單立即同步／`action=daypilot_sync`）不受時段與 slot 去重限制、立即 dispatch，且不覆寫 `BOARD_AUTO_RENDER_LAST_SLOT`（避免壓掉下一次定時產圖）；成功另寫 `BOARD_AUTO_RENDER_LAST_AT`、清空 `BOARD_AUTO_RENDER_LAST_ERROR`；失敗記錄錯誤但不更新 LAST_SLOT（可重試），且不影響 DayPilot 同步結果。未設定 GH 屬性時靜默跳過。
- `doGet` 端點見 §3 Phase 3；`codeSheetToCsv_` 的 Tasks 只輸出 `dp_todo_` 列、Schedule 只輸出 weekday 1–7。
- `action=report` 會把時間字串＋電量 push 進 `KINDLE_REPORT_LOG`（只留最後 20 筆），並更新 `KINDLE_BATTERY`/`KINDLE_SYNCED_AT_MS`。

### 4.2 `gas/Setup.gs`（工作表初始化與每日重置）

- `setupSheets()` idempotent：建立／校正 `Tasks`、`Schedule` 標題列、欄寬、凍結、隔行變色、科目下拉、核取方塊、條件格式；不清既有資料。
- `resetDailyTasks()`：每天 00:05 由觸發器執行：
  - 一般 `date=DAILY` 且 `done=TRUE` → 重設 `FALSE`。
  - **`id` 以 `dp_todo_` 開頭不重設**（完成狀態由 DayPilot `isDone` 管理）。
  - `done=TRUE` 且日期早於 `ARCHIVE_AFTER_DAYS`（預設 14 天，0/off 停用）的歷史列刪除；DAILY 不封存。
- 寫入文字欄前設 `@` 純文字格式，`=` 開頭用 `codePlainText_` 加單引號，避免 Sheets 當公式。

### 4.3 `gas/DayPilotSync.gs`（每日行程同步）

入口：`syncDayPilot()`（每分鐘觸發器，先由 `dpScheduledSyncGate_()` 以 15 分鐘 slot 去重，實際只在 05:00–22:59 的 :00／:15／:30／:45 所在時段執行一次；其他分鐘與夜間直接跳過）、`syncDayPilotNow()`（選單手動，略過時段限制，會 alert）、`installDayPilotSyncTrigger()`（安裝 `everyMinutes(1)` 觸發器，並先移除舊的 syncDayPilot 觸發器）／`removeDayPilotSyncTrigger()`。三者最終都走 `dpSyncEntry_(force)`：成功寫入後以 `force` 呼叫 `codeMaybeDispatchScheduledBoard_()` 順便觸發看板產圖（定時走 15 分鐘 slot 去重，手動 force 立即 dispatch）。

核心純轉換 `dpBuildDesired_(save, now, rainProbabilities)`：

- **行程（Schedule.periods）**：`weeklyMissions[1..7]` 中排除：
  - 系統預設任務（`fromPresetId` 有值）
  - 已完成專案（`projects` 的 `isCompleted` 或 `weeksDone >= totalWeeks`）的殘留
  - 週數耗盡（`weekCount`＋`weekStart` 換算）
  - 尚未到 `startDate`
  - `isUnable`：週期任務只認本週 `unableLog`；單次任務是永久
  - 上週以前已完成的單次任務
  有 `scheduledTime` 的任務依 `HH:mm` 排序，每行 `HH:mm 名稱`，已完成加 `✓ `（23:00 時區由 `dpTimeHm_` 正規化）。
- **完成判定**：週期任務不可信 `isCompleted`（DayPilot 未開啟新週會殘留舊 true），要看 `completedLog` 本週是否有該 id；單次任務看 `isCompleted` 並以上週紀錄排除。
- **必帶物品（Schedule.items）**：所有上板任務的 `prepareItems`（只讀任務上的陣列、正規化）依時間升冪、無時間接後、原順序；去重保留第一次，以「、」串接；取該 weekday 從今天起下一次出現日，Open-Meteo `precipitation_probability_max >= 40` 時末尾加「雨傘」（已含不重複）。天氣抓取 2 次嘗試（隔 400ms）；失敗 warning、記錄 `DAY_PILOT_LAST_WEATHER_WARN`、不加雨傘但同步照常。
- **ToDo（Tasks）**：`save.todos`（舊存檔缺 key → `[]`）；每筆映射：
  - `id = 'dp_todo_' + todo.id`
  - `date = 'DAILY'`、`category = '其他'`、`task = text.trim()`、`note = ''`、`done = (isDone === true)`
  - 略過非物件、缺 id、空白文字、重複 id；保留陣列順序、全部（含已完成）同步
  - 所有 mission（有無 `scheduledTime`）都不再進 Tasks；沒有時間的 mission 只貢獻 prepareItems。
- **寫入（`dpApplyDesired_`）**：
  - `dpApplyTasks_`：只處理 `dp_` 開頭列；現存 id 原地更新、重複／不在清單的清空、新 id 寫進空白列；手動列不動。
  - `dpApplySchedule_`：只寫 `periods`、`items` 兩欄，內容相同不寫，`@` 格式＋`=` 跳脫；Stats 分開計 `scheduleUpdated`/`itemsUpdated`。
  - 任何 Firestore 讀取失敗都不寫表；成功才呼叫 `dpSetLastRun_(true,'')`。

### 4.4 Renderer（`renderer/`）

- `weather.py`：Open-Meteo 抓 7 天 daily weather（weather code、min/max、feels、pop），輸出 JSON；`--place/--lat/--lon` 可覆寫。
- `render_board.py`：
  1. 讀 Tasks／Schedule CSV、天氣 JSON、Kindle status JSON（皆可為本機檔案或 env URL）。
  2. 選擇顯示日（22:30 前今日、22:30（含）起明日／天氣同步切換；週日 22:30 起→下週一），過濾 Tasks（DAILY／今日／逾期未完成；昨日以前完成排除），排序未完成優先。
  3. 版面（1024×758 設計座標）：左欄日期＋氣象＋待辦＋必帶物品框；右欄今日行程標題＋完成度＋行程清單；底部 footer。
  4. 重點字級／座標常數集中在 `render_board.py` 頂部（`TASKS_TITLE_FONT=30`、`SCHED_TITLE_FONT=34`、`WEATHER_FEELS_FONT=22`、`task_font = max(18, round(26*scale))`、`ITEMS_BOX_TOP=615`、`TASKS_TOP=394`、`TASKS_BOTTOM=605` 等）；改完用 `--preview` 與測試保護。
  5. 右欄行程清單 `_plan_agenda` 動態排版：先找能完整容納所有項目的最大字級（36→18）；最小字級仍放不完時，才以可放入的最多項目數（含 2 行折行、間距）加一列 `...尚有 N 項`，確保不超出 `RIGHT_AGENDA_BOTTOM` 也不提早留白。
  6. SVG 由 `templates/board.svg.j2` 產生（向量天氣圖示、行程 checkbox、必帶框、footer 圖示），`resvg-py` 轉 PNG，Pillow 轉 L 灰階，必要時 rotate=270；輸出 758×1024。
- 測試 `tests/test_render_board.py`、`test_weather.py` 覆蓋解析、版面座標、截字、狀態切換、決定性輸出等；目前 102 項。
- 版面設計參考：`SPEC_Layout_kindle.md`、`board_template.svg`；改版面時以實際預覽圖（1024×758）確認，再看 758×1024 旋轉圖。

### 4.5 GitHub Actions（`.github/workflows/kindle-board.yml`）

- 唯一自動觸發：GAS `syncDayPilot` 於 05:00–22:59 的每整點與接續每 15 分鐘（:00／:15／:30／:45；最後 22:45）同步成功後自動呼叫 `workflow_dispatch`；亦支援手動按鈕與 GitHub 手動 Run workflow。已移除 GitHub `schedule` cron（不穩定且會與 GAS 時段重複）；`concurrency: kindle-board` 避免重疊。
- 平台現實：2026 年 GitHub Actions `schedule` 事件常延遲數十分鐘甚至整天漏跑，不可當唯一觸發；由可靠度高的 GAS 觸發器主動 dispatch 才能保證 15 分鐘更新。
- 權限 `contents: write`（push `board-assets` 分支）；素材檔不含任何 CSV token 在 log 中（status URL 由 secret 解析）。
- 字型：`renderer/fonts/` 已內含 Noto Sans TC Regular/Medium/Bold；CI 缺檔才下載。
- 發佈策略：只保留 `board-assets` 分支單一 commit；SHA-256 相同就跳過 push；不同則 `git commit --amend --no-edit`＋force-push。這種做法讓 raw URL 固定、不膨脹歷史、不觸發網站重建。
- raw 快取約 5 分鐘：驗證最新圖建議用 GitHub Contents API（GAS LOG 預覽就是這樣做）或帶 cache-busting 等待快取過期。

### 4.6 Kindle 端（`kindle/`）

**檔案與狀態**

| 路徑 | 用途 |
| :--- | :--- |
| `/mnt/us/dashboard/update.sh` | 主迴圈腳本；實機含真實 `BOARD_URL`/`REPORT_URL`，repo 版為佔位 |
| `/mnt/us/bin/curl`、`/mnt/us/bin/ca-bundle.crt` | 靜態 ARM curl 與根憑證 |
| `/mnt/us/bin/board_guard` | 靜態 ARM 輸入守衛（`kindle/tools/board_guard.c` 編譯） |
| `/mnt/us/extensions/homework-board/` | KUAL menu：Start／Stop |
| `/mnt/us/dashboard/board_cur.png` | 目前顯示圖快取 |
| `/mnt/us/dashboard/update.log` | 主 log（>200KB 只留最後 400 行） |
| `/mnt/us/dashboard/board_guard.log` | 守衛抓到哪些輸入裝置 |
| `/mnt/us/dashboard/input_devices.txt` | `/proc/bus/input/devices` 快照 |
| `/tmp/board.pid`、`/tmp/board_guard.pid` | 程序 PID |
| `/tmp/board_exit_request`、`/tmp/board_touch_event` | 電源鍵退出旗標／觸控喚醒旗標 |

**啟動流程**

1. KUAL → Start：`start.sh` 殺舊 `update.sh`／舊 guard、清 flags、啟動 `update.sh` 背景。
2. `update.sh` 寫 log（版本）、解析工具路徑、啟動 `board_guard`、`preventScreenSaver 1`、等 4 秒讓 KUAL 關閉、`disableEnablePillow disable`、用 `eips -g` 顯示 `board_cur.png` 快取。
3. 進入主迴圈。

**每個週期**

1. 檢查退出旗標、確保 guard 存活、讀 `isCharging`（充電時不連網不休眠，每 5 秒待命）。
2. `wirelessEnable 1` → 等 Wi-Fi（最多 60 秒，期間每 10 秒重送）。
3. 以 curl 下載 `BOARD_URL`（`--cacert`、`--max-time 20`），用 HTTP `Date:` 校準時鐘。
4. 驗證 PNG：>5000 bytes、PNG 8-byte 檔頭；比對 md5；內容變更或每 4 次成功連線才 `eips -c`＋`eips -g` 全刷（減少殘影與閃爍）。
5. `gasgauge-info -s` 讀電量 → `REPORT_URL&bat=XX`（GAS 記錄時間與電量）。
6. 關 Wi-Fi；若本輪有繪製，等 20 秒再 `eips -g` 一次（覆蓋 Wi-Fi 狀態變化造成的狀態列黑條／殘影；等待期間仍可偵測退出）。
7. 依台灣時間計算睡眠：05:00–22:59 對齊 :10/:40；22:40 後與 23:00–04:59 睡到隔日 05:10。
8. `rtcwake -d /dev/rtc1 -m mem -s N`（失敗 fallback 系統預設 RTC；再失敗 sleep 5 秒重試）。
9. 醒來後等 1 秒讀 flags：有 `EXIT_FLAG` → 退出；有充電 → 待命；比預計早 60 秒以上且非充電時：有 `TOUCH_FLAG` → 視為觸控喚醒（已攔截）重新休眠；沒有 `TOUCH_FLAG` → 視為電源鍵喚醒，退出看板模式。

**`board_guard`（`kindle/tools/board_guard.c`）**

- 掃描 `/dev/input/event*`：有 `ABS_X` 或 `ABS_MT_POSITION_X` → 觸控裝置，`O_RDONLY`（失敗改 `O_RDWR`）後 `EVIOCGRAB=1` 獨佔；讀到的所有事件丟棄，但每個新事件會建立 `/tmp/board_touch_event`（`O_CREAT|O_EXCL`，直到腳本睡前清除）。
- 有 `KEY_POWER`／`KEY_SLEEP`／`KEY_WAKEUP`／`KEY_POWER2` 的裝置也會 grab，按下寫 `/tmp/board_exit_request`；PW1 實機只有 `event0 cyttsp`（沒有 evdev 電源鍵），所以電源鍵靠 `update.sh` 的提早醒來判定。
- SIGTERM/SIGINT 會釋放所有 grab；`update.sh` 以 PID＋`ps` 掃描清理；`start.sh`/`stop.sh` 也會清 flags（`/tmp/board_exit_request`、`/tmp/board_touch_event`）。
- **退出看板模式**：停 guard（釋放觸控）→ 關 Wi-Fi → `disableEnablePillow enable`、`preventScreenSaver 0`、`appmgrd start app://com.lab126.booklet.home` → 清 PID/flags/wakealarm → script 退出。
- 看板模式期間 Pillow 停用，framework 收不到觸控；按電源鍵（休眠中會喚醒）即退出回首頁。若在充電／USB 待命或同步中按電源鍵，因不經過 `rtcwake` 提早醒來，可能不會觸發退出；測試時請拔線等休眠後按。

---

## 5. 測試與驗證策略（可複製到新專案）

1. **純邏輯單元測試（Node）**：`tests/daypilot_sync_test.js` 用 `vm` 載入 `Code.gs`/`Setup.gs`/`DayPilotSync.gs`，以假 `Utilities`／`PropertiesService`／`SpreadsheetApp`／`UrlFetchApp`（含 Firestore／Open-Meteo／GitHub dispatch stub，可用 `opts.now` 固定時間）驗證轉換、寫表、錯誤處理、日誌環狀 buffer、排序、預覽 API、每日重置、自動 dispatch slot 去重與錯誤重試。跨 realm 的 vm 陣列／物件用 `JSON.stringify` 比較，避免 `deepStrictEqual` 原型差異。
2. **Python unittest**：`renderer/tests/` 驗證 CSV 解析、日期／天氣切換、版面座標、字型縮放、截字、SVG 字串、PNG 尺寸／mode／決定性；改常數要同步改預期值。
3. **本機視覺檢查**：`render_board.py --preview dist/preview.png` 產生 1024×758 預覽，用 IDE 開圖檢查；可另外輸出 758×1024 board.png 確認旋轉。
4. **GAS 網頁 mock 測試**：把 `gas/Index.html` 加上一段 mock `google.script.run`（假 `getBoardData`／`reorderTasks`／`refreshDayPilot`／`getBoardPreview`），存到 `dist/*.html`；用 headless Chrome 截圖或 CDP：
   - Windows Chrome 最小窗口寬約 504px，`--window-size=390` 會裁切，需用 504 或 CDP 模擬 mobile。
   - CDP 實測：快速新增／勾選／編輯／拖曳排序送出的 args、LOG 首次載入與重新整理 `force=true`、沒有 console error。
5. **線上讀取驗證**：headless Chrome 開 GAS Web App，注意 GAS 頁面在巢狀 `userHtmlFrame` iframe 內，需透過 CDP `iframe` target 內 `contentDocument`（或 frame execution context）操作；只做登入、查看、按「重新整理」等不改資料的操作。
6. **端點 curl 驗證**：`action=status`、`daypilot_status`、`csv`、`report`；GitHub raw 以 `curl -I`；GAS 新版本部署可能延遲幾秒，重試或看 deployment version。
7. **實機驗證**：Kindle log 是最大依據；部署後一定在 KUAL 重啟 `Start Homework Board`（舊 process 不會換碼），觀察 `版本`、guard 抓到裝置、`eips -g 顯示成功`、`休眠規劃`、`rtcwake 完成`、`已回報電量`；電源鍵測試要拔線等休眠後進行。

---

## 6. 維運 Runbook

### 6.1 GAS 部署／回滾

```bash
cd gas
clasp push --force
clasp version "vNN 說明"
clasp list-deployments          # 找 live deployment id 與目前版本
clasp update-deployment <DEPLOYMENT_ID> -V <版本> -d "說明"
```

- 只 `clasp push` 只更新 `@HEAD`，**live URL 不會變**；一定要 `clasp update-deployment`。
- 回滾：`clasp update-deployment <DEPLOYMENT_ID> -V <舊版本>`。
- 改 Script Properties 不用重新部署；但 `clasp run` 在非互動憑證下通常沒有 Execution API 權限，不要依賴它做自動化，改用 Web App 端點（如 `action=daypilot_sync`）驗證。

### 6.2 GitHub Actions／看板圖

```bash
# 手動觸發（GAS 的「立即更新看板」就是呼叫此 API）
curl -X POST -H "Authorization: Bearer <token>" \
  -H "Accept: application/vnd.github+json" \
  https://api.github.com/repos/<owner>/<repo>/actions/workflows/kindle-board.yml/dispatches \
  -d '{"ref":"main"}'
```

- 看板更新後用 GitHub Contents API（帶 token）讀 raw bytes，避開 raw CDN 5 分鐘快取；或等 5 分鐘再抓 raw。
- 若 workflow 的 SHA-256 相同會跳過 commit，這是正常省資源行為；要強制更新可等內容真的變（Sync 時間通常會變）。

### 6.3 Kindle 更新部署

- 保留實機 `BOARD_URL`/`REPORT_URL`：不要把實機檔直接覆蓋成 repo 版；用佔位字串替換後再寫入 UTF-8 LF。
- 先備份：`update.sh.bak_vN`、`start.sh.bak_vN`、`stop.sh.bak_vN`。
- 更新 `update.sh`、`start.sh`、`stop.sh`、`board_guard` 後，在 KUAL 按 **Start Homework Board**；要退出時按電源鍵回 Kindle 首頁（或 KUAL Stop）。
- 常見除錯 log：`update.log`（主流程）、`board_guard.log`（輸入裝置）、`input_devices.txt`（輸入能力表）、`curl_error.log`、`last_download.bin`（下載原始檔）、`board_cur.png`（現顯示快取）。

### 6.4 日常檢查

- GAS LOG 頁：看板預覽是否為最新、Kindle 回報是否中斷（手機／Kindle 回報次數）。
- `action=daypilot_status`：`last_error`、`last_weather_warn`。
- GitHub Actions：最近 runs 是否 success；`board-assets` 是否仍單一 commit。
- Kindle：電量是否正常消耗、是否每天按時回報；若整晚沒回報，先查 Wi-Fi 與 `rtcwake` log。

### 6.5 備份

清理或大改前先做：
1. 將原始碼工作樹（排除 `.git`、`dist`、舊備份）與 `kindle_deploy` 實機部署檔打包 zip。
2. `git bundle create <backup>.bundle --all` 保留完整 git history。
3. 重要參考檔（如 `LayoutArrangement.pptx`）另存一份到備份資料夾。
4. 備份放專案外的 `backups/`（含真實 URL/token 的 device 部署檔只留本機，不提交）。

---

## 7. 踩坑與診斷表

| 症狀 | 根因 | 解法 |
| :--- | :--- | :--- |
| 部署 GAS 後線上仍是舊頁 | 只 `clasp push` 到 `@HEAD`，live deployment 仍指舊版本 | 確認 `clasp update-deployment ... -V`；必要時等幾秒 propagation |
| DayPilot 同步 0 筆 / 舊 ToDo 不消失 | 雲端存檔還沒有 `todos` key 或為空；舊 `dp_` 列由 `dpApplyTasks_` 清除 | 用 `action=daypilot_sync` 看 `tasks/inserted/cleared`；確認 DayPilot App 已存檔 |
| 手動在 Sheets 加的任務不在網頁／看板 | `getBoardData` 與 Tasks CSV 只輸出 `dp_todo_` 列 | 這是刻意設計；ToDo 由 DayPilot 管理，舊列保留 Sheets 不顯示 |
| 按「重新整理」沒出現新 ToDo | DayPilot 存檔尚未寫入／同步失敗 | 看 `refreshDayPilot` 回傳、`DAY_PILOT_LAST_ERROR`、`daypilot_status` |
| 雨傘突然消失 | Open-Meteo 瞬時失敗→ items 重算沒加雨傘 | 已重試一次＋`DAY_PILOT_LAST_WEATHER_WARN`；手動 `daypilot_sync` 恢復 |
| 週期任務明明已完成卻顯示未完成 | 直接信 `isCompleted`，DayPilot 未開新週時殘留舊 true | 週期任務一律看 `completedLog` 本週紀錄 |
| 每天 00:05 後 ToDo 變成未完成 | `resetDailyTasks` 重設 DAILY done | 已排除 `dp_todo_` id；檢查是否為舊版腳本 |
| 從 GAS 想新增／刪除 ToDo 失敗 | 服務帳戶唯讀（Firestore 寫入 403） | 不可由 GAS 寫回；需改 IAM 給可寫角色或合作夥伴寫入 API，且注意 App 本地覆寫風險 |
| GAS LOG 看板預覽不是最新 | GAS Cache 5 分鐘或 raw CDN 快取 | 按 LOG 頁「⟳ 重新整理」帶 `force=true`；確認 workflow 已成功 |
| 看板圖／Sync 時間停在數小時前或昨天 | GAS 觸發器未跑、GH 屬性失效或 dispatch 失敗 | 查 `daypilot_status` 的 `last_sync_at`、`board_auto_render_last_slot`／`_last_at`／`_last_error` 與近期 Actions `workflow_dispatch` run；確認觸發器是每分鐘閘門版（`sync_trigger_count:1`，同步時間應落在 :00／:15／:30／:45）；必要時按網頁「立即更新看板」 |
| 看板預覽／圖檔路徑洩漏 | 把 raw URL 或 token 寫進前端 | 預覽用 GitHub Contents API 由 GAS 回 base64；URL/token 只放 server／device |
| Kindle 亂點會開書／書庫 | 只有 `eips` 畫圖，framework 仍收觸控 | `board_guard` EVIOCGRAB 觸控＋Pillow disable＋touch flag；確認 `board_guard.log` grabbed=1 |
| 按電源鍵只亮燈、畫面不變 | PW1 無 evdev 電源鍵，按鍵只喚醒 rtcwake；舊版把提早醒來重新休眠 | 新版 `update.sh`：非充電提早醒來且無 touch flag → 退出並回首頁；必須重啟 KUAL 載入新版、拔 USB 等休眠後測試 |
| 充電時按電源鍵沒退出 | 充電時不進入 rtcwake，維持清醒待命 | 現行設計；拔線等下一次休眠後按電源鍵，或 KUAL Stop |
| Wi-Fi 狀態bar／左側黑條 | framework/Pillow 重繪狀態列 | 停用 Pillow＋20 秒延遲 `eips -g` 重繪；看是否需要 `BOARD_LEFT_MARGIN=40` |
| 整晚後看到舊 Sync 時間／電量 | Kindle 未成功喚醒／Wi-Fi 逾時／電量不足，沒回報 | 查 `update.log` 與 GAS LOG 的 20 筆回報；確認 `rtcwake` 成功、電量足夠 |
| 提早醒來風暴 | 觸控誤觸喚醒或按電源鍵；舊版每醒來就重新連網 | 新版提早醒來只記 log 重新休眠；電源鍵退出；確認 guard 存活 |
| 天氣/狀態抓取失敗但 workflow 失敗 | 非必要資料不應阻斷產圖 | weather.py／status 抓取已有 fallback；看板顯示「尚無天氣資料」／`--%` |
| renderer 文字被截或重疊 | 改字型／座標後未更新測試或未看預覽 | 跑 Python 測試＋`--preview` 目視；所有座標以 `LEFT_MARGIN` 參數化 |
| board_guard 找不到或無法 grab | 二進位未部署／無執行權限／裝置節點不同 | 看 `board_guard.log`、`input_devices.txt`；必要時在 `board_guard.c` 調整 event 篩選並重新靜態編譯 |

---

## 8. 下次類似專案的重用清單

### 可直接重用的模式
- 四個元件分工（來源系統 → GAS/Sheets 中控台 → CI Renderer → 薄終端看板）。
- 「Sheets 當整合匯流排」＋定時同步觸發器＋純轉換函式可單元測試。
- Renderer 用 Jinja2 SVG → resvg → Pillow 灰階／旋轉；附 `--preview` 與 `--now` 讓版面開發不依賴雲端。
- GitHub Actions 產圖到孤兒 `board-assets` 分支、單一 amend commit、SHA 相同跳過。
- Kindle `eips`＋`rtcwake` 低功耗模式：先畫快取、抓圖驗證 PNG、md5/定期全刷、HTTP Date 校時、回報狀態、早醒判定、EVIOCGRAB 輸入守衛。
- 測試策略：Node vm 假 GAS、Python unittest、headless Chrome mock／CDP、線上唯讀 smoke、log 驅動診斷。

### 需要重新參數化的地方
| 項目 | 本專案作法 | 新專案替換 |
| :--- | :--- | :--- |
| 資料來源 | DayPilot Firestore `save/main.fields.data` | 新來源 API／資料庫；保持純轉換＋套用分離 |
| 任務/行程 schema | Tasks `id,date,category,task,note,done`；Schedule `weekday,periods,items` | 依需求定義，維持穩定 id 前綴方便同步治理 |
| 看板尺寸/方向 | 1024×758 設計 → 758×1024、rotate 270 | `BOARD_ROTATE`／`BOARD_LEFT_MARGIN`／版面常數 |
| 字型/文案 | Noto Sans TC；繁體中文 | 換字型檔、調整截字與測試 |
| 更新頻率 | GAS 每整點／:15／:30／:45 同步＋同步後自動 dispatch 產圖（05:00–22:45）、Kindle :10/:40、夜間停更 | GAS `dpScheduledSyncGate_` slot／`dpInSyncWindow_`／`compute_sleep_seconds` 一起改 |
| 秘密/路徑 | `APP_PIN`、`CSV_TOKEN`、`BOARD_PATH_TOKEN`、`GH_TOKEN` | 重新產生，不重用舊 token |
| 終端輸入 | PW1 無 evdev 電源鍵 → 早醒判定＋touch flag | 先量測裝置 `/proc/bus/input/devices` 與行為，再選 EVIOCGRAB／power key／手勢 |
| 圖片託管 | 同 repo 公開 `board-assets` 分支 | 依儲存庫公開性／成本調整（保持 raw URL 固定、快取可控） |

### 開工順序建議
1. 先做資料來源 → Sheets 的最小同步與純轉換測試。
2. 用本機 fixture 把 Renderer 版面做到可接受，再上 GitHub Actions。
3. 先用 GAS mock 把管理網頁互動測完，再部署 Web App。
4. 最後才碰 Kindle 硬體：先驗證 curl/eips/電量，再調睡眠與輸入守衛。
5. 每次大改前備份；每次部署後看 log／線上 smoke；實機更新後記得 KUAL 重啟。

### 完成定義（Definition of Done）
- [ ] 單元測試（Node＋Python）全綠，新增邏輯有對應測試
- [ ] 本機預覽圖與線上圖一致，無文字重疊／截字
- [ ] GAS live deployment 指向最新版本，端點與網頁功能正常
- [ ] 自動排程與手動觸發都跑過一次，失敗 fallback 不會清空資料
- [ ] Kindle 抓圖、顯示、回報、休眠、觸控攔截、電源鍵退出都實機驗證
- [ ] README／PROJECT_SUMMARY／PLAYBOOK 同步更新，祕密沒有進 repo
