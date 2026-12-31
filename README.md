# Kindle Paperwhite 1 每日作業與課表電子紙看板

把閒置的 **Kindle Paperwhite 1 (EY21, 韌體 5.6.1.1)** 改造成低功耗的作業與課表看板。
**所有原始資料只存在 Google Sheets**：手機用 GAS Web App 網頁維護；GitHub Actions 透過 GAS 的
CSV 端點讀取 Sheets，以 **SVG（Jinja2 → resvg-py → Pillow）** 渲染成 **1024×758 橫式黃金比例**看板，
轉成 8-bit 灰階並旋轉為 758×1024 供 Kindle `eips -g` 顯示；天氣取自 **Open-Meteo（免金鑰）**；
底部狀態列的 **Sync 時間與電量** 由雲端直接渲染（Kindle 每次更新時回報當時電量給 GAS）。
**不需要另外建任何網站**（不使用 flymymind.com、也不需要 GitHub Pages / Docusaurus）。

規格書：[SPEC.md](SPEC.md)（初版直式）、[SPEC_Layout_kindle.md](SPEC_Layout_kindle.md)（橫式版面 v2，含 `board_template.svg`）。
完整實作紀錄、遇到的問題與解法、部署現況見 [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md)。
可重用的執行細節、測試策略、維運 Runbook 與踩坑表見 [PLAYBOOK.md](PLAYBOOK.md)。

## 元件命名約定

討論時統一用以下四個名稱（實際上有四個角色，GAS 與 Renderer 是分開的）：

| 名稱 | 範圍 | 說明 |
| :--- | :--- | :--- |
| **DayPilot** | 外部來源（Firestore `daypilot-608e2`） | 行程、任務、完成紀錄、`prepareItems`（準備物品）的唯一來源 |
| **GAS 中控台** | Google Apps Script Web App ＋ Google Sheets（`Tasks`／`Schedule`） | 手機管理網頁、對外端點（`csv`／`report`／`status`／`kindle_log`／`daypilot_*`）、每整點與接續每 15 分鐘（:00／:15／:30／:45）的 DayPilot → Sheets 同步，並在同步成功後自動 `workflow_dispatch` GitHub Actions 產圖（不自行渲染圖片） |
| **Renderer（產圖器）** | GitHub Actions `kindle-board.yml` ＋ `renderer/` Python | 讀 GAS CSV／天氣／Kindle 狀態 → 產生 `board.png` 發佈到 `board-assets` 分支 |
| **Kindle 看板** | Kindle PW1 `kindle/update.sh` | 喚醒抓取 `board.png`、`eips` 顯示、回報電量（`action=report`）、休眠 |

### 更新頻率與資料流

- **DayPilot → GAS 中控台**：GAS 時間驅動觸發器每 **15 分鐘**（台灣 05:00–22:59 的 :00／:15／:30／:45）主動從 DayPilot Firestore 拉資料寫入 Sheets；不是由 Kindle 觸發，Kindle 回報電量也不會觸發 DayPilot 同步。也可由網頁／選單／`action=daypilot_sync` 手動同步。
- **GAS 中控台 → Renderer**：GAS 每次成功把 DayPilot 資料寫入 Sheets 後（`dpSyncEntry_`）就會呼叫 `codeMaybeDispatchScheduledBoard_()` 順便 `workflow_dispatch` `kindle-board.yml` 重新產圖：定時同步在台灣時間 05:00–22:59 的**每整點與接續每 15 分鐘（:00／:15／:30／:45，最後一次 22:45）** dispatch 一次（同一時段去重；需 `GH_TOKEN`／`GH_REPO`）；手動同步（網頁「重新整理」、選單「立即同步」、`action=daypilot_sync`）成功後也會立即 dispatch（不受時段／時段去重限制）。Renderer 讀取最新 CSV／`action=status` 並產圖。GitHub Actions 已移除 `schedule` cron（只由 GAS 或手動按鈕 `workflow_dispatch` 觸發）。GAS 網頁的「立即更新看板」按鈕可另行手動 `workflow_dispatch`。晚上 23:00–05:00 定時同步與自動更新皆不執行。GAS 網頁本身是開啟／操作時才載入 Sheets 資料，沒有自動推播。
  - 實作方式：Apps Script 的 `everyMinutes(15)` 無法保證對齊整點，因此 `syncDayPilot` 觸發器設為**每分鐘**，由 `dpScheduledSyncGate_()` 以 15 分鐘 slot（`yyyyMMdd-HH-quarter`）去重，每個 slot 只放行第一次呼叫；故正常在 :00／:15／:30／:45 執行，若 Google 排程延遲也會在該 slot 的第一個執行分鐘補跑。
- **Renderer → Kindle 看板**：Kindle 在 **05:00–22:59 每 30 分鐘**喚醒（對齊 :10／:40 抓圖）、23:00–05:10 休眠不更新；每次成功連網都會呼叫 `action=report&bat=XX` 回報當下電量與伺服器時間。GAS 在 :00／:15／:30／:45 產圖，Kindle 於 :10／:40 抓圖時，最近一次產圖（:00／:30）已約有 10 分鐘緩衝。
- **電量顯示**：看板 footer 的 `Sync: MM/DD HH:MM` 與電池百分比是「Kindle 最後一次回報」的伺服器時間與電量（由 Renderer 畫進 `board.png`），不是即時值；Kindle 若整晚沒有成功回報（Wi-Fi 逾時／休眠失敗／沒電），圖片會停在舊的 Sync 時間與舊電量。GAS 網頁 **LOG** 分頁的 **看板預覽**（最新 `board.png`）與 **Kindle 活動紀錄**（最近 20 筆回報時間／電量；另有 `action=kindle_log`）可確認 Kindle 最後活動時間。

```text
手機瀏覽器 ──PIN──▶ Google Apps Script Web App（管理介面 + CSV / report / status 端點）
                              │
                              ▼
                     Google Sheets (Tasks / Schedule)   ← 唯一資料來源
                              │ ?action=csv&sheet=...&key=<CSV_TOKEN>
                              ▼
        GitHub Actions（Python: Jinja2 + resvg-py + Pillow；GAS 每整點／:15／:30／:45 自動 dispatch＋手動按鈕）
          ├─ Open-Meteo 天氣 → weather.json
          ├─ GAS ?action=status → 上次回報的電量／同步時間
          └─ 內容有變才 amend 單一 commit 並 force-push
                              │
                              ▼
        看板儲存庫 board-assets 分支：kindle/<TOKEN>/board.png（固定 1 個 commit）
                              │ HTTPS（raw.githubusercontent.com）
                              ▼
                     Kindle Paperwhite 1（05:00–22:59 每 30 分鐘喚醒抓圖 → 回報電量 ?action=report；23:00–05:00 不更新）
```

## 目錄結構

```text
├── gas/
│   ├── Setup.gs              # 選單、一鍵建立工作表／樣式／驗證、每日重置、DayPilot 同步觸發器管理
│   ├── Code.gs               # Web App 後端：PIN 驗證、DayPilot ToDo 查詢／排序／立即同步、CSV／report／status、看板預覽、GitHub Dispatch
│   ├── DayPilotSync.gs       # DayPilot 同步：Firestore 雲端存檔 → 每週行程／必帶物品（Schedule）＋ ToDo（Tasks.dp_todo_）
│   ├── Index.html            # 手機優先單頁管理介面（DayPilot ToDo 唯讀清單／每週行程唯讀／LOG 看板預覽與活動紀錄）
│   ├── appsscript.json       # GAS 資訊清單（V8、台北時區、Web App 執行身分與存取權）
│   └── .clasp.json           # clasp 專案綁定（scriptId）
├── renderer/
│   ├── render_board.py       # CSV + 天氣/Kindle 狀態 JSON → 1024×758 橫式 SVG → 758×1024 灰階 PNG
│   ├── weather.py            # Open-Meteo 抓取與正規化（WMO 代碼 → 圖示類別／中文描述）
│   ├── templates/board.svg.j2  # 橫式黃金比例 SVG 模板（5 種向量天氣圖示、課表、待辦、狀態列）
│   ├── requirements.txt      # Pillow、Jinja2、resvg-py（Windows 另需 tzdata）
│   ├── fonts/                # NotoSansTC-Regular / Medium / Bold OTF
│   └── tests/                # unittest 單元測試（test_render_board.py、test_weather.py）
├── tests/
│   └── daypilot_sync_test.js # DayPilot 同步、ToDo、重新整理、排序與看板預覽的 Node.js 測試
├── .github/workflows/
│   └── kindle-board.yml      # 定時產圖、天氣/狀態抓取、amend + force-push board-assets 分支
├── kindle/
│   ├── update.sh             # Kindle 端喚醒／下載／刷新／回報電量／休眠腳本
│   ├── bin/board_guard       # 靜態 ARM EVIOCGRAB 輸入守衛（觸控吞掉、電源鍵退出看板模式）
│   ├── tools/board_guard.c   # board_guard 原始碼（musl arm-linux-musleabi 靜態編譯）
│   └── kual_extension/       # KUAL 啟動選單（config.xml、menu.json、start.sh、stop.sh）
├── PLAYBOOK.md               # 執行手冊：建置 Playbook、測試策略、維運 Runbook、踩坑表、重用清單
├── board_template.svg        # 橫式版面視覺基準範本（1024×758）
└── SPEC_Layout_kindle.md     # 橫式版面規格書
```

---

## 一、Google Apps Script 部署步驟

### 1. 建立試算表與指令碼專案

1. 建立一個新的 Google 試算表（例如「Kindle 作業看板」）。
2. 選單 **擴充功能 → Apps Script** 開啟綁定的指令碼專案。
3. 建立／貼上 `gas/` 下的檔案：
   - `Setup.gs`
   - `Code.gs`
   - `Index.html`（**檔案 → 新增 → HTML 檔案**，名稱輸入 `Index`）
   - `appsscript.json`（**專案設定 → 顯示 appsscript.json 資訊清單檔案** 後可看到並編輯）
4. 儲存。時區在 `appsscript.json` 已設為 `Asia/Taipei`。

> 也可以用 clasp 完成：在 `gas/` 目錄執行
> `clasp create --type sheets --title "Kindle 作業看板" --rootDir .`（記得改回 `appsscript.json`），再 `clasp push --force`。

### 2. 設定指令碼屬性

**專案設定 → 指令碼屬性 → 新增指令碼屬性**：

| 屬性 | 必填 | 說明 |
| :--- | :---: | :--- |
| `APP_PIN` | ✅ | 4～6 位數登入 PIN（例如 `2580`） |
| `CSV_TOKEN` | ✅ | 隨機英數字字串（建議 16 字元以上）。GitHub Actions 讀 CSV／狀態、Kindle 回報電量時驗證用；與 `BOARD_PATH_TOKEN` 分開產生 |
| `DAY_PILOT_SA_KEY` | 推薦 | DayPilot 同步：Firebase 專案 `daypilot-608e2` 的服務帳戶金鑰 JSON（唯讀 Firestore，見下方 §7）。**不可放進 repo** |
| `DAY_PILOT_UID` | 推薦 | DayPilot 帳號的 Firebase Authentication UID |
| `DAY_PILOT_EMAIL` | 選配 | 未設 `DAY_PILOT_UID` 時用來查 UID（需服務帳戶有 Firebase Authentication 讀取權限） |
| `GH_TOKEN` | 推薦 | GitHub PAT，供定時 DayPilot 同步後自動 `workflow_dispatch` 看板產圖、網頁「立即更新看板」按鈕呼叫 workflow_dispatch，以及 LOG 頁看板預覽讀取 GitHub Contents API。Fine-grained token 需給看板儲存庫 **Actions: Read and write**（若同時有 Contents: Read 可避免匿名 API 速率限制，沒有時預覽會自動改用公開讀取）；classic token 需 `repo`（私人儲存庫再加 `workflow`） |
| `GH_REPO` | 推薦 | 看板專案所在的 GitHub 儲存庫，格式 `owner/repo`；自動／手動看板產圖與 LOG 看板預覽都需要 |
| `GH_WORKFLOW_ID` | 選配 | workflow 檔名或 ID，預設 `kindle-board.yml` |
| `GH_REF` | 選配 | dispatch 要執行的分支，預設 `main`（需與實際預設分支一致） |
| `ARCHIVE_AFTER_DAYS` | 選配 | 已完成任務超過幾天自動刪除，預設 `14`；設 `0` 或 `off` 停用自動封存 |

> `KINDLE_BATTERY`、`KINDLE_SYNCED_AT_MS` 由 Kindle 回報端點自動寫入；`DAY_PILOT_UID`（若用 Email 查得）、`DAY_PILOT_LAST_SYNC_AT`、`DAY_PILOT_LAST_ERROR` 由 DayPilot 同步自動寫入，不需手動設定。

#### DayPilot 同步的一次性設定

1. 取得 Firebase 專案 `daypilot-608e2` 的服務帳戶 JSON 金鑰（角色 **Cloud Datastore 檢視者** 即可，唯讀），以及 DayPilot 帳號的 Firebase Authentication UID。
2. 到 Apps Script 編輯器 → 專案設定 → 指令碼屬性：
   - `DAY_PILOT_SA_KEY` = 整份服務帳戶 JSON
   - `DAY_PILOT_UID` = UID（或改設 `DAY_PILOT_EMAIL`）
3. 回到 Google 試算表分頁按瀏覽器重新整理（F5）——這就是「重新整理試算表」：綁定的 Apps Script 會重新執行 `onOpen`，自訂選單 **看板管理** 才會載入最新版本；若選單已在，直接點選即可。
4. 點 **看板管理 → ⟳ 立即同步 DayPilot 行程**（第一次會要求授權 UrlFetchApp），成功後再按 **③ 安裝 DayPilot 每 15 分鐘同步**（`setupAll()` 也會一併安裝）。也可以不點選單，直接呼叫下方 `action=daypilot_sync` 端點觸發同步。
5. 驗證：`<WEB_APP_URL>?action=daypilot_status&key=<CSV_TOKEN>` 應回傳 `has_sa_key:true`、`sa_key_valid:true`、`has_uid:true`、`sync_trigger_count:1`、`last_error:""`。

### 3. 初始化工作表

1. 回到試算表頁面重新整理，選單列會多出 **看板管理**。
2. 點 **看板管理 → ① 初始化／重設工作表**，首次執行需授權（進階 → 前往專案 → 允許）。
   會自動建立／校正 `Tasks` 與 `Schedule` 兩個分頁：標題列、欄寬、凍結首列、隔行變色、
   科目下拉、核取方塊、已完成刪除線、DAILY 淺藍標記；`Schedule` 會預填 weekday 1～5。
3. 點 **看板管理 → ② 安裝每日 00:05 重置排程**。
   每天台灣時間凌晨會自動把 `date == "DAILY"` 的 `done` 重設為 `FALSE`，並（預設）刪除
   超過 14 天且已完成的歷史任務。`setupSheets()` 可重複執行，不會清除既有資料。

### 4. 部署 Web App

1. 右上 **部署 → 新增部署作業 → 類型選「Web 應用程式」**。
2. 設定：
   - **執行身分**：`我`（Execute as: Me）
   - **誰可以存取**：`任何人`（Anyone）
3. 按 **部署** → 複製 **Web 應用程式 URL**（結尾為 `/exec`）。
   - 用 clasp：`clasp deploy --description "v1"`，再以 `clasp list-deployments` 找到 deploymentId。
   - 之後改程式碼：`clasp push --force` → `clasp version "<說明>"` → `clasp update-deployment <deploymentId> -V <版本> -d "<說明>"`，URL 不變。
4. 手機開啟該 URL → 輸入 `APP_PIN` → 可「加到主畫面」當作 App 捷徑。
   - 首次開啟會要求 PIN，通過後儲存在 `localStorage`，之後自動登入；按右上「登出」可清除。
   - 網頁上的 **⟳ 立即更新看板** 按鈕（位於底部分頁列最右側）會呼叫 `triggerBoardRender`，
     透過 GitHub API 立刻觸發產圖；30 秒冷卻防連點（按鈕文字顯示冷卻秒數）。需要先設定 `GH_TOKEN`／`GH_REPO`；平時由 GAS 在 05:00–22:59 每整點與接續每 15 分鐘（:00／:15／:30／:45）同步後自動觸發。

### 5. Web App 端點（`doGet`）

所有端點都免另外「發布到網路」，資料即時來自 Google Sheets；`key` 與指令碼屬性 `CSV_TOKEN` 不符時拒絕：

```text
Tasks CSV：    https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=csv&sheet=tasks&key=<CSV_TOKEN>
Schedule CSV： https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=csv&sheet=schedule&key=<CSV_TOKEN>
回報電量：     https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=report&key=<CSV_TOKEN>&bat=<0-100>
讀取狀態：     https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=status&key=<CSV_TOKEN>
DayPilot 狀態：https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=daypilot_status&key=<CSV_TOKEN>
DayPilot 同步：https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=daypilot_sync&key=<CSV_TOKEN>
Kindle 活動：  https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=kindle_log&key=<CSV_TOKEN>
```

- `action=csv`：Tasks 端點只輸出 DayPilot ToDo 同步列（`id` 以 `dp_todo_` 開頭；其他手動／歷史列不輸出）並自動略過核取方塊預設的空白列；Schedule 只輸出 weekday 1～7（週一～週日），`periods` 欄為當日行程文字（每行一項；DayPilot 同步時為 `HH:mm 任務名稱`，已完成項目前加 `✓ `）；日期 `YYYY-MM-DD`、布林 `TRUE/FALSE`。
- `action=report`：Kindle 更新腳本每次連網時呼叫（`bat` 為 0～100 整數），GAS 寫入
  `KINDLE_BATTERY` 與 `KINDLE_SYNCED_AT_MS`（伺服器時間），成功回傳純文字 `OK`。
- `action=status`：回傳 JSON `{"ok":true,"battery":88,"syncedAtMs":1798...}`；尚未回報時兩者為 `null`。
- `action=kindle_log`：回傳 Kindle 最近 20 次回報紀錄（最新在前）`{"ok":true,"log":[{"at":"yyyy-MM-dd HH:mm:ss","atMs":...,"battery":78}, ...]}`；由 `action=report` 自動寫入指令碼屬性 `KINDLE_REPORT_LOG`（環狀保留 20 筆）。
- `action=daypilot_status`：只回報是否已設定金鑰／UID、金鑰格式是否有效、專案 ID、同步觸發器數量、上次同步時間與錯誤訊息，以及自動產圖 dispatch 診斷（`board_auto_render_last_slot`／`board_auto_render_last_at`／`board_auto_render_last_error`）（**不回傳任何金鑰或 UID 內容**）。
- `action=daypilot_sync`：立即執行一次 DayPilot 同步（與選單「⟳ 立即同步 DayPilot 行程」相同），回傳 `{ok, today, weekday, tasks, inserted, updated, cleared, scheduleUpdated, itemsUpdated}`。
- 這些網址（含 `key`）要視為秘密，只放在 GitHub Secrets 與 Kindle 的 `update.sh`。

### 6. 網頁管理介面

Web App 首頁（輸入 PIN 後）有三個分頁：**待辦事項／每週行程／LOG**，底部列最右側是深色的 **⟳ 立即更新看板** 按鈕：

- **待辦事項（DayPilot ToDo 同步，唯讀 Keep 風格清單）**：
  - 資料只來自 DayPilot 存檔的 `todos`（ToDo 功能），由 `DayPilotSync.gs` 同步成 `Tasks` 的 `dp_todo_` 列；GAS 網頁與看板 CSV 都只顯示 `dp_todo_` 列（`Tasks` 內舊的手動／歷史列保留在 Sheets 但不顯示）。
  - 每列顯示 **☰ 拖曳把手**、唯讀圓角核取方塊（完成狀態由 DayPilot `isDone` 決定，已完成顯示打勾＋刪除線）、任務文字；不顯示科目／日期／備註標籤，也沒有新增、改名、勾選、刪除或細項設定（請在 DayPilot 操作，約 15 分鐘同步）。
  - 卡片上方 **⟳ 重新整理** 按鈕：呼叫 `refreshDayPilot(pin)` → `dpSyncEntry_(true)`，立即向 DayPilot 抓取最新存檔並同步 Tasks／Schedule（略過 05:00–22:59 時段限制），成功後也會立即 dispatch 看板產圖並重新載入清單。
  - 顯示順序為**未完成在前、已完成在後**（同組依 `Tasks` 工作表列順序；`getBoardData` 穩定分組）。
  - **拖曳排序**（桌機可用 ↑ ↓ 鍵）只調整 `Tasks` 工作表列順序，不改 DayPilot 資料；同步以 `id` 原地更新列，因此顯示順序會保留。
  - **GAS 端新增／刪除目前不可行**：測試服務帳戶對 Firestore 寫入回傳 `403 PERMISSION_DENIED`（目前角色為唯讀）；且 DayPilot App 本地存檔可能覆寫雲端變更。若日後在 Google Cloud IAM 將服務帳戶改為可寫角色（例如 Cloud Datastore User）或合作夥伴提供寫入 API，才可實作由 GAS 直接增減 `todos`。
  - 原快捷新增列、行內改名表單與 LOG 活動紀錄已移除（活動紀錄移至 LOG 分頁）；舊任務 CRUD 與排程編輯 RPC（`addTask`／`updateTask`／`renameTask`／`toggleTask`／`deleteTask`／`updateSchedule*`）亦已清除，網頁只保留唯讀查詢、`reorderTasks`、`refreshDayPilot` 等實際使用中的 API。
- **每週行程**（週一～週日、無節次；行程與必帶物品都以 DayPilot 為主、全程唯讀）：
  - 每天的 **行程** 為唯讀顯示（來自 DayPilot 同步的 `Schedule.periods`，標示「DayPilot 自動同步，唯讀」；已完成項目以灰階顯示、無項目符號，長行續行對齊時間後方；無行程時顯示「尚無行程（等待 DayPilot 同步）」）。
  - 每天的 **必帶物品** 也改為唯讀顯示（來自 DayPilot 任務的 `prepareItems`，標示「DayPilot 自動同步，唯讀」；空值顯示「無特別攜帶物品」；今天那列會標示「今天」）。
    原本的「儲存整週必帶物品」按鈕、textarea 與 `updateScheduleItemsWeek` 端點已移除；直接在 Sheets 手動改 `items` 會在下次 15 分鐘同步被 DayPilot 覆寫。
- **LOG**：
  - 上方 **看板預覽** 卡片：切到此分頁時呼叫 `getBoardPreview(pin, force)`，由 GAS 透過 GitHub Contents API 讀取 `board-assets` 分支最新的 `kindle/<16碼>/board.png`，以 base64 回傳後在網頁旋轉 90° 成橫式預覽（不在前端暴露圖檔路徑）。GAS 端快取 5 分鐘；按 **⟳ 重新整理** 會帶 `force=true` 強制重抓。
  - 下方 **Kindle 活動紀錄** 卡片：顯示最近 20 筆 Kindle 回報時間與電量（來自 `getBoardData.kindleLog`，需重新整理頁面更新）。

### 7. DayPilot 每日行程同步（`DayPilotSync.gs`）

看板的每日行程與 DayPilot 同步：資料來源是 DayPilot 的 Firebase Firestore 雲端存檔
`projects/daypilot-608e2/databases/(default)/documents/users/{UID}/save/main` 的 `fields.data`（JSON 字串）。
同步在 GAS 內執行（服務帳戶 JWT → Firestore REST），不需要額外伺服器；GitHub Actions 只負責讀 Sheets CSV 產圖：

| 看板 | DayPilot 來源 | 規則 |
| :--- | :--- | :--- |
| 每週行程（`Schedule.periods`，顯示在看板右欄「今日行程」下方） | 每個星期幾**有提醒時間 `scheduledTime`** 的任務 | 依時間排序，每行 `HH:mm 任務名稱`；已完成項目前加 `✓ `（看板與網頁以灰階顯示） |
| 必帶物品（`Schedule.items`，顯示在看板左欄最下方「必帶物品提醒」框） | 每天有上板任務的 `prepareItems` 字串陣列 | 依行程順序（有時間按時間升冪、無時間接在後維持原順序）收集、去重保留第一次、以「、」串接；該星期幾下一次出現日（今天含在內）Open-Meteo `precipitation_probability_max >= 40` 時在末尾加「雨傘」（已含不重複）；只寫 `items` 欄，保留 `periods` 與其他欄位 |
| 待辦事項（`Tasks`，顯示在 GAS 網頁與看板左欄「待辦事項」下方） | DayPilot ToDo 功能的 `todos` 陣列（`[{id, text, isDone, rewarded, createdAt}]`；舊存檔沒有此 key → 空清單） | `id = dp_todo_<todo.id>`、`date = DAILY`、`category = 其他`、`task = text`、`note = ''`、`done = isDone === true`；保留 todos 陣列順序、同步全部項目（含已完成，前端顯示刪除線）、略過缺 id／空白文字、重複 id 取第一筆；只更新／清除 `dp_` 列，其他列不動；`resetDailyTasks` 不會重設 `dp_todo_` 列的 done |

- 不上板（指行程與必帶物品的 mission）：系統預設任務（`fromPresetId` 有值）、宣佈「無法完成」的任務、上週以前已完成的單次任務、
  已完成專案的殘留、週數耗盡的週期任務、還沒到開始日（`startDate`）的任務。
- 行程完成狀態（Schedule.periods 的 `✓ ` 前綴）：週期任務看 `completedLog` 本週是否有該任務 id（DayPilot 若還沒開啟本週，`isCompleted`
  會停在上一週的 `true`，不可直接信）；單次任務看 `isCompleted`。沒有 `scheduledTime` 的 mission 只貢獻 `prepareItems`，不再加入 `Tasks`。
- 同步只在台灣時間 05:00～22:59 的每整點與接續每 15 分鐘（:00／:15／:30／:45）執行（`⟳ 立即同步 DayPilot 行程` 可略過時段限制手動執行）；
  讀取失敗時**不會改動**任何工作表，看板維持原內容；結果寫在 `DAY_PILOT_LAST_SYNC_AT`／`DAY_PILOT_LAST_ERROR`。
- **準備物品（`prepareItems`）規則**：DayPilot 每張任務卡的 `prepareItems` 為字串陣列（已正規化 trim、去重、每項最多 30 字、最多 12 項）；舊存檔沒有此 key 或格式壞掉一律視為 `[]`。只讀任務上的 `prepareItems`（專案已帶入每週實例）。被既有規則排除的任務（預設、無法完成、已完成專案、週數耗盡、未到 startDate、上週以前完成的單次）不會貢獻物品。
- **雨傘規則**：GAS 同步時抓 Open-Meteo `daily=precipitation_probability_max&timezone=Asia%2FTaipei&forecast_days=7`（與 `renderer/weather.py` 相同預設座標 `WEATHER_LAT=25.036`／`WEATHER_LON=121.446`，可用 ScriptProperties 覆寫）；每個 weekday 對應「從今天起算下一次出現日」（今天含在內，例如週五的週一＝下週一，全部落在 7 天預報內）。該日機率 `>= 40` → 末尾加「雨傘」，`< 40`／無值／抓取失敗（HTTP 非 200、網路錯誤、JSON 壞掉）→ 不加雨傘，只記一行 warning，其餘照常同步寫入，不讓同步失敗。抓取失敗會自動重試一次（間隔 400ms）；若兩次都失敗，warning 與時間會寫入指令碼屬性 `DAY_PILOT_LAST_WEATHER_WARN`，可由 `action=daypilot_status` 的 `last_weather_warn` 查看，成功後自動清除。
- `dpApplySchedule_` 同時更新 `periods`（`scheduleUpdated`）與 `items`（`itemsUpdated`）：只寫這兩欄並設 `@` 文字格式、`=` 開頭加單引號，內容相同就跳過；沒有物品且不下雨時寫入空字串（會清掉舊的手動內容，DayPilot 是唯一來源）。
- 注意：`dp_todo_` 列由 DayPilot ToDo 管理（網頁為唯讀；拖曳排序只改工作表列順序），直接在 Sheets 改文字或完成狀態會在下次同步被覆寫；
  `Schedule.periods` 與 `Schedule.items` 也都由 DayPilot 同步管理，手動改 Sheets 會在下次同步被覆寫。

---

## 二、GitHub 設定

看板儲存庫建議為 **Public**，Kindle 才能免驗證向 `raw.githubusercontent.com` 下載圖片。
儲存庫內只有程式碼與渲染後的 PNG，資料本身留在 Google Sheets（需 `key` 才能讀取 CSV）。

### 1. Secrets（Settings → Secrets and variables → Actions → Secrets）

| Secret | 說明 |
| :--- | :--- |
| `TASKS_CSV_URL` | Tasks CSV 端點網址（含 `key=<CSV_TOKEN>`）；workflow 也由此推導 `action=status` 網址 |
| `SCHEDULE_CSV_URL` | Schedule CSV 端點網址（含 `key=<CSV_TOKEN>`） |
| `BOARD_PATH_TOKEN` | 隨機 **16 字元英數字**，組成隱藏路徑 `kindle/<TOKEN>/board.png`，同時要填入 `kindle/update.sh` 的 `BOARD_URL` |
| `DEPLOY_PAT` | 選配。只有當看板儲存庫與要推送圖檔的儲存庫**不同**時才需要（對部署儲存庫需有 Contents 讀寫權限） |

產生隨機 token：

```bash
openssl rand -hex 8       # BOARD_PATH_TOKEN（剛好 16 個十六進位字元）
openssl rand -hex 16      # CSV_TOKEN（32 字元，填入 GAS 指令碼屬性）
```

### 2. Variables（選配，Settings → Secrets and variables → Actions → Variables）

| Variable | 預設值 | 說明 |
| :--- | :--- | :--- |
| `DEPLOY_REPO` | 目前儲存庫 | 要推送圖檔的儲存庫 `owner/repo` |
| `DEPLOY_BRANCH` | `board-assets` | 存放 `kindle/<TOKEN>/board.png` 的獨立分支（不存在時 workflow 會自動建立孤兒分支） |
| `BOARD_ROTATE` | `270` | 旋轉方向：`270`（順時針 90°，設計畫布左緣→直式影像頂端）或 `90`（逆時針 90°）；需與支架擺放方向一致 |
| `BOARD_LEFT_MARGIN` | `40` | 最左側預留寬度；Kindle 原生狀態列仍啟用時用 `40`，停用 framework 狀態列後可設 `20`（規格書預設） |
| `WEATHER_PLACE` | `新北市新莊區` | 氣象區顯示的地區名稱 |
| `WEATHER_LAT` / `WEATHER_LON` | `25.036` / `121.446` | Open-Meteo 座標（新莊區） |

- **預設（同儲存庫）**：不需要任何 Variable，使用內建 `GITHUB_TOKEN`（workflow 已宣告 `permissions: contents: write`；若無法 push，請到 **Settings → Actions → General → Workflow permissions** 開啟讀寫權限）。
- 圖檔只會放在 `board-assets` 分支，不會動到 `main`，也不會觸發任何網站重建。

### 3. 工作流程行為

`.github/workflows/kindle-board.yml`：

1. 觸發方式：
   - **唯一自動觸發：GAS 同步成功後 `workflow_dispatch`** — `dpSyncEntry_` 寫入 Sheets 成功後呼叫 `codeMaybeDispatchScheduledBoard_()`；定時同步於台灣時間 05:00–22:59 的每整點與接續每 15 分鐘（:00／:15／:30／:45；最後 22:45）dispatch 一次（以 `BOARD_AUTO_RENDER_LAST_SLOT` 去重；23:00–04:59 不觸發）；手動同步成功後 force 立即 dispatch，不受夜間與同 slot 去重限制（也不會佔用定時 slot）。
   - 已移除 GitHub Actions `schedule` cron（平台排程可能延遲或漏跑，且會與 GAS 固定時段重複觸發）。
   - 也支援 GitHub 手動 Run workflow，或 GAS 網頁「立即更新看板」按鈕觸發 `triggerBoardRender`（共用同一 dispatch 實作）。
2. 安裝 Pillow／Jinja2／resvg-py、確認三種字型 OTF（repo 已內含 Regular/Medium/Bold；缺檔才自動下載）、執行單元測試。
3. 抓 **Open-Meteo** 天氣（免金鑰）到 `/tmp/weather.json`；抓取失敗時仍會產圖，氣象區顯示「尚無天氣資料」。
4. 由 `TASKS_CSV_URL` 推導 `action=status` 端點，取得上次 Kindle 回報的電量／同步時間；失敗時 footer 顯示 `--%` 與 `--/-- --:--`。
5. 執行 `python renderer/render_board.py`：輸出 `/tmp/board.png`（758×1024 L 灰階）與 `/tmp/board_preview.png`（1024×758 未旋轉預覽）。
6. 發佈到 `board-assets` 分支（不存在則建立孤兒分支）：
   - 與既有 `kindle/<TOKEN>/board.png` SHA-256 **相同** → 直接結束。
   - **不同** → `git commit --amend --no-edit` + `git push --force`，分支永遠只保留 **1 個 commit**（因為 Sync 時間／電量／天氣會變動，不再讓歷史膨脹）。
7. 驗證：

```bash
curl -I "https://raw.githubusercontent.com/<owner>/<repo>/board-assets/kindle/<BOARD_PATH_TOKEN>/board.png"
# 期待 HTTP 200 與 content-type: image/png
```

> `raw.githubusercontent.com` 的快取時間約 5 分鐘；Kindle 為定時喚醒抓圖，會自然拿到最新版本。

---

## 三、本機渲染與單元測試

```bash
pip install -r renderer/requirements.txt

# 單元測試（標準庫 unittest，共 102 項）
python -m unittest discover -s renderer/tests -p "test_*.py" -v

# DayPilot 同步轉換／ToDo／重新整理／排序／預覽／自動產圖測試（Node.js，共 21 項，不需要 Apps Script 環境）
node tests/daypilot_sync_test.js

# 抓天氣 JSON（可選；不給 WEATHER_JSON_PATH 時看板顯示「尚無天氣資料」）
python renderer/weather.py --output dist/weather.json

# 用 mock CSV 產生預覽圖（1024×758）與 Kindle 圖（758×1024）；--now 僅供預覽
python renderer/render_board.py \
  --tasks-file renderer/tests/fixtures/tasks_sample.csv \
  --schedule-file renderer/tests/fixtures/schedule_sample.csv \
  --weather-file dist/weather.json \
  --preview dist/preview.png \
  --output dist/board.png \
  --now 2026-12-21T15:59
```

正式執行（等同 CI 使用方式）：

```bash
export TASKS_CSV_URL="https://script.google.com/macros/s/.../exec?action=csv&sheet=tasks&key=..."
export SCHEDULE_CSV_URL="https://script.google.com/macros/s/.../exec?action=csv&sheet=schedule&key=..."
export OUTPUT_PATH="dist/board.png"
export PREVIEW_PATH="dist/preview.png"                # 選配
export WEATHER_JSON_PATH="dist/weather.json"         # 選配
export KINDLE_STATUS_JSON_PATH="dist/status.json"    # 選配
export BOARD_ROTATE="270"                            # 90 或 270（預設 270）
export BOARD_LEFT_MARGIN="40"                        # 預設 40（Kindle 狀態列啟用時）
# 選配：FONT_BOLD_PATH / FONT_MEDIUM_PATH / FONT_REGULAR_PATH；未設定時找 renderer/fonts 或系統字型
python renderer/render_board.py
```

`renderer/fonts/` 已放置 `NotoSansTC-Regular.otf`、`NotoSansTC-Medium.otf`、`NotoSansTC-Bold.otf`
（來源：<https://github.com/notofonts/noto-cjk>，SIL Open Font License 1.1）。

狀態 JSON（`KINDLE_STATUS_JSON_PATH`）格式：
`{"ok": true, "battery": 88, "syncedAtMs": 1798174084462}`（`battery` 0–100、`syncedAtMs` 毫秒 epoch；
缺失時顯示 `--%` 與 `Sync: --/-- --:--`）。

版面規則摘要（v2.4 橫式 1024×758，依 `LEFT_MARGIN` 參數化；座標以 `LEFT_MARGIN=20` 的幾何說明，預設 40 時左欄內容為 x 64–392）：

- **黃金比例分割**：左欄（x 20–404）放「日期＋氣象」與下方「待辦事項」任務清單；右欄（x 404–1024）放「今日行程」標題＋星期徽章、
  DayPilot 行程清單與底部必帶物品框；底部狀態列 y 712–758；主分隔虛線 x=404（y 20–712，2px、8 6）、左欄水平虛線 y=344（1.5px、5 5）。
- **左上：日期＋氣象**：
  - 日期 `YYYY/MM/DD` 44 Bold 與 `(五)` 30 Bold 在左欄最上方（x=lx、基線 76/74）。
  - 氣象區在日期下方：地區 18 Bold（基線 122）＋`[今日]`（白底黑框，<22:30）／`[明日]`（黑底白字，≥22:30，含 22:30）；
    5 種向量圖示 96×85（y=140）；描述 24 Bold（162）、高低溫 48 Bold（218，過寬自動縮字）、體感 22 Medium（246）；
    最高降雨機率（水滴＋15 Medium 標籤＋28 Bold %）；204×40 膠囊（y=278，文字 20 Bold）：降雨機率 ≥40% 黑底「建議攜帶雨具」，
    否則白底黑框「注意保暖外套」（最低溫 <16°C）或「降雨機率低」。
- **左下：「待辦事項」（精簡任務列）＋必帶物品框**：
  - 標題 30 Bold「待辦事項」在 y=380；**不再顯示待辦完成度**（原本右側的「已完成 X / Y」與進度條已移除）。
  - 任務列從 y=394 開始、寬度 lw，可用高度至 `TASKS_BOTTOM=605`（留 10px 給下方必帶物品框）；
    列高依筆數自動調整以全部放進 211px：
    1–3 筆 56、4 筆 52、5 筆 42、6 筆 35、7 筆 30、8 筆 26（全部顯示）；
    >8 筆列高 26，顯示前 7 筆＋第 8 列溢出提示 `...尚有 N 項未顯示`。
    列高 <48 時字型與元件等比例縮小（任務基準字型 **26 Bold**（原 22 放大 2 級 +4px）；下限：任務 18、備註 12；任務文字起點 `task_x = max(符號寬+8, round(32×scale))`，不預留科目欄位）。
  - 列首符號改為**小圓點**：空心圓＝待辦、實心黑圓＝逾期、空心愛心＝例行（DAILY）、灰底白勾圓＝已完成；**不顯示科目膠囊／類別標籤**，任務 Bold 緊接符號、右對齊備註；
    已完成列灰字＋刪除線；過長文字以「…」截斷；無任務顯示置中提示。
  - **必帶物品框（移到左欄最底下）**：x=lx、寬 lw（M40 為 64..392）、**y 615–692（高 77）**；高度為原本 96px 的 80%（96×0.8→77），並由 y 592 往下移動框高的 30%（≈23px→615），底部距 footer 分隔線 20px。
    非空為 `#1A1A1A` 底＋「必帶物品提醒」18 `#CCC`＋白 26 Bold（單行線 y665；若折到兩行改用 22px 字級、行 y662/684 以維持框內；文字寬度 lw−38）；空為虛線框「無特別攜帶物品」24 Medium（基線 661）。內容來自 `Schedule.items`（DayPilot `prepareItems`＋雨傘規則）。
- **右欄：「今日行程」＋星期徽章＋行程進度＋行程清單**：
  - 右上標題 **34 Bold**（`今日行程`／`明日行程`／`下週一行程`，22:30 切換：22:30 前今日、22:30（含）起明日；週日 22:30（含）後「下週一行程」；原 30 放大 2 級）
    ＋星期徽章 56×28（18 Bold，支援週一～週日，x 依標題寬度動態定位，y 42–70）。
  - **行程完成度（標題後方右對齊 `rr`）**：`已完成 X / Y` 16 Bold（基線 y=50）＋進度條 160×10（y=56，黑框白底填黑進度）；X＝目前顯示日程（今日／明日／下週一）中帶 `✓ ` 的已完成項目數、Y＝該日行程總項目數（含溢位收合的項目）；無行程時顯示 `已完成 0 / 0`、進度條不填色。
  - 行程清單（DayPilot 同步結果，每行 `HH:mm 任務名稱`）：每項前方依字級畫**小方框**：未完成＝空心黑框（☐），已完成＝灰框帶勾（🗹）；文字接在方框右側。
    已完成項目文字灰階 `#777777`、未完成全黑 `#000000`（資料中的 `✓ ` 標記只用於判斷完成，不會畫出）。
    在 y 96–580、寬 rw 的空間**動態計算可容納的項目數**：先從 36→18px 逐步嘗試，優先選能完整放入所有項目的最大字級（長行最多折 2 行；有 `HH:mm ` 時間前綴時，續行縮排到時間（含空白）之後，與任務文字起點對齊）；若最小字級 18px 仍放不完，才塞入當下可容納的最多項目（含雙行折行與間距）並在最後一列顯示灰字 `...尚有 N 項`（N＝實際未顯示數），不提早收合留白、也不超出 y=580；無行程顯示「無行程安排」。
    間距預設 **loose-dashed**：行高係數 1.22、項目間距 0.40（36px 字級時行高 44、間距 14；週一 7 項仍維持 36px），項目之間加細虛線（`#AAAAAA`、1.2px、`4 4`，最後一項下方不畫線）。可用 `--agenda-style` 切換 `current`（舊間距）、`loose`（放寬無虛線）、`loose-dashed`（預設）。
  - 右欄下方（原必帶物品框位置 y615–692）改為留白；必帶物品框已移到左欄最底下。
- **底部狀態列**：左側 `Open-Meteo · Google Sheets` 15 Regular `#666`；右側依序為
  **圖例**只有「○待辦、◉完成」兩種（向量小圓點＋15 Medium，置於 Sync 前方）、`Sync: MM/DD HH:MM` 18 Medium、
  向量電池 34×18＋百分比 18 Bold（全部由雲端直接渲染，Kindle 端不用 eips 疊印）。
- **輸出**：預覽圖 1024×758、Kindle 圖 758×1024，皆為 mode `L`、8-bit 灰階、無 alpha；
  `BOARD_ROTATE=270`（預設，順時針 90°）會把設計畫布左緣轉到直式影像頂端，對應 Kindle 原生狀態列位置。

---

## 四、Kindle 端安裝

### 前置

- Kindle Paperwhite 1 已越獄，並安裝 KUAL 與 MRPI。
- 已把適用 ARMv7 (`armel`)、靜態編譯且支援 TLS 1.2+ 的 `curl` 放到 `/mnt/us/bin/curl`，
  以及現代根憑證包 `/mnt/us/bin/ca-bundle.crt`。
- 螢幕保護程式：`update.sh` 啟動時會執行
  `lipc-set-prop com.lab126.powerd preventScreenSaver 1`，`stop.sh` 會還原為 0。
- 輸入守衛：已把靜態 ARM 執行檔 `board_guard` 放到 `/mnt/us/bin/board_guard`（原始碼 `kindle/tools/board_guard.c`）。
  看板模式期間以 `EVIOCGRAB` 獨佔所有觸控裝置：**畫面上亂按完全無反應**（framework 收不到觸控事件）；有觸控事件時寫 `/tmp/board_touch_event` 供判斷是否為觸控喚醒。
  PW1 的電源鍵不在 `/dev/input/event*`（實機只有 `event0 cyttsp`），因此**按一下電源鍵喚醒裝置時，`update.sh` 以「提早醒來且非充電、也沒有觸控事件」判定為電源鍵**，結束看板模式、恢復 Pillow／回首頁；若日後有 evdev `KEY_POWER` 裝置，守衛也會直接寫 `/tmp/board_exit_request`。退出後即可正常操作 Kindle 或再從 KUAL 啟動看板。
  本機重新編譯（WSL/Ubuntu + musl.cc 工具鏈）：`arm-linux-musleabi-gcc -O2 -Wall -Wextra -static -no-pie -s -o board_guard board_guard.c`。

### 複製檔案

```sh
mkdir -p /mnt/us/dashboard /mnt/us/bin /mnt/us/extensions/homework-board

# 1) 更新腳本：先編輯 BOARD_URL 與 REPORT_URL（換掉 REPLACE_* 預留值），
#    或直接使用部署時已填好的版本（kindle_jailbreak_work/kindle_deploy/update.sh）
cp update.sh /mnt/us/dashboard/update.sh

# 2) 輸入守衛（靜態 ARM 執行檔）
cp bin/board_guard /mnt/us/bin/board_guard

# 3) KUAL 擴充選單
cp kual_extension/config.xml kual_extension/menu.json \
   kual_extension/start.sh  kual_extension/stop.sh \
   /mnt/us/extensions/homework-board/

chmod +x /mnt/us/dashboard/update.sh /mnt/us/bin/board_guard /mnt/us/extensions/homework-board/*.sh
```

> 檔案必須是 Unix LF 換行；若在 Windows 編輯過，請先轉成 LF 再複製到 Kindle。
> 更新 `update.sh` 後要在 KUAL 重新按 **Start Homework Board**（`start.sh` 會先殺掉舊的迴圈程序再啟動新腳本）。

`update.sh` 內兩個網址：

```sh
BOARD_URL="https://raw.githubusercontent.com/<owner>/<repo>/board-assets/kindle/<BOARD_PATH_TOKEN>/board.png"
REPORT_URL="<WEB_APP_URL>?action=report&key=<CSV_TOKEN>"
```

### 使用

1. 開啟 KUAL → **Homework Board**：
   - **Start Homework Board**：背景啟動 `/mnt/us/dashboard/update.sh`，PID 寫入 `/tmp/board.pid`。
     腳本啟動後會立即啟動 `board_guard` 攔截觸控、停用 Pillow 狀態列，再等 4 秒（讓 KUAL 關閉）後用 `eips` 顯示快取的
     `/mnt/us/dashboard/board_cur.png`，因此不必等 Wi-Fi 就有畫面；之後 Wi-Fi 連線下載到相同圖片時
     不會重複全刷，內容有變才重繪。
   - **看板模式操作**：螢幕上隨意觸控完全沒有反應（不會開啟書本或書庫）；**按一下電源鍵**（裝置在休眠中會先喚醒）才會退出看板模式、還原 Kindle 介面（回首頁）。
     退出後可正常操作 Kindle，或從 KUAL 再按 **Start Homework Board**。
   - **Stop Homework Board**（KUAL 選單；需先退出看板模式）：依 PID 終止腳本、結束 `board_guard`、清除喚醒鬧鐘、
     恢復 Pillow／螢幕保護程式並回首頁。
2. 除錯：`tail -f /mnt/us/dashboard/update.log`；守衛啟動與抓到哪些輸入裝置記錄在 `/mnt/us/dashboard/board_guard.log`；
   開機時 `/proc/bus/input/devices` 會複製到 `/mnt/us/dashboard/input_devices.txt`；
   目前畫面圖檔快取在 `/mnt/us/dashboard/board_cur.png`；每次下載原始檔保留在 `/mnt/us/dashboard/last_download.bin`。
3. 每次週期流程：
   - 守衛以 `EVIOCGRAB` 獨佔含 `ABS_X`／`ABS_MT_POSITION_X` 的觸控裝置（事件直接丟棄，不傳給 Kindle framework）；任何觸控事件會建立 `/tmp/board_touch_event`。
     若系統有 evdev 電源鍵（含 `KEY_POWER` 等）也會獨佔並在按下時寫 `/tmp/board_exit_request`。PW1 實機只有觸控 evdev，電源鍵由下方「提早醒來」規則處理。
   - 開 Wi-Fi → 最多等 60 秒取得 IP（期間每 10 秒重送 `wirelessEnable 1`；逾時保留目前畫面）。
   - `curl -sSL --max-time 20 --cacert ... -D headers -o /tmp/board_new.png "$BOARD_URL"`，以回應的 `Date:` 標頭校準時鐘。
   - 驗證檔案 > 5000 bytes 且前 8 bytes 為 PNG 檔頭 → 比對 md5；有變更或每 4 次成功連線才 `eips -c` + `eips -g` 全刷。
   - 以 `gasgauge-info -s` 讀取目前電量，呼叫 `REPORT_URL&bat=XX` 回報 GAS（伺服器時間即看板顯示的 Sync 時間）。
   - 關閉 Wi-Fi 後，若本輪有顯示看板（下載更新或啟動顯示快取），會**等待 20 秒再 `eips -g` 重新顯示目前看板一次**（等待期間仍會偵測退出請求），覆蓋狀態列更新造成的殘影。
   - 關閉 Wi-Fi，依台灣時間休眠（**每 30 分鐘一次，23:00–05:00 不更新**；喚醒時間對齊 :10 與 :40）：
     | 時段 | 睡眠方式 |
     | :--- | :--- |
     | 05:00–22:59 | 睡到下一個 :10 或 :40（每 30 分鐘；22:40 之後直接睡到隔日 05:10） |
     | 23:00–04:59 | 不更新，睡到隔日 05:10（讓 05:00 的雲端產圖先完成） |
     - 對應 GAS 在 05:00–22:59 每整點與接續每 15 分鐘（:00／:15／:30／:45）自動 dispatch 產圖；Kindle 於 :10/:40 抓圖時，最近一次產圖（:00／:30）已有 10 分鐘緩衝，避開 raw 快取與 workflow 延遲。
   - 執行 `rtcwake -d /dev/rtc1 -m mem -s "$SLEEP_SEC"`；醒來後留 1 秒讓守衛處理喚醒事件：有電源鍵退出旗標就退出看板模式；
     若比預計時間提早超過 60 秒醒來且非充電：有觸控旗標 → 視為觸控喚醒（已攔截），不更新、重新休眠；沒有觸控旗標 → 視為 **電源鍵喚醒 → 退出看板模式、恢復 Kindle 首頁**。
     正常排程醒來則等 3 秒進入下一輪。
   - USB 接電腦或接充電器（`isCharging=1`）時不連網、不休眠，每 5 秒待命（期間觸控仍被攔截）；拔線後恢復。
4. 斷網測試：關閉 Wi-Fi 或填錯 URL 時，log 會記錄逾時／錯誤，畫面維持不變並照常 `rtcwake` 休眠，不會卡死。
   電量回報失敗只寫 log，不影響刷圖與休眠；`board_guard` 找不到或啟動失敗時會寫入警告 log，看板仍會運作但觸控不會被攔截。
