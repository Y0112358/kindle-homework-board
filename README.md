# Kindle Paperwhite 1 每日作業與課表電子紙看板

把閒置的 **Kindle Paperwhite 1 (EY21, 韌體 5.6.1.1)** 改造成低功耗的作業與課表看板。
**所有原始資料只存在 Google Sheets**：手機用 GAS Web App 網頁維護；GitHub Actions 透過 GAS 的
CSV 端點讀取 Sheets，以 **SVG（Jinja2 → resvg-py → Pillow）** 渲染成 **1024×758 橫式黃金比例**看板，
轉成 8-bit 灰階並旋轉為 758×1024 供 Kindle `eips -g` 顯示；天氣取自 **Open-Meteo（免金鑰）**；
底部狀態列的 **Sync 時間與電量** 由雲端直接渲染（Kindle 每次更新時回報當時電量給 GAS）。
**不需要另外建任何網站**（不使用 flymymind.com、也不需要 GitHub Pages / Docusaurus）。

規格書：[SPEC.md](SPEC.md)（初版直式）、[SPEC_Layout_kindle.md](SPEC_Layout_kindle.md)（橫式版面 v2，含 `board_template.svg`）。
完整實作紀錄、遇到的問題與解法、部署現況見 [PROJECT_SUMMARY.md](PROJECT_SUMMARY.md)。

```text
手機瀏覽器 ──PIN──▶ Google Apps Script Web App（管理介面 + CSV / report / status 端點）
                              │
                              ▼
                     Google Sheets (Tasks / Schedule)   ← 唯一資料來源
                              │ ?action=csv&sheet=...&key=<CSV_TOKEN>
                              ▼
        GitHub Actions（Python: Jinja2 + resvg-py + Pillow, cron + 手動按鈕 dispatch）
          ├─ Open-Meteo 天氣 → weather.json
          ├─ GAS ?action=status → 上次回報的電量／同步時間
          └─ 內容有變才 amend 單一 commit 並 force-push
                              │
                              ▼
        看板儲存庫 board-assets 分支：kindle/<TOKEN>/board.png（固定 1 個 commit）
                              │ HTTPS（raw.githubusercontent.com）
                              ▼
                     Kindle Paperwhite 1（每小時喚醒抓圖 → 回報電量 ?action=report）
```

## 目錄結構

```text
├── gas/
│   ├── Setup.gs              # 一鍵建立工作表、樣式、驗證、條件格式、每日重置觸發器
│   ├── Code.gs               # Web App 後端：PIN 驗證、CRUD API、CSV / report / status 端點、GitHub Dispatch
│   ├── Index.html            # 手機優先單頁管理介面（含「立即更新看板」按鈕）
│   ├── appsscript.json       # GAS 資訊清單（V8、台北時區、Web App 執行身分與存取權）
│   └── .clasp.json           # clasp 專案綁定（scriptId）
├── renderer/
│   ├── render_board.py       # CSV + 天氣/Kindle 狀態 JSON → 1024×758 橫式 SVG → 758×1024 灰階 PNG
│   ├── weather.py            # Open-Meteo 抓取與正規化（WMO 代碼 → 圖示類別／中文描述）
│   ├── templates/board.svg.j2  # 橫式黃金比例 SVG 模板（5 種向量天氣圖示、課表、待辦、狀態列）
│   ├── requirements.txt      # Pillow、Jinja2、resvg-py（Windows 另需 tzdata）
│   ├── fonts/                # NotoSansTC-Regular / Medium / Bold OTF
│   └── tests/                # unittest 單元測試（test_render_board.py、test_weather.py）
├── .github/workflows/
│   └── kindle-board.yml      # 定時產圖、天氣/狀態抓取、amend + force-push board-assets 分支
├── kindle/
│   ├── update.sh             # Kindle 端喚醒／下載／刷新／回報電量／休眠腳本
│   └── kual_extension/       # KUAL 啟動選單（config.xml、menu.json、start.sh、stop.sh）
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
| `GH_TOKEN` | 推薦 | GitHub PAT，供網頁「立即更新看板」按鈕呼叫 workflow_dispatch。Fine-grained token 需給看板儲存庫 **Actions: Read and write**；classic token 需 `repo`（私人儲存庫再加 `workflow`） |
| `GH_REPO` | 推薦 | 看板專案所在的 GitHub 儲存庫，格式 `owner/repo` |
| `GH_WORKFLOW_ID` | 選配 | workflow 檔名或 ID，預設 `kindle-board.yml` |
| `GH_REF` | 選配 | dispatch 要執行的分支，預設 `main`（需與實際預設分支一致） |
| `ARCHIVE_AFTER_DAYS` | 選配 | 已完成任務超過幾天自動刪除，預設 `14`；設 `0` 或 `off` 停用自動封存 |

> `KINDLE_BATTERY`、`KINDLE_SYNCED_AT_MS` 由 Kindle 回報端點自動寫入，不需手動設定。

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
   - 網頁上的 **⟳ 立即更新看板** 按鈕（位於底部「待辦事項／每週行程」分頁列最右側）會呼叫 `triggerBoardRender`，
     透過 GitHub API 立刻觸發產圖；30 秒冷卻防連點（按鈕文字顯示冷卻秒數）。需要先設定 `GH_TOKEN`／`GH_REPO`。

### 5. Web App 端點（`doGet`）

所有端點都免另外「發布到網路」，資料即時來自 Google Sheets；`key` 與指令碼屬性 `CSV_TOKEN` 不符時拒絕：

```text
Tasks CSV：    https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=csv&sheet=tasks&key=<CSV_TOKEN>
Schedule CSV： https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=csv&sheet=schedule&key=<CSV_TOKEN>
回報電量：     https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=report&key=<CSV_TOKEN>&bat=<0-100>
讀取狀態：     https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec?action=status&key=<CSV_TOKEN>
```

- `action=csv`：Tasks 端點會自動略過核取方塊預設的空白列；Schedule 只輸出 weekday 1～7（週一～週日），`periods` 欄為當日行程文字（每行一項）；日期 `YYYY-MM-DD`、布林 `TRUE/FALSE`。
- `action=report`：Kindle 更新腳本每次連網時呼叫（`bat` 為 0～100 整數），GAS 寫入
  `KINDLE_BATTERY` 與 `KINDLE_SYNCED_AT_MS`（伺服器時間），成功回傳純文字 `OK`。
- `action=status`：回傳 JSON `{"ok":true,"battery":88,"syncedAtMs":1798...}`；尚未回報時兩者為 `null`。
- 這四個網址（含 `key`）要視為秘密，只放在 GitHub Secrets 與 Kindle 的 `update.sh`。

### 6. 網頁管理介面（v2.2）

Web App 首頁（輸入 PIN 後）有兩個獨立分頁，底部列最右側是深色的 **⟳ 立即更新看板** 按鈕：

- **待辦事項**：
  - 上方固定顯示所選日期（今天／明天／自訂日期，或「每日例行」時帶入今天）的 **當日行程卡片**：
    標題如「今日行程（週五）」＋該日期的每週行程項目（例：吉他課、數學家教）與必帶物品（唯讀提醒）。
    切換日期膠囊或日期欄位時卡片會同步更新。
  - 快速新增：今天／明天／每日例行日期膠囊、科目下拉、備註、任務內容。
  - 每筆任務右側有 **✎ 編輯**（可修改日期／科目／任務內容／備註，呼叫 `updateTask`）與 **✕ 刪除**；
    勾選左側方框可快速切換完成狀態。
  - **☑ 批次選取**：進入選取模式後點選多筆任務，底部出現「完成／取消完成／刪除／結束」批次操作列（呼叫 `toggleTask` / `deleteTask`）。
- **每週行程**（週一～週日、無節次）：七天各一格多行文字，**每行一項**當日行程（例如「鋼琴課」「晚上英文課」），
  另有每天的「必帶物品」欄位；今天那列會標示「今天」。按 **儲存整週行程** 一次送出七天資料
  （呼叫 `updateScheduleWeek`，weekday 1～7；仍寫入既有的 `Schedule` 分頁 `periods` 欄，每行一項以換行分隔）。
  每週重複套用同一份；空白表示當天沒有行程。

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

1. 觸發時間（UTC cron）：
   - `45 7-13 * * *` → 台灣時間 15:45、16:45、…、21:45
   - `0 22 * * *` → 台灣時間 06:00
   - 也支援 `workflow_dispatch`（GitHub 手動 Run workflow，或 GAS 網頁「立即更新看板」按鈕觸發）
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

# 單元測試（標準庫 unittest，共 96 項）
python -m unittest discover -s renderer/tests -p "test_*.py" -v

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

版面規則摘要（橫式 1024×758，依 `LEFT_MARGIN` 參數化；下列座標為 `LEFT_MARGIN=20` 的 SPEC 範本值）：

- **黃金比例分割**：左欄 x 20–404（氣象 y 0–272、課表 y 272–712）、右欄 x 404–1024（待辦 y 0–712）、
  底部狀態列 y 712–758；主分隔虛線 x=404（y 20–712，2px、8 6）、左欄水平虛線 y=272（1.5px、5 5）。
  `LEFT_MARGIN=40` 時左欄相應內縮（split x=416、左欄內容 x 64–392）。
- **氣象區**（字型放大一級）：地區 18 Bold＋`[今日]`（白底黑框，<21:00）／`[明日]`（黑底白字，≥21:00）；
  5 種向量圖示（晴／多雲／陰／雨／雷雨 96×85）；描述 24 Bold、高低溫 48 Bold（如 `16°–25°C`，過寬自動縮字）、
  體感 18 Medium；最高降雨機率（水滴＋15 Medium 標籤＋28 Bold %）；204×40 膠囊（文字 20 Bold）：
  降雨機率 ≥40% 黑底「建議攜帶雨具」，否則白底黑框「注意保暖外套」（最低溫 <16°C）或「降雨機率低」。
- **行程區**（每週行程，週一～週日、無節次）：標題 30 Bold（今日行程／明日行程／下週一行程）＋星期徽章 56×28
  （文字 18 Bold，支援週一～週日，依標題實際寬度動態定位）；行程每行一項以圓點項目符號顯示（28 Medium），
  依項數自動調整字型與列高（1–4 項 28px/46、5 項 26px/42、6 項 24px/38、7 項 22px/34，超過 7 項顯示前 6 項＋`...尚有 N 項`）；
  21:00 前顯示今日、21:00 起顯示明日（週日 21:00 後顯示「下週一行程」；週五／週六晚上分別顯示週六／週日行程）；
  必帶物品框 336×96：非空為 `#1A1A1A` 底＋「必帶物品提醒」18 `#CCC`＋白 26 Bold 最多 2 行；空為虛線框「無特別攜帶物品」24 Medium。
- **待辦區**：日期 44 Bold＋`(五)` 30 Bold；右側 `已完成 X / Y` 18 Bold＋進度條 160×12；分隔線 3px y=104；
  「待辦事項」24 Bold＋「尚有 N 項未完成」16 Medium；列高固定（1–7 筆 76px、8 筆 66px、9 筆 59px，
  >9 筆縮為 57px 顯示前 8 筆＋`...尚有 N 項未顯示`），字型與元件隨列高等比例縮小；
  列首符號：空心方框＝待辦（今日未完成）、實心黑方框＝逾期、空心愛心＝例行（DAILY）、灰底白勾方框＝已完成；
  所有未完成列都顯示科目膠囊（逾期不再有「逾期」膠囊與 `[科目]` 前綴，只靠實心方框辨識）、任務 26 Bold、右對齊備註 18 Medium；
  已完成列為灰字＋刪除線＋淡灰膠囊；長標題與備註以「…」截斷。
- **底部狀態列**：左側 `Open-Meteo · Google Sheets` 15 Regular `#666`；右側依序為
  **圖例**「□待辦 ■逾期 ♡例行 ☑完成」（向量符號＋15 Medium，置於 Sync 前方）、`Sync: MM/DD HH:MM` 18 Medium、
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

### 複製檔案

```sh
mkdir -p /mnt/us/dashboard /mnt/us/extensions/homework-board

# 1) 更新腳本：先編輯 BOARD_URL 與 REPORT_URL（換掉 REPLACE_* 預留值），
#    或直接使用部署時已填好的版本（kindle_jailbreak_work/kindle_deploy/update.sh）
cp update.sh /mnt/us/dashboard/update.sh

# 2) KUAL 擴充選單
cp kual_extension/config.xml kual_extension/menu.json \
   kual_extension/start.sh  kual_extension/stop.sh \
   /mnt/us/extensions/homework-board/

chmod +x /mnt/us/dashboard/update.sh /mnt/us/extensions/homework-board/*.sh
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
     腳本啟動後會先等 4 秒（讓 KUAL 關閉並重繪完書庫），再用 `eips` 顯示快取的
     `/mnt/us/dashboard/board_cur.png`，因此不必等 Wi-Fi 就有畫面；之後 Wi-Fi 連線下載到相同圖片時
     不會重複全刷，內容有變才重繪。
   - **Stop Homework Board**：依 PID 終止腳本、清除喚醒鬧鐘並恢復螢幕保護程式。
2. 除錯：`tail -f /mnt/us/dashboard/update.log`；目前畫面圖檔快取在 `/mnt/us/dashboard/board_cur.png`；
   每次下載原始檔保留在 `/mnt/us/dashboard/last_download.bin`。
3. 每次週期流程：
   - 開 Wi-Fi → 最多等 60 秒取得 IP（期間每 10 秒重送 `wirelessEnable 1`；逾時保留目前畫面）。
   - `curl -sSL --max-time 20 --cacert ... -D headers -o /tmp/board_new.png "$BOARD_URL"`，以回應的 `Date:` 標頭校準時鐘。
   - 驗證檔案 > 5000 bytes 且前 8 bytes 為 PNG 檔頭 → 比對 md5；有變更或每 4 次成功連線才 `eips -c` + `eips -g` 全刷。
   - 以 `gasgauge-info -s` 讀取目前電量，呼叫 `REPORT_URL&bat=XX` 回報 GAS（伺服器時間即看板顯示的 Sync 時間）。
   - 關閉 Wi-Fi，依台灣時間休眠：
     | 時段 | 睡眠方式 |
     | :--- | :--- |
     | 15:00–21:59 | 每次喚醒後 `SLEEP_SEC=3600` |
     | 06:00–07:59 | 睡到當日 15:55 |
     | 22:00–05:59 | 睡到下一個 06:15 |
     | 08:00–14:59 | 規格外緩衝：睡到當日 15:55 |
   - 執行 `rtcwake -d /dev/rtc1 -m mem -s "$SLEEP_SEC"`，醒來後等 3 秒進入下一輪。
   - USB 接電腦或接充電器（`isCharging=1`）時不連網、不休眠，每 20 秒待命；拔線後恢復。
4. 斷網測試：關閉 Wi-Fi 或填錯 URL 時，log 會記錄逾時／錯誤，畫面維持不變並照常 `rtcwake` 休眠，不會卡死。
   電量回報失敗只寫 log，不影響刷圖與休眠。
