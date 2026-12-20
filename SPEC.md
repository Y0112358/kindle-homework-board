# Kindle Paperwhite 1 (EY21) 每日作業與課表電子紙看板 — 系統技術規格書

## 1. 專案目標與系統架構

將閒置的 **Kindle Paperwhite 1 (EY21, 韌體 5.6.1.1)** 改造為低功耗電子紙作業與課表看板。系統分為四個解耦模組，確保資料維護零門檻、終端極低功耗，且不影響現有 Docusaurus 網站（`study.flymymind.com`）之主建置流程。

### 1.1 系統拓撲與資料流

```text
[手機 / 瀏覽器]
     │ (HTTPS + PIN 驗證)
     ▼
[Google Apps Script Web App] ◄──► [Google Sheets (單一試算表)]
     │ (1. 初始化樣式與驗證)             ├─ Tab 1: Tasks (發布為唯讀 CSV)
     │ (2. 手機端 CRUD 介面)             └─ Tab 2: Schedule (發布為唯讀 CSV)
     │ (3. 每日 00:05 重置 DAILY)                  │
     │ (4. 選配: 觸發 GitHub Dispatch)             │ (HTTP GET CSV)
     ▼                                             ▼
[GitHub Actions (Cron + Dispatch)] ◄───────────────┘
     │ 執行 Python (Pillow) 渲染 758x1024 8-bit 灰階 PNG
     │ 比對 SHA-256，僅有變動時推送至部署分支
     ▼
[[study.flymymind.com/kindle/](https://study.flymymind.com/kindle/)<RANDOM_TOKEN>/board.png]
     ▲
     │ (每小時定時喚醒，靜態編譯 curl + TLS 1.2+)
[Kindle Paperwhite 1 (EY21)]
     └─ rtcwake 休眠 -> 啟用 Wi-Fi -> 下載驗證 PNG -> eips 刷圖 -> 疊印電量 -> 關閉 Wi-Fi
```

### 1.2 專案目錄結構

```text
kindle-homework-board/
├── SPEC.md
├── gas/                          # Google Apps Script (綁定於 Google Sheets)
│   ├── Setup.gs                  # 一鍵建立工作表、欄位格式、樣式、驗證與排程觸發器
│   ├── Code.gs                   # Web App 後端邏輯 (doGet, CRUD API, PIN 驗證, GitHub Dispatch)
│   └── Index.html                # 手機優先 (Mobile-First) 單頁管理介面
├── renderer/                     # 雲端產圖引擎
│   ├── render_board.py           # 讀取雙分頁 CSV 並渲染 758x1024 灰階 PNG
│   ├── requirements.txt          # Pillow>=10.0.0
│   └── fonts/                    # 存放 NotoSansTC-Bold.ttf / NotoSansTC-Regular.ttf (或由 CI 下載)
├── kindle/                       # Kindle Paperwhite 1 終端腳本
│   ├── update.sh                 # 核心喚醒、抓圖、刷屏、疊印電量與休眠腳本
│   └── kual_extension/           # KUAL 啟動選單設定檔
│       ├── config.xml
│       └── menu.json
└── .github/
    └── workflows/
        └── kindle-board.yml      # 定時產圖與推送至 study.flymymind.com 部署分支
```

---

## 2. 資料模型與 Google Sheets 樣式規格 (`gas/Setup.gs`)

### 2.1 工作表結構 (Schema)

#### 工作表 1：`Tasks`（每日作業與待辦）
| 欄 | 標題 | 資料型別 / 驗證 | 欄寬 (px) | 說明 |
| :--- | :--- | :--- | :--- | :--- |
| A | `id` | 字串 (UUID 或時間戳) | 80 (隱藏或淡灰) | 供 Web UI 精準更新/刪除單列使用 |
| B | `date` | 文字 / 日期 (`YYYY-MM-DD` 或 `DAILY`) | 115 | 格式設為純文字 `@`，避免 Sheets 自動轉型造成解析異常 |
| C | `category` | 下拉選單 | 90 | 選項：`國語`, `數學`, `英語`, `自然`, `社會`, `例行`, `其他` |
| D | `task` | 純文字 | 280 | 作業或任務內容（允許換行） |
| E | `note` | 純文字 | 160 | 備註（如：`需簽名`, `20min`） |
| F | `done` | 核取方塊 (`TRUE`/`FALSE`) | 65 | 完成狀態 |

#### 工作表 2：`Schedule`（固定週課表與攜帶物品）
| 欄 | 標題 | 資料型別 / 驗證 | 欄寬 (px) | 說明 |
| :--- | :--- | :--- | :--- | :--- |
| A | `weekday` | 整數 `1`～`5` | 80 | 1=週一, 2=週二, ..., 5=週五 |
| B | `periods` | 純文字 | 360 | 以 `/` 分隔各節次，例：`國語/數學/英語/自然/體育/社團/自習` |
| C | `items` | 純文字 | 240 | 該日必帶物品（以頓號或逗號分隔），例：`運動服、水壺、無人機電池` |

### 2.2 自動化格式與樣式腳本需求 (`gas/Setup.gs`)
實作一個可從 Google Sheets 自訂選單（`onOpen` 建立 `看板管理` 選單）一鍵執行的 `setupSheets()` 函式，執行以下設定：
1. **建立/重置結構**：若 `Tasks` 或 `Schedule` 不存在則自動建立，填入標題列並凍結第 1 列（`setFrozenRows(1)`）。
2. **視覺樣式**：
   - 標題列：深藍灰背景（`#2C3E50`）、白色粗體字（`#FFFFFF`, 11pt）、垂直與水平置中。
   - 資料列：啟用隔行變色（Banding，`LIGHT_GREY`）、字體設為 `Noto Sans TC` 或預設無襯線字體 10pt、`task` 與 `periods` 欄位啟用自動換行（`setWrap(true)`）。
   - `date` 欄強制設定數字格式為 `@`（純文字），防止手機輸入 `12/21` 被轉成語系日期物件。
3. **資料驗證 (Data Validation)**：
   - `Tasks!C2:C500`：下拉選單（`國語, 數學, 英語, 自然, 社會, 例行, 其他`）。
   - `Tasks!F2:F500`：插入核取方塊（`insertCheckboxes()`）。
4. **條件式格式 (Conditional Formatting)**：
   - 當 `=$F2=TRUE` 時，整列 `A2:F500` 套用**淺灰底色（`#EFEFEF`）＋灰色文字（`#888888`）＋刪除線**。
   - 當 `=$B2="DAILY"` 時，`B2:B500` 套用淺藍標記（`#E3F2FD`）方便區分例行項目。
5. **內建每日重置排程 (`installDailyTrigger()`)**：
   - 建立每天台灣時間 `00:05` 執行的 Time-driven Trigger，呼叫 `resetDailyTasks()`：
     - 將所有 `date == "DAILY"` 列位的 `done` 重設為 `FALSE`。
     - （選配）將超過 14 天前且已勾選 `done == TRUE` 的歷史任務自動封存或刪除，避免試算表無限膨脹。

---

## 3. 手機端管理介面規格 (`gas/Code.gs` & `gas/Index.html`)

為避免在手機上操作 Google Sheets App 儲存格過於繁瑣，透過同一份 GAS 專案發布為 **Web App**，提供專屬的行動端待辦管理網頁（可加入手機主畫面成為類 App 捷徑）。

### 3.1 部署與安全認證模型
- **部署設定**：`Execute as: Me`（以擁有者身分讀寫試算表），`Who has access: Anyone`（避開行動瀏覽器 Google 多帳號 Cookie 衝突導致的白屏問題）。
- **存取防護 (PIN Gate)**：
  - 於 GAS `PropertiesService.getScriptProperties()` 設定 `APP_PIN`（例如 4～6 位數密碼）。
  - 前端進入時若 `localStorage` 無有效 PIN，顯示簡潔輸入框；每次呼叫 `google.script.run` 後端函式時，第一參數皆須帶入 `pin`，由後端嚴格比對，驗證失敗直接拋出 `Unauthorized` 錯誤。
  - **注意**：`ScriptProperties` 同時可選配存放 `GH_TOKEN`、`GH_REPO`（`owner/repo`）與 `GH_WORKFLOW_ID`（`kindle-board.yml`），供「立即更新看板圖片」按鈕呼叫 GitHub API 觸發產圖。

### 3.2 後端 API 合約 (`gas/Code.gs`)
所有公開給前端的函式皆回傳標準 JSON 物件 `{ ok: boolean, data?: any, error?: string }`：
1. `verifyPin(pin)`: 驗證 PIN 是否正確。
2. `getBoardData(pin)`: 回傳今日日期（`Asia/Taipei`）、所有未過期或未完成的 `Tasks`（含 `DAILY`），以及 `Schedule` 全週課表。
3. `addTask(pin, payload)`: 新增一筆任務（`{ date, category, task, note }`），後端自動生成 `id` 並寫入 `done = FALSE`。
4. `toggleTask(pin, id, done)`: 依 `id` 切換該列 `done` 狀態。
5. `deleteTask(pin, id)`: 依 `id` 刪除該列。
6. `updateSchedule(pin, weekday, periods, items)`: 更新指定星期幾的課表或攜帶物品。
7. `triggerBoardRender(pin)`（選配）：若已設定 `GH_TOKEN`，發送 `POST https://api.github.com/repos/{owner}/{repo}/actions/workflows/{workflow_id}/dispatches` 立即觸發產圖。

### 3.3 前端介面規格 (`gas/Index.html`)
- **技術棧**：單一 HTML 檔，原生 Vanilla JS + 內嵌響應式 CSS（不依賴重型打包工具，確保 GAS 載入速度 $< 1$ 秒）。
- **核心畫面分頁（底部 Tab 切換）**：
  1. **今日作業（主畫面）**：
     - 頂部快速新增表單：日期預設帶入今日（提供 `[今天]`、`[明天]`、`[每日例行]` 三顆一鍵切換膠囊按鈕）、科目下拉、任務輸入框、備註輸入框、送出按鈕。
     - 任務清單：大尺寸觸控核取方塊（點擊即時呼叫 `toggleTask` 並使用 Optimistic UI 更新樣式）、右側刪除鈕（含確認提示）。
     - 底部狀態列：提供「立即同步至看板」按鈕（呼叫 `triggerBoardRender`，需防連點冷卻 30 秒）。
  2. **週課表編輯**：
     - 週一～週五折疊卡片，可直接在手機修改該日節次與必帶物品並儲存。

---

## 4. 雲端產圖引擎規格 (`renderer/render_board.py`)

### 4.1 環境變數與輸入
- `TASKS_CSV_URL`: Google Sheets `Tasks` 分頁發布的 CSV URL（必填）。
- `SCHEDULE_CSV_URL`: Google Sheets `Schedule` 分頁發布的 CSV URL（必填）。
- `OUTPUT_PATH`: 輸出 PNG 路徑，預設 `dist/board.png`。
- `FONT_BOLD_PATH` / `FONT_REGULAR_PATH`: 中文字型路徑（建議使用 `NotoSansTC-Bold.ttf` / `NotoSansTC-Regular.ttf`）。

### 4.2 商業邏輯與時區規則
1. **時區**：全程使用 `datetime.now(ZoneInfo("Asia/Taipei"))`。
2. **日期相容解析**：`date` 欄位支援 `YYYY-MM-DD`、`YYYY/MM/DD`、`YYYY/M/D` 與不分大小寫的 `DAILY`。
3. **任務過濾與排序**：
   - 納入條件：`date == "DAILY"`，或 `date == today`，或（`date < today` 且 `done == FALSE`，標記為 `[逾期]`）。
   - 排除條件：未來日期（`date > today`）不顯示；昨日以前已完成（`date < today` 且 `done == TRUE`）不顯示。
   - 排序權重：`done == FALSE` 優先於 `done == TRUE`；未完成項目內依「逾期 $\rightarrow$ 今日作業 $\rightarrow$ DAILY 例行」排序。
4. **課表自動切換規則**：
   - 若目前為週一～週五且時間 $< 16:00$：顯示**今日課表**（標題：`今日課表 (週X)`）。
   - 若目前為週一～週四且時間 $\ge 16:00$：顯示**明日課表**（標題：`明日課表 (週X)`）。
   - 若目前為週五 $\ge 16:00$、週六全日、週日全日：顯示**週一課表**（標題：`下週一課表`）。

### 4.3 影像規格與精確像素佈局
- **解析度**：嚴格固定 `758 x 1024` 像素（KPW1 原生解析度）。
- **色彩模式**：繪製完成後必須執行 `img = img.convert("L")` 轉為 **8-bit 灰階無 Alpha 透明層 PNG**（`optimize=True`），確保 `eips -g` 不會出現條紋或報錯。
- **字型與對比度**：E-Ink 212 PPI 不使用 $< 2\text{px}$ 細線與淺灰字體；主色調限定純黑（`0`）、深灰（`80`）、淺灰底（`230`）、純白（`255`）。

| 區塊 | Y 軸座標範圍 (px) | 內容與繪製規範 |
| :--- | :--- | :--- |
| **Header 狀態列** | `0` – `84` | 黑底白字或粗底線（`4px`）分隔。左側：`2026/12/21 (一)`（Bold 38px）；右側：`已完成 2 / 5`（Bold 26px）。**注意：不印出腳本執行時間，以確保無資料變更時 PNG 雜湊值完全一致。** |
| **Tasks 作業清單區** | `84` – `650` | 最多顯示 9～10 筆（若超出，底部顯示 `...尚有 N 項未顯示`）。每項左側繪製 `26x26` 核取方塊（未完成空心粗框 `3px`；已完成實心打勾）。文字為 `[科目] 任務內容`（Bold 28px，支援中文自動斷行最多 2 行），右側/次行顯示 `note`（Regular 20px，深灰 `80`）。已完成項目文字改深灰並加 `2px` 水平刪除線。 |
| **Schedule 課表區** | `650` – `976` | 上緣 `3px` 實線分隔。標題列顯示 `明日課表 (週二)`（Bold 28px）。中段以兩列網格或編號條列顯示第 1～7 節科目（26px）。下段（`y: 860–966`）為**攜帶物品高亮框**：若 `items` 非空，以純黑圓角/直角實心底框搭配白色粗體字（Bold 26px）顯示 `必帶：運動服、水壺...`；若為空則顯示淺灰框 `無特別攜帶物品`。 |
| **Footer 終端保留區** | `976` – `1024` | 保持純白留白（`255`），僅在 `y=976` 畫 `1px` 虛線或留空，專供 Kindle 端腳本於刷圖後疊印電池電量與最後同步時間。 |

---

## 5. CI/CD 自動化部署規格 (`.github/workflows/kindle-board.yml`)

### 5.1 觸發條件
- `schedule`:
  - `cron: '45 7-13 * * *'`（對應台灣時間 `15:45` 至 `21:45` 每小時執行一次）。
  - `cron: '0 22 * * *'`（對應台灣時間 `06:00` 執行一次，確保早晨出門前反映當日課表與重置後的 `DAILY` 任務）。
- `workflow_dispatch`: 支援手動與 GAS Web App 遠端觸發。

### 5.2 GitHub Secrets 設定
- `TASKS_CSV_URL`: `Tasks` 工作表發布的 CSV 連結。
- `SCHEDULE_CSV_URL`: `Schedule` 工作表發布的 CSV 連結。
- `BOARD_PATH_TOKEN`: 隨機 16 字元英數字串（用於組合隱藏路徑 `kindle/${{ secrets.BOARD_PATH_TOKEN }}/board.png`）。
- `DEPLOY_PAT`（若跨 Repo 推送至 `study.flymymind.com` 的 `gh-pages` 分支時使用；若同 Repo 則使用內建 `GITHUB_TOKEN`）。

### 5.3 防倉庫膨脹推送策略
1. 執行 `python renderer/render_board.py` 產生 `/tmp/board.png`。
2. 抓取線上現有圖檔（或淺層 clone `gh-pages` 分支中對應路徑的舊 `board.png`），計算兩者 `sha256sum`。
3. **若雜湊值相同**：直接結束 Workflow（`exit 0`），不產生任何 Commit。
4. **若雜湊值不同**：僅覆寫 `gh-pages` 分支下的 `kindle/<BOARD_PATH_TOKEN>/board.png`，並以 `git commit --amend`（選配，或一般 commit 搭配每季 squash）與 `git push` 更新，**不觸發 Docusaurus 整站重建**，全程控制在 20 秒內完成。

---

## 6. Kindle Paperwhite 1 終端腳本規格 (`kindle/update.sh`)

### 6.1 前置環境假設
- 已越獄、安裝 KUAL 與 MRPI。
- 已透過 `~ds` 或腳本內 `lipc-set-prop` 停用螢幕保護程式。
- 已置入適用於 ARMv7 (`armel`) 且支援 TLS 1.2+ 的靜態編譯 `curl` 於 `/mnt/us/bin/curl`。

### 6.2 執行流程與容錯設計
腳本以無窮迴圈運作，單次週期執行步驟如下：
1. **變數定義**：
   - `BOARD_URL="https://study.flymymind.com/kindle/<RANDOM_TOKEN>/board.png"`
   - `CURL_BIN="/mnt/us/bin/curl"`
   - `IMG_TMP="/tmp/board_new.png"`
   - `IMG_CUR="/mnt/us/dashboard/board_cur.png"`
   - `HEADER_TMP="/tmp/board_headers.txt"`
2. **啟用 Wi-Fi 並等待連線（防死等）**：
   - `lipc-set-prop com.lab126.cmd wirelessEnable 1`
   - 輪詢檢查 `ifconfig wlan0 | grep "inet addr"`，每 2 秒檢查一次，最多等待 `30` 秒。逾時則記錄 log 並直接跳至步驟 6（保留現有畫面並休眠）。
3. **下載圖檔與校準系統時鐘**：
   - 執行 `$CURL_BIN -sSL --max-time 20 -D "$HEADER_TMP" -o "$IMG_TMP" "$BOARD_URL"`。
   - **時間校準**：從 `$HEADER_TMP` 解析 `Date:` 標頭（UTC 時間），若解析成功可呼叫 `date -u -s ...` 校正 KPW1 長期休眠造成的 RTC 漂移。
4. **檔案完整性驗證與畫面刷新**：
   - 檢查 `$IMG_TMP` 存在、檔案大小 $> 5000$ bytes，且前 8 bytes 為標準 PNG 檔頭（`\x89PNG`）。
   - 比對 `$IMG_TMP` 與 `$IMG_CUR` 的 `md5sum`（若有變動才執行全刷新，避免無謂閃屏與耗電；或每 4 次強制全刷一次除殘影）。
   - 刷圖指令：
     ```sh
     eips -c
     sleep 1
     eips -g "$IMG_TMP"
     mv "$IMG_TMP" "$IMG_CUR"
     ```
5. **疊印終端狀態（電池電量與同步時間）**：
   - 讀取電量：`BAT=$(gasgauge-info -s \vert{} tr -d '\% ')` - 讀取同步時間：`SYNC_TIME=$(TZ='CST-8' date '+%m/%d %H:%M')`
   - 透過 `eips` 寫入底部保留區（`y` 座標對應第 38～39 行）：
     - 一般狀態：`eips 2 38 "Sync: $SYNC_TIME"` 與 `eips 36 38 "Bat: ${BAT}%"`
     - 低電量警告（`BAT -le 15`）：`eips 16 38 "!! LOW BATTERY (${BAT}%) !!"`
6. **關閉 Wi-Fi 與智慧計算休眠秒數**：
   - `lipc-set-prop com.lab126.cmd wirelessEnable 0`
   - 取得目前台灣時間小時與分鐘（`TZ='CST-8'`）：
     - **活躍時段（`15:00` ～ `21:59`）**：設定 `SLEEP_SEC=3600`（休眠 1 小時）。
     - **早晨時段（`06:00` ～ `07:59`）**：計算距離今日 `15:55` 的秒數。
     - **夜間非活躍時段（`22:00` ～ 隔日 `05:59`）**：計算距離下一個 `06:15` 的秒數（確保早晨出門前會更新一次今日課表）。
   - 執行硬體休眠：`rtcwake -d /dev/rtc1 -m mem -s "$SLEEP_SEC"`（喚醒後等待 3 秒進入下一輪迴圈）。

### 6.3 KUAL 選單設定 (`kindle/kual_extension/`)
提供兩個操作項目：
- `Start Homework Board`: 背景啟動 `/mnt/us/dashboard/update.sh` 並記錄 PID 至 `/tmp/board.pid`。
- `Stop Homework Board`: 依 PID 終止腳本並恢復系統正常操作（供充電、除錯或退出看板模式使用）。

---

## 7. 驗收標準與測試清單 (Acceptance Criteria)

實作完成後，需通過以下驗證項目：

1. **GAS 初始化與 Web UI 測試**
   - [ ] 執行 `setupSheets()` 後，自動產生格式完整、含核取方塊與條件刪除線的 `Tasks` 與 `Schedule` 工作表。
   - [ ] 手機瀏覽器開啟 GAS Web App，錯誤 PIN 被拒絕；正確 PIN 可新增今日作業、切換完成狀態並即時反映於 Google Sheets。
   - [ ] 手動執行 `resetDailyTasks()`，確認僅 `DAILY` 列位的 `done` 被重設為 `FALSE`，其餘日期任務不受影響。
2. **Python 產圖引擎單元測試**
   - [ ] 使用模擬 CSV（含中文長字串、換行、半形逗號、逾期未完成、已完成、`DAILY`）執行 `render_board.py`。
   - [ ] 驗證輸出圖檔尺寸嚴格為 `(758, 1024)`、Pillow `img.mode == "L"`、無文字溢出或重疊。
   - [ ] 模擬台灣時間 `15:59`、`16:01` 與 `週五 16:05`，確認課表標題與內容正確切換。
3. **CI/CD 驗證**
   - [ ] 連續兩次觸發 GitHub Actions（不改 Sheets 內容），第二次確認因 SHA-256 相同而跳過 Commit。
   - [ ] 透過 `curl -I https://study.flymymind.com/kindle/<TOKEN>/board.png` 確認回傳 `HTTP 200` 與 `image/png`。
4. **Kindle 端整合驗證**
   - [ ] KPW1 透過新版 `curl` 成功下載 HTTPS 圖檔並以 `eips -g` 清晰顯示（無反相、無條紋）。
   - [ ] 底部保留區正確疊印 `Sync` 時間與 `Bat: XX%`，未遮擋課表與攜帶物品框。
   - [ ] 斷開 Wi-Fi 測試：30 秒逾時後保留原畫面並正常進入 `rtcwake` 休眠，無死迴圈或異常耗電。