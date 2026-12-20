# Kindle Paperwhite 1 每日作業與課表電子紙看板

把閒置的 **Kindle Paperwhite 1 (EY21, 韌體 5.6.1.1)** 改造成低功耗的作業與課表看板。
**所有原始資料只存在 Google Sheets**：手機用 GAS Web App 網頁維護；GitHub Actions 透過 GAS 的
CSV 端點讀取 Sheets，渲染成 758×1024 的 8-bit 灰階 PNG，僅在內容有變時推送到**看板專案自己的
`board-assets` 分支**；Kindle 直接向 `raw.githubusercontent.com` 抓圖。
**不需要另外建任何網站**（不使用 flymymind.com、也不需要 GitHub Pages / Docusaurus）。

完整規格演進見 [SPEC.md](SPEC.md)；本次實作的完整紀錄、遇到的問題與解法、部署現況見 [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md)。

```text
手機瀏覽器 ──PIN──▶ Google Apps Script Web App（管理介面 + CSV 端點）
                              │
                              ▼
                     Google Sheets (Tasks / Schedule)   ← 唯一資料來源
                              │ ?action=csv&sheet=...&key=<CSV_TOKEN>
                              ▼
        GitHub Actions（Python + Pillow, cron + 手動按鈕 dispatch）
                              │ 僅 SHA-256 變更時 commit
                              ▼
        看板儲存庫 board-assets 分支：kindle/<TOKEN>/board.png
                              │ HTTPS（raw.githubusercontent.com）
                              ▼
                     Kindle Paperwhite 1（每小時喚醒抓圖）
```

## 目錄結構

```text
├── gas/
│   ├── Setup.gs              # 一鍵建立工作表、樣式、驗證、條件格式、每日重置觸發器
│   ├── Code.gs               # Web App 後端：PIN 驗證、CRUD API、CSV 端點、GitHub Dispatch
│   ├── Index.html            # 手機優先單頁管理介面（含「立即更新看板」按鈕）
│   ├── appsscript.json       # GAS 資訊清單（V8、台北時區、Web App 執行身分與存取權）
│   └── .clasp.json           # clasp 專案綁定（scriptId）
├── renderer/
│   ├── render_board.py       # CSV → 758×1024 灰階 PNG
│   ├── requirements.txt      # Pillow>=10.0.0（Windows 另需 tzdata）
│   ├── fonts/                # NotoSansTC-Regular.otf / NotoSansTC-Bold.otf
│   └── tests/                # unittest 單元測試 + mock CSV fixtures
├── .github/workflows/
│   └── kindle-board.yml      # 定時產圖、SHA-256 比對、推送 board-assets 分支
└── kindle/
    ├── update.sh             # Kindle 端喚醒／下載／刷新／疊印／休眠腳本
    └── kual_extension/       # KUAL 啟動選單（config.xml、menu.json、start.sh、stop.sh）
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

> 也可以用 clasp 一鍵完成第 1 步：在 `gas/` 目錄執行
> `clasp create --type sheets --title "Kindle 作業看板" --rootDir .`，再 `clasp push`。

### 2. 設定指令碼屬性

**專案設定 → 指令碼屬性 → 新增指令碼屬性**：

| 屬性 | 必填 | 說明 |
| :--- | :---: | :--- |
| `APP_PIN` | ✅ | 4～6 位數登入 PIN（例如 `2580`） |
| `CSV_TOKEN` | ✅ | 隨機英數字字串（建議 16 字元以上）。GitHub Actions 透過 Web App 的 CSV 端點讀取資料時驗證用；與 `BOARD_PATH_TOKEN` 分開產生 |
| `GH_TOKEN` | 推薦 | GitHub PAT，供網頁「立即更新看板」按鈕呼叫 workflow_dispatch。Fine-grained token 需給看板儲存庫 **Actions: Read and write**；classic token 需 `repo`（私人儲存庫再加 `workflow`） |
| `GH_REPO` | 推薦 | 看板專案所在的 GitHub 儲存庫，格式 `owner/repo` |
| `GH_WORKFLOW_ID` | 選配 | workflow 檔名或 ID，預設 `kindle-board.yml` |
| `GH_REF` | 選配 | dispatch 要執行的分支，預設 `main`（需與實際預設分支一致） |
| `ARCHIVE_AFTER_DAYS` | 選配 | 已完成任務超過幾天自動刪除，預設 `14`；設 `0` 或 `off` 停用自動封存 |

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
   - 用 clasp：`clasp deploy --description "v1"`，再以 `clasp list-deployments` 找到 deploymentId，
     URL 為 `https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec`。
4. 手機開啟該 URL → 輸入 `APP_PIN` → 可「加到主畫面」當作 App 捷徑。
   - 首次開啟會要求 PIN，通過後儲存在 `localStorage`，之後自動登入；按右上「登出」可清除。
   - 網頁上的 **⟳ 立即更新看板** 按鈕（固定在底部）會呼叫 `triggerBoardRender`，
     透過 GitHub API 立刻觸發產圖；30 秒冷卻防連點。需要先設定 `GH_TOKEN`／`GH_REPO`。
   - 之後若修改程式碼：**部署 → 管理部署作業 → 編輯（鉛筆）→ 版本選「新版本」→ 部署**，URL 不變。

### 5. CSV 端點（取代「發布到網路」）

GitHub Actions 產圖時直接向 Web App 要 CSV，資料仍即時來自 Google Sheets，**不需要**手動
「檔案 → 共用 → 發布到網路」：

```text
Tasks CSV：    https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=csv&sheet=tasks&key=<CSV_TOKEN>
Schedule CSV： https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=csv&sheet=schedule&key=<CSV_TOKEN>
```

- `key` 與指令碼屬性 `CSV_TOKEN` 不符時回傳 `Unauthorized`。
- Tasks 端點會自動略過核取方塊預設的空白列；Schedule 只輸出 weekday 1～5。
- 日期以 `YYYY-MM-DD` 輸出、布林以 `TRUE`/`FALSE` 輸出，與 `renderer` 的解析規則一致。
- 這兩個網址（含 `key`）要視為秘密，只放在 GitHub Secrets。

---

## 二、GitHub 設定

看板儲存庫建議為 **Public**，Kindle 才能免驗證向 `raw.githubusercontent.com` 下載圖片。
儲存庫內只有程式碼與渲染後的 PNG，資料本身留在 Google Sheets（需 `key` 才能讀取 CSV）。

### 1. Secrets（Settings → Secrets and variables → Actions → Secrets）

| Secret | 說明 |
| :--- | :--- |
| `TASKS_CSV_URL` | 上一步的 Tasks CSV 端點網址（含 `key=<CSV_TOKEN>`） |
| `SCHEDULE_CSV_URL` | 上一步的 Schedule CSV 端點網址（含 `key=<CSV_TOKEN>`） |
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

- **預設（同儲存庫）**：不需要任何 Variable，使用內建 `GITHUB_TOKEN`（workflow 已宣告 `permissions: contents: write`；若無法 push，請到 **Settings → Actions → General → Workflow permissions** 開啟讀寫權限）。
- 圖檔只會放在 `board-assets` 分支，不會動到 `main`，也不會觸發任何網站重建。

### 3. 工作流程行為

`.github/workflows/kindle-board.yml`：

1. 觸發時間（UTC cron）：
   - `45 7-13 * * *` → 台灣時間 15:45、16:45、…、21:45
   - `0 22 * * *` → 台灣時間 06:00
   - 也支援 `workflow_dispatch`（GitHub 手動 Run workflow，或 GAS 網頁「立即更新看板」按鈕觸發）
2. 安裝 Pillow、確認字型（`renderer/fonts/` 已內含 NotoSansTC OTF；缺少時自動下載）、執行單元測試。
3. 執行 `python renderer/render_board.py` 產生 `/tmp/board.png`。
4. 取得 `board-assets` 分支（不存在則建立），比對 `kindle/<TOKEN>/board.png` 的 SHA-256：
   - **相同** → 直接結束，不產生任何 commit。
   - **不同** → 只覆寫該檔並 commit / push（commit 訊息含 `[skip ci]`）。
5. 驗證：

```bash
curl -I "https://raw.githubusercontent.com/<owner>/<repo>/board-assets/kindle/<BOARD_PATH_TOKEN>/board.png"
# 期待 HTTP 200 與 content-type: image/png
```

> `raw.githubusercontent.com` 的快取時間約 5 分鐘；Kindle 為定時喚醒抓圖，會自然拿到最新版本。
> 也可以在 GitHub **Actions → Kindle Board Render → Run workflow** 手動測試；
> 連續執行兩次、資料未變時，第二次 log 會顯示「SHA-256 相同…跳過 commit 與 push」。

---

## 三、本機渲染與單元測試

```bash
pip install -r renderer/requirements.txt

# 單元測試（標準庫 unittest，共 33 項）
python -m unittest discover -s renderer/tests -p "test_*.py" -v

# 用 mock CSV 產生範例 PNG（--now 僅供預覽，正式執行使用當下台北時間）
python renderer/render_board.py \
  --tasks-file renderer/tests/fixtures/tasks_sample.csv \
  --schedule-file renderer/tests/fixtures/schedule_sample.csv \
  --output dist/sample_board.png \
  --now 2026-12-21T15:59
```

正式執行（等同 CI 使用方式）：

```bash
export TASKS_CSV_URL="https://script.google.com/macros/s/.../exec?action=csv&sheet=tasks&key=..."
export SCHEDULE_CSV_URL="https://script.google.com/macros/s/.../exec?action=csv&sheet=schedule&key=..."
export OUTPUT_PATH="dist/board.png"
# 可選：FONT_BOLD_PATH、FONT_REGULAR_PATH；未設定時自動找 renderer/fonts 或系統字型
python renderer/render_board.py
```

`renderer/fonts/` 已放置 `NotoSansTC-Regular.otf` 與 `NotoSansTC-Bold.otf`
（來源：<https://github.com/notofonts/noto-cjk>，SIL Open Font License 1.1）。

版面規則摘要：

- 頂部狀態列保留區（y 0–20）：Kindle 原生狀態列（時鐘／電量／Wi-Fi）會被 framework 重繪在畫面最上方；
  頂部 20px 為黑底（與 Header 連成一條），日期／已完成文字從 y=20 以下開始排版避免被覆蓋（`TOP_MARGIN` 可調）。
- Header（y 0–104）：黑底白字，左側 `YYYY/MM/DD (週X)`、右側 `已完成 X / Y`（不印執行時間，確保雜湊穩定）。
- 任務（y 104–650）：字型 Bold 34px、備註 Regular 24px、行高 46px、項目間距 12px、核取方塊 32px；
  最多 10 筆，超過或高度不足時底部顯示 `...尚有 N 項未顯示`；
  單行任務的短備註放右側，長備註或兩行任務的備註放次行；已完成的核取方塊實心打勾、文字深灰加刪除線。
- 課表（y 650–976）：16:00 前顯示今日課表、週一～週四 16:00 後顯示明日課表、
  週五 16:00 後與週末顯示下週一課表；7 節科目為 4+3 兩列網格；y 860–966 為必帶物品黑底白字框。
- Footer（y 976–1024）：保持純白，留給 Kindle 以 `eips` 疊印 `Sync` 與 `Bat`。

---

## 四、Kindle 端安裝

### 前置

- Kindle Paperwhite 1 已越獄，並安裝 KUAL 與 MRPI。
- 已把適用 ARMv7 (`armel`)、靜態編譯且支援 TLS 1.2+ 的 `curl` 放到 `/mnt/us/bin/curl`
  （可用 `/mnt/us/bin/curl -V` 與 `-I https://raw.githubusercontent.com/.../board.png` 確認）。
- 螢幕保護程式：`update.sh` 啟動時會執行
  `lipc-set-prop com.lab126.powerd preventScreenSaver 1`，`stop.sh` 會還原為 0（也可先以 `~ds` 停用）。

### 複製檔案

```sh
mkdir -p /mnt/us/dashboard /mnt/us/extensions/homework-board

# 1) 更新腳本（先編輯 BOARD_URL，換掉 REPLACE_GITHUB_OWNER、REPLACE_GITHUB_REPO、
#    REPLACE_WITH_16_CHAR_TOKEN，或直接使用部署時已填好的版本）
cp update.sh /mnt/us/dashboard/update.sh

# 2) KUAL 擴充選單
cp kual_extension/config.xml kual_extension/menu.json \
   kual_extension/start.sh  kual_extension/stop.sh \
   /mnt/us/extensions/homework-board/

chmod +x /mnt/us/dashboard/update.sh /mnt/us/extensions/homework-board/*.sh
```

> 檔案必須是 Unix LF 換行；若在 Windows 編輯過，請先轉成 LF 再複製到 Kindle。

`BOARD_URL` 範例：

```sh
BOARD_URL="https://raw.githubusercontent.com/<owner>/<repo>/board-assets/kindle/<BOARD_PATH_TOKEN>/board.png"
```

### 使用

1. 開啟 KUAL → **Homework Board**：
   - **Start Homework Board**：背景啟動 `/mnt/us/dashboard/update.sh`，PID 寫入 `/tmp/board.pid`。
   - **Stop Homework Board**：依 PID 終止腳本、清除喚醒鬧鐘並恢復螢幕保護程式。
2. 除錯：`tail -f /mnt/us/dashboard/update.log`；目前畫面圖檔快取在 `/mnt/us/dashboard/board_cur.png`。
3. 每次週期流程：
   - 開 Wi-Fi → 最多等 30 秒取得 IP（逾時保留目前畫面）。
   - `curl -sSL --max-time 20 -D headers -o /tmp/board_new.png "$BOARD_URL"`，以回應的 `Date:` 標頭校準時鐘。
   - 驗證檔案 > 5000 bytes 且前 8 bytes 為 PNG 檔頭 → 比對 md5；有變更或每 4 次成功連線才 `eips -c` + `eips -g` 全刷。
   - 以 `eips` 在第 38 列疊印 `Sync: MM/DD HH:MM`（col 2）、`Bat: XX%`（col 36），電量 ≤ 15% 改印置中警告。
   - 關閉 Wi-Fi，依台灣時間休眠：
     | 時段 | 睡眠方式 |
     | :--- | :--- |
     | 15:00–21:59 | 每次喚醒後 `SLEEP_SEC=3600` |
     | 06:00–07:59 | 睡到當日 15:55 |
     | 22:00–05:59 | 睡到下一個 06:15 |
     | 08:00–14:59 | 規格外緩衝：睡到當日 15:55 |
   - 執行 `rtcwake -d /dev/rtc1 -m mem -s "$SLEEP_SEC"`，醒來後等 3 秒進入下一輪。
4. 斷網測試：關閉 Wi-Fi 或填錯 URL 時，log 會記錄逾時／錯誤，畫面維持不變並照常 `rtcwake` 休眠，不會卡死。
