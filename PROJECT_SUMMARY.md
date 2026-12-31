# Kindle Paperwhite 1 作業與課表看板 — 專案總結（實作紀錄與踩雷筆記）

> 目的：記錄這個專案實際做了什麼、遇到哪些問題、如何解決，作為下次做類似專案（舊裝置改造、GAS + GitHub Actions + 電子紙終端）的參考。
> 最後更新：2026-12-25（新增 §8 橫式黃金比例版面 v2）。**本文件不含任何 PIN／token／金鑰**；秘密都放在 GAS 指令碼屬性與本機 `kindle_jailbreak_work/deploy.env`。

---

## 1. 最終架構（與原始 SPEC 的差異）

```text
手機瀏覽器 ──PIN──▶ Google Apps Script Web App
                     ├─ 管理介面 Index.html（含「⟳ 立即更新看板」按鈕）
                     ├─ CRUD API（google.script.run → ScriptProperties 驗證 PIN）
                     └─ 唯讀 CSV 端點 doGet?action=csv&sheet=tasks|schedule&key=<CSV_TOKEN>
                               │                       ▲
                               ▼                       │（即時讀 Google Sheets）
                         Google Sheets（唯一資料來源：Tasks / Schedule）
                               │
                               ▼  CSV（經 GAS 端點，免「發布到網路」）
                     GitHub Actions（cron + workflow_dispatch）
                     ├─ unittest（36 項）→ Python/Pillow 產 758×1024 L 模式 PNG
                     ├─ 與 board-assets 分支上的舊圖比 SHA-256：相同就跳過、不 commit
                     └─ 不同才 commit → push 到「看板儲存庫自己的 board-assets 分支」
                               │
                               ▼  HTTPS（raw.githubusercontent.com，公開儲存庫、免任何網站）
                     Kindle Paperwhite 1（KUAL 擴充選單 → update.sh 迴圈）
                     ├─ 靜態 curl + 現代 CA 憑證包下載 PNG → 驗證 PNG 簽章 → md5 比對
                     ├─ /usr/sbin/eips -c / -g 刷圖 → eips 疊印 Sync / Bat
                     └─ rtcwake 休眠（充電／USB 連線時自動待命）
```

**與 SPEC 的主要差異（依實際需求調整）**
1. **不使用 flymymind.com／不建任何網站**：圖檔改放看板專案自己的 `board-assets` 分支，Kindle 直接抓 `raw.githubusercontent.com`（快取約 5 分鐘；儲存庫需 Public）。Docusaurus 網站完全沒被碰。
2. **CSV 改由 GAS Web App 的 `doGet?action=csv` 端點提供**：不再需要 Sheets「檔案 → 共用 → 發布到網路」，資料仍即時來自 Google Sheets；`key` 必須等於指令碼屬性 `CSV_TOKEN`，否則回 `Unauthorized`。
3. 版面依實際裝置回饋調整：頂部保留 20px 黑底給 Kindle 原生狀態列；任務字型放大約 20%、行高與間距加大（見 §3）。
4. `update.sh` 增加「充電／USB 連線時暫停迴圈」、「開機自動解析 /usr/sbin/eips 等絕對路徑」、「保留 last_download.bin 供檢查」等實戰修正（見 §5）。

---

## 2. 各部分實作細節

### 2.1 Google Apps Script（`gas/`）

| 檔案 | 內容 |
|---|---|
| `Setup.gs` | `onOpen()` 建立「看板管理」選單；`setupAll()` = `setupSheets()` + `installDailyTrigger()`；`removeDailyTrigger()`。 |
| `Code.gs` | `doGet(e)`（`action=csv` → 回 CSV；否則回 `Index.html`）；`verifyPin` / `getBoardData` / `addTask` / `toggleTask` / `deleteTask` / `updateSchedule` / `triggerBoardRender`。 |
| `Index.html` | 單檔 Vanilla JS + CSS 手機介面（PIN Gate、今日作業、週課表編輯、底部固定的「⟳ 立即更新看板」按鈕）。 |
| `appsscript.json` | `timeZone: Asia/Taipei`、`runtimeVersion: V8`、`webapp: { executeAs: USER_DEPLOYING, access: ANYONE_ANONYMOUS }`（另含 `executionApi: MYSELF`，最後未使用）。 |
| `.clasp.json` | clasp 綁定的 `scriptId` / `parentId`（已提交到 repo，非秘密）。 |

**`setupSheets()` 重點**
- 時區設 `Asia/Taipei`；建立/校正 `Tasks`（`id, date, category, task, note, done`）與 `Schedule`（`weekday, periods, items`）。
- 標題列：`#2C3E50` 底、白色粗體 11pt、置中、凍結第 1 列（`setFrozenRows(1)`）、`setNumberFormat('@')` 先設純文字再寫入。
- 欄寬：Tasks `80/115/90/280/160/65`；Schedule `80/360/240`。
- 資料列：Noto Sans TC 10pt、`applyRowBanding(LIGHT_GREY)`（重套前先移除舊 banding）；task/note/periods/items 換行；`date` 欄 `B2:B1000` 設 `@` 純文字。
- 驗證：`C2:C500` 科目下拉（國語/數學/英語/自然/社會/例行/其他，allowInvalid=false）；`F2:F500` `insertCheckboxes()`；Schedule `A2:A50` 數字 1–5。
- 條件格式：`=$F2=TRUE` → `A2:F500` 灰底 `#EFEFEF`＋字色 `#888888`＋刪除線；`=$B2="DAILY"` → `B2:B500` 淺藍 `#E3F2FD`。
- `Schedule` 自動補 weekday 1–5 列。
- **可重複執行**，不清資料。

**`installDailyTrigger()`**：先刪掉舊 `resetDailyTasks` 觸發器，再 `newTrigger('resetDailyTasks').timeBased().everyDays(1).atHour(0).nearMinute(5).inTimezone('Asia/Taipei').create()`（`nearMinute` 會落在 00:00–00:20 之間）。

**`resetDailyTasks()`**：`LockService` 防重入；`DAILY`（不分大小寫）的 `done` 設 `false`；選配刪除 `ARCHIVE_AFTER_DAYS`（預設 14，設 `0/off/false` 停用）天前且 `done=TRUE` 的歷史列，由下往上分組 `deleteRows`；回傳 `{ok, data:{dailyReset, archived, archiveDays}}`。

**`Code.gs` 重點**
- 所有公開 API 第一參數 `pin`，`assertPin_()` 與 `APP_PIN` 嚴格比對，失敗拋 `Unauthorized`；外層 try/catch 回 `{ok:false, error}`。`ok(value)` / `fail(msg)` 格式。
- `getBoardData`：今日用 `Utilities.formatDate(new Date(), 'Asia/Taipei', 'yyyy-MM-dd')`；納入 `DAILY`、`date==today`、`date<today && !done`（標 `overdue`）；排除未來、昨日以前已完成；排序：未完成優先 → 逾期（舊→新）→ 今日 → DAILY；排序 key 用 `codeTaskRank_(task, todayKey)`。手動新增缺 `id` 的列會自動補 UUID 並寫回（`codeBackfillMissingIds_`，取不到鎖就略過）。
- `addTask`：日期接受 `YYYY-MM-DD` / `YYYY/MM/DD` / `YYYY/M/D` / `DAILY`（不分大小寫）；科目須在清單；task 必填 ≤500 字、note ≤200；UUID 用 `Utilities.getUuid()`。
  - **重要細節**：`setupSheets()` 在 `F2:F500` 插入核取方塊後，空白列其實是 `FALSE`，`getLastRow()` 會是 500。因此 `codeFindFreeTaskRow_()` 改找「id 與 task 都空」的第一列（通常第 2 列）寫入，而不是 append 到第 501 列。
  - 寫入前先把 date/task/note 欄設 `@`，再 `setValues`，done 欄 `insertCheckboxes()`；文字以 `=` 開頭時前綴 `'`（`codePlainText_`）。
- `toggleTask(pin, id, done)`：有給 `done` 就設布林，否則反轉。`deleteTask` 直接 `deleteRow`。所有寫入用 `withScriptLock_`（15 秒）。
- `updateSchedule(pin, weekday, periods, items)`：weekday 1–5、各 ≤300 字，找現有列更新，找不到就新增。
- `triggerBoardRender(pin)`：讀 `GH_TOKEN`、`GH_REPO`、`GH_WORKFLOW_ID`（預設 `kindle-board.yml`）、`GH_REF`（預設 `main`），`UrlFetchApp.fetch` POST `.../actions/workflows/<id>/dispatches`，`muteHttpExceptions:true`；204/200 算成功，其他回傳碼＋body 前 200 字。
- **CSV 端點**（`doGet?action=csv`）：`codeServeCsv_(params)` 驗 `params.key === CSV_TOKEN`；`sheet=tasks|schedule`（其他值回 `Unknown sheet`）；`codeSheetToCsv_` 用 `csv.reader` 相容的標準 CSV 引號規則；Tasks 略過 id/task 皆空的列（核取方塊 FALSE 列）；Schedule 只留 weekday 1–5；`Date` 物件轉 `yyyy-MM-dd`、布林轉 `TRUE/FALSE`。
- **指令碼屬性**：`APP_PIN`、`CSV_TOKEN`（必填）；`GH_TOKEN`、`GH_REPO`、`GH_WORKFLOW_ID`、`GH_REF`、`ARCHIVE_AFTER_DAYS`（選配）。

**`Index.html`**
- PIN Gate：`localStorage` 存 PIN；`verifyPin` 成功才進 app；任何 API 回 `Unauthorized` 就清除並回 Gate。所有呼叫包成 `api(fn, ...args)`（自動把 `state.pin` 放第一個參數）。
- 今日作業：`[今天][明天][每日例行]` 膠囊＋日期輸入、科目下拉、備註、任務 textarea；新增成功後 `loadBoardData()`。任務清單分「逾期／今天／每日例行／未來」；大核取方塊 Optimistic UI（失敗還原）；刪除有 `confirm`。
- 「⟳ 立即更新看板」：sticky 固定在底部 Tab 列上方；呼叫 `triggerBoardRender`；成功後 30 秒冷卻（`localStorage` 記時間，每秒倒數）。
- 週課表編輯：週一～週五 `<details>` 卡片，各自表單呼叫 `updateSchedule`。

**部署方式（實際用 clasp 完成）**
```bash
cd gas
clasp create --type sheets --title "Kindle 作業看板" --rootDir .   # 建立新試算表＋容器式腳本，產生 .clasp.json
# 注意：clasp create 會覆寫 appsscript.json（時區變 America/New_York、webapp 設定消失）→ 要改回來再 push
clasp push --force
clasp deploy --description "v1"
clasp list-deployments      # 取 deploymentId → https://script.google.com/macros/s/<DEPLOYMENT_ID>/exec
```
- `clasp run` **不可用**（google 提供的 clasp OAuth client 沒有執行權限；要自建 GCP OAuth client 才行），所以 ScriptProperties 與第一次 `setupAll()` 授權是請使用者在 Apps Script 編輯器手動做的（一次）。
- 多餘的 deployment 用 `clasp undeploy <id>` 刪掉，只留正式的一個。之後改程式碼要重新 `clasp push` + 建立新版本重新部署（或 redeploy 同一 deploymentId 以維持 URL）。

### 2.2 產圖引擎（`renderer/render_board.py`）

- 環境變數：`TASKS_CSV_URL`、`SCHEDULE_CSV_URL`（http(s) 或本機路徑）、`OUTPUT_PATH`（預設 `dist/board.png`）、`FONT_BOLD_PATH`、`FONT_REGULAR_PATH`。
- 測試／預覽 CLI：`--now 2026-12-21T15:59`、`--tasks-file`、`--schedule-file`、`--output`。
- 全程 `ZoneInfo("Asia/Taipei")`；不把執行時間畫進圖中（PNG checksum 穩定）；輸出 `img.convert("L")` + `save(..., optimize=True)`。
- 字型：`renderer/fonts/NotoSansTC-Regular.otf`、`NotoSansTC-Bold.otf`（來自 notofonts/noto-cjk `Sans/SubsetOTF/TC/`，SIL OFL）。解析順序：`FONT_*_PATH` → `renderer/fonts/NotoSansTC-{Bold,Regular}.{ttf,otf}` → `NotoSansTC-VF.ttf`（可變字型用 `set_variation_by_name`）→ 系統字型（Windows `NotoSansTC-VF.ttf`/`msjhbd.ttc`；Linux Noto CJK）。
- 日期解析：`YYYY-MM-DD`、`YYYY/MM/DD`、`YYYY/M/D`、`DAILY`（`upper()` 比對）；不存在的日期（如 2/30）回 `None` 並略過該列。
- 任務挑選：`DAILY`、`due==today`、`due<today && !done`（`overdue=True`）；排除未來與過去已完成；排序 key `(done, rank[0逾期/1今日/2DAILY], due, order)`。
- 課表切換 `select_schedule(today, now_time)`：週一～五 <16:00 今日；週一～四 ≥16:00 明日；週五 ≥16:00、週六、週日 → `下週一課表`。
- 斷行：`_TOKEN_RE = r"[A-Za-z0-9]+(?:[._\-/:][A-Za-z0-9]+)*|."`（CJK 逐字、英數詞彙不拆）；`wrap_text(text, font, width, max_lines, initial_prefix)` 前綴不會被拆；>2 行最後一行加「…」。**`_fit_with_ellipsis` 一定要量測 `font.getlength(prefix + "…")` 的完整字串**（見 §5 問題 6）。
- 版面座標（最終版，單位 px，畫布 758×1024）：

| 區塊 | y 範圍 | 內容 |
|---|---|---|
| 狀態列保留區 | 0–20 | **純黑**，與 Header 連成一條；`TOP_MARGIN=20`（給 Kindle framework 重繪原生狀態列） |
| Header | 0–104 | 黑底白字；日期 Bold 38px（左，x=24）、`已完成 X / Y` Bold 26px（右對齊 x=734），文字垂直中心 y=62（`TOP_MARGIN + 84/2`） |
| Tasks | 104–650 | 見下 |
| Schedule | 650–976 | 上緣 3px 黑線；標題 Bold 28px 中心 y=678；7 節科目 4+3 兩列圓角格（26px，太長自動縮字到 16px）；`items` 框 y 860–966（非空：黑底圓角＋白 Bold 26px `必帶：…`，最多 2 行；空：淺灰 `#E6E6E6` 底＋深灰 `無特別攜帶物品`） |
| Footer | 976–1024 | 純白留給 `eips` 疊印（第 38 列） |

- Tasks 區細節（最終版）：
  - `TASKS_TOP_PAD=8`、`TASKS_BOTTOM_PAD=8`。
  - 任務字 Bold **34px**、備註 Regular **24px**、行高 **46px**、備註行高 **34px**、項目間距 **12px**、核取方塊 **32×32**（未完成空心粗框 3px；已完成黑底＋白勾線寬 4px）。
  - `TEXT_LEFT = 24 + 32 + 14 = 70`；`TEXT_WIDTH = 664`；`MAX_TASK_LINES=2`；`MAX_VISIBLE_TASKS=10`；溢位提示 Regular 24px（行高 34）。
  - 文字格式：`[逾期] `（若逾期）＋`[科目] `＋任務內容；已完成文字改深灰 80＋2px 刪除線（只畫在任務文字行）。
  - 備註：單行任務且 `task寬+16+note寬 ≤ 664` → 右側對齊（`anchor="rm"` 於 x=734）；否則次行（先截斷加「…」）。
  - 版面規劃 `plan_tasks()` 先算每筆高度；全部放得下才全顯示，否則先預留溢位列（`OVERFLOW_LINE_H=34` + gap）再盡量塞；`TaskPlan(layouts, hidden_count, overflow_y)` 公開給測試驗證不重疊、不超出區域。
  - 空清單：中央顯示「今天沒有作業，好好休息！」Regular 28px 深灰。
- 顏色只用 `INK=(0,0,0)`、`GRAY=(80,80,80)`、`LIGHT_BG=(230,230,230)`、`PAPER=(255,255,255)`。
- 單元測試（`renderer/tests/test_render_board.py`，標準庫 `unittest`，**36 項**）涵蓋：日期解析、done 解析、過濾排序、CSV 半形逗號/換行/BOM、課表切換（15:59/16:01/週五 16:05/週末）、斷行與省略號（含非加性字型回歸測試）、尺寸/模式/透明度、footer 純白、頂部 20px 黑色保留區、字型放大、決定性（同輸入同 bytes）、溢位不重疊、長 items 換行、CLI。

### 2.3 GitHub Actions（`.github/workflows/kindle-board.yml`）

- 觸發：`cron: '45 7-13 * * *'`（台灣 15:45–21:45 每小時）、`cron: '0 22 * * *'`（台灣 06:00）、`workflow_dispatch`；`concurrency: kindle-board`（不取消進行中）；`permissions: contents: write`。
- Job env：`BOARD_PATH_TOKEN`、`TASKS_CSV_URL`、`SCHEDULE_CSV_URL`（secrets）；`DEPLOY_REPO: ${{ vars.DEPLOY_REPO || github.repository }}`；`DEPLOY_BRANCH: ${{ vars.DEPLOY_BRANCH || 'board-assets' }}`。
- 步驟：checkout → 驗證 secrets（`BOARD_PATH_TOKEN` 必須 `^[A-Za-z0-9]{16}$`）→ setup-python 3.12 → `pip install -r renderer/requirements.txt`（`Pillow>=10.0.0`、Windows 才裝 `tzdata`）→ `Prepare CJK fonts`（`renderer/fonts` 已有就跳過，否則從 raw.githubusercontent 下載 Noto OTF）→ `python -m unittest discover -s renderer/tests -p "test_*.py" -v` → `python renderer/render_board.py`（`OUTPUT_PATH=/tmp/board.png`，`FONT_BOLD_PATH`/`FONT_REGULAR_PATH` 指到 `renderer/fonts/*.otf`）。
- 發佈步驟（不用 actions/checkout 處理部署分支，直接 git）：
  ```bash
  mkdir -p deploy-repo && cd deploy-repo && git init -q
  git remote add origin "https://github.com/${DEPLOY_REPO}.git"
  AUTH=$(printf 'x-access-token:%s' "$DEPLOY_TOKEN" | base64 -w0)   # DEPLOY_TOKEN = secrets.DEPLOY_PAT || secrets.GITHUB_TOKEN
  git config http.extraheader "AUTHORIZATION: basic ${AUTH}"
  # 分支存在 → fetch --depth 1 + checkout -B；不存在 → git checkout --orphan "$DEPLOY_BRANCH"
  # 若 kindle/<BOARD_PATH_TOKEN>/board.png 已存在且 sha256 相同 → exit 0（不 commit）
  # 否則 cp、git add、git commit -m "chore(kindle): update board.png [skip ci]"、git push origin HEAD:${DEPLOY_BRANCH}
  ```
- 實測：第一次建立 `board-assets` 分支；第二次相同內容 log 顯示「SHA-256 相同…跳過 commit 與 push」且 branch SHA 不變；資料變更時正常更新。
- 已設定的 GitHub Secrets：`TASKS_CSV_URL`、`SCHEDULE_CSV_URL`（＝`<WEB_APP_URL>?action=csv&sheet=...&key=<CSV_TOKEN>`）、`BOARD_PATH_TOKEN`；Variables 未設定（用預設同 repo + `board-assets`）。
- Raw 網址：`https://raw.githubusercontent.com/Y0112358/kindle-homework-board/board-assets/kindle/<BOARD_PATH_TOKEN>/board.png`（實測 200 `image/png`；快取 `max-age=300`）。

### 2.4 Kindle 端（PW1 / EY21 / 韌體 5.6.1.1 / 序號前綴 B024 實機）

**越獄與基礎環境（實際走過的流程）**
1. 備份 `documents/`（167 檔、約 98MB）到電腦。
2. 飛航模式開啟；把官方 `update_kindle_5.4.4.2.bin`（191,596,279 bytes）放根目錄，**不退出 USB**，長按電源 20–30 秒強制重開 → 自動裝成 **5.4.4.2 (232331 003)**。
3. 把 `kindle-5.4-jailbreak.zip` 解出的 7 個檔（`Update_jb_$(cd mnt && cd us && sh jb.sh).bin`、`bridge.conf`、`bridge.sh`、`developer.keystore`、`gandalf`、`jb.sh`、`json_simple-1.1.jar`）放根目錄 → 安全退出 USB → 設定 → 選單 →「更新您的 Kindle」→ 畫面底部 `**** JAILBREAK ****` → 設定選單重新啟動。根目錄檔案被清掉並出現 `mkk/`、`rp/`。
4. 放官方 `update_kindle_5.6.1.1.bin`（217,523,739 bytes）→「更新您的 Kindle」→ 開機看到 `**** BRIDGE+ ****` → 回到 5.6.1.1 (268989 035)。
5. 放 `Update_hotfix_universal.bin`（Hotfix 2.5.0，3,743,762 bytes）→「更新您的 Kindle」→ 書庫出現 **Run Hotfix**（`documents/Run Hotfix.run_hotfix`）→ 點開讓它跑完（root 出現 `libkh/bin/fbink`；最後會重啟 GUI）。
6. `KUAL-KDK-2.0.azw2`（KUAL v2.7.37-gfcb45b5-20250419）放 `documents/` → 書庫出現 KUAL／Kindle Launcher，可正常開啟（表示 Hotfix 的開發者憑證生效）。

**實際放到 Kindle 的檔案**
```text
/mnt/us/bin/curl                 靜態 ARM curl 8.21.0（moparisthebest/static-curl curl-armhf；musl + OpenSSL 3.5.7；可在 PW1 kernel 2.6.31 執行）
/mnt/us/bin/ca-bundle.crt        curl.se 的 Mozilla 根憑證包（189,475 bytes）— Kindle 內建憑證過舊，必須 --cacert
/mnt/us/dashboard/update.sh      主迴圈腳本（repo 內為 placeholder，部署時 sed 換入實際 owner/repo/token）
/mnt/us/dashboard/update.log     執行 log（自動）
/mnt/us/dashboard/last_download.bin  每次下載成功的原始檔（不論驗證是否通過都保留，供檢查）
/mnt/us/dashboard/board_cur.png  驗證通過且已刷上螢幕的圖（md5 比對基準）
/mnt/us/dashboard/curl_error.log curl stderr
/mnt/us/extensions/homework-board/{config.xml,menu.json,start.sh,stop.sh}
/mnt/us/documents/KUAL-KDK-2.0.azw2
/mnt/us/documents/Run Hotfix.run_hotfix（Hotfix 產生）
```

**已驗證的檔案雜湊（下載時核對用）**

| 檔案 | 大小 | SHA-256 / MD5 |
|---|---|---|
| `kindle-5.4-jailbreak.zip` | 87,646 | SHA-256 `b4bb064df53eb708c762364a55cc9478648ea347c11c92e2e771f5a0b20d1824` |
| `update_kindle_5.4.4.bin`（**本機不能用**） | 191,528,611 | SHA-256 `a423c81903fcba48b0b9f9d5b9ce06503dc00eab468c02d0cf6adb05d2ade3a8` |
| `update_kindle_5.4.4.2.bin`（降級用） | 191,596,279 | MD5 `2a1993b57c9230d8892528fb661e04c9`、SHA-256 `aac0251864fdaad399a2739f8a165815bed18a1f4de6cf30940984c4bd1b14f9` |
| `update_kindle_5.6.1.1.bin` | 217,523,739 | SHA-256 `6be62d30df26894b08083dbc55d23774756710c3a44c9a1d0075dd02d12090c9` |
| `Update_hotfix_universal.bin`（2.5.0） | 3,743,762 | SHA-256 `94d5c05254b70c4905392515411f620168ac238db62c7dcbc48a1e31d5de6c59` |
| `KUAL-v2.7.37-gfcb45b5-20250419.tar.xz` | 224,876 | SHA-256 `40c4b68712213adc7b667b9502cdd0c8099761fce1e1bf2b161b84102af54135` |
| `KUAL-KDK-2.0.azw2` | 131,070 | SHA-256 `1d7cf02741be9e8f9c541af4eb5e1a97c00ab158819236749dba9250ad1fd4a9` |
| `curl-armhf`（8.21.0） | 3,828,396 | SHA-256 `e34d59a37903cdfc1d7807ae3b8659f708d1f44eff68790f716d33e257b101b7` |
| `ca-bundle.crt` | 189,475 | SHA-256 `e356a5219f234da64b8589947e3a6f1ed9fc0906358c8d354d804bf3c0ff2f12` |

（`curl-armv7` 8.11.0 也下載了但沒用到；5.4.4.2/5.6.1.1 最後是用 Python 8MB 分段 Range 平行下載：S3 單一連線很慢，16 條連線約 3 分鐘抓完 390MB。）

**`update.sh` 行為（最終版）**
- 常數：`BOARD_URL`、`CURL_BIN=/mnt/us/bin/curl`、`CA_BUNDLE=/mnt/us/bin/ca-bundle.crt`、`IMG_TMP=/tmp/board_new.png`、`IMG_CUR=/mnt/us/dashboard/board_cur.png`、`HEADER_TMP=/tmp/board_headers.txt`、`STATE_DIR=/mnt/us/dashboard`、`FORCE_REFRESH_EVERY=4`、`WIFI_WAIT_SEC=60`、`WIFI_POLL_SEC=2`、`CURL_MAX_TIME=20`、`MIN_PNG_BYTES=5000`、`PNG_SIG_MD5=e9dd2797018cad79186e03e8c5aec8dc`。
- 啟動：`mkdir`、寫 `/tmp/board.pid`、log、`lipc-set-prop com.lab126.powerd preventScreenSaver 1`、log curl 版本；`resolve_bin` 找 `eips`（`eips /usr/sbin/eips /usr/bin/eips …`）與 `gasgauge-info` 絕對路徑；log 路徑。
- 主迴圈：
  1. `lipc-get-prop com.lab126.powerd isCharging` 原始值有變化就寫 log。
  2. `is_charging` 為真（USB／充電器）→ log 一次後每 20 秒迴圈待命（不連網、不休眠）；結束待命時 log。
  3. `wifi_on`（`lipc-set-prop com.lab126.cmd wirelessEnable 1`）→ `wait_for_wifi`：每 2 秒 `ifconfig wlan0 | grep -q "inet addr"`，最多 60 秒；等待期間每 10 秒重送一次 `wifi_on`。逾時 log 附 `ifconfig wlan0` 輸出。
  4. `process_download`：curl（有 CA bundle 就加 `--cacert`，`-sSL --max-time 20 -D headers -o tmp`，stderr → `curl_error.log`）→ 成功就 `cp` 到 `last_download.bin` → `sync_clock_from_headers`（取最後一個 `Date:` 標頭，解析成 `YYYY-MM-DD HH:MM:SS` 再 `date -u -s`，失敗試 BusyBox 緊湊格式）→ `is_valid_png`（`wc -c` > 5000 且 `dd if=file bs=1 count=8 | md5sum` == `e9dd…`）→ md5 與 `board_cur.png` 比對；不同＝內容變更，相同但 `checks_since_refresh >= 4`＝定期全刷，否則只疊印；要刷時 `eips -c` → sleep 1 → `eips -g tmp` → sleep 1 → `mv tmp board_cur.png` → `REFRESHED_THIS_CYCLE=1` → `overlay_status`。
  5. `wifi_off`（`wirelessEnable 0`）。若期間變成充電中 → `continue` 不快眠。
  6. `compute_sleep_seconds`：15:00–21:59 → 3600s；06:00–07:59 → 到今日 15:55；22:00–05:59 → 到隔日 06:15；08:00–14:59 緩衝 → 到今日 15:55；最少 60s。
  7. `rtcwake -d /dev/rtc1 -m mem -s "$SLEEP_SEC"`（捕獲 rc 與輸出；失敗改試 `rtcwake -m mem -s`；再失敗 log 後 `sleep 300`）→ 醒來 `sleep 3` 下一輪。
- `overlay_status`：`gasgauge-info -s | tr -d '% '`；正常：`eips 2 38 "Sync: MM/DD HH:MM"`（`TZ=CST-8 date '+%m/%d %H:%M'`）＋`eips 36 38 "Bat: XX%"`；電量 ≤15：`eips 16 38 "!! LOW BATTERY (XX%) !!"`；用 `/tmp/board_overlay_state` 記版型，若字長/位置變了且本輪沒全刷就先 `eips -c` + `eips -g board_cur.png` 重刷白底避免殘字。
- `rotate_log`：>200KB 只留最後 400 行；`trap on_signal TERM INT` 會關 Wi-Fi、刪 PID；忽略 HUP。

**`start.sh` / `stop.sh`（KUAL）**
- `menu.json`：兩個項目都要 `"action": "./start.sh"` / `"./stop.sh"` 且 `"exitmenu": true`（詳見 §5）。
- `start.sh`：寫 log「收到 KUAL 啟動請求」→ 先殺 `/tmp/board.pid` 與 `ps | awk '/\/mnt\/us\/dashboard\/update\.sh/'` 找到的殘留程序 → `preventScreenSaver 1` → `/bin/sh update.sh >/dev/null 2>&1 &` → 寫 PID。
- `stop.sh`：依 PID（再掃 `ps`）kill/kill -9、殺 `rtcwake`、`echo 0 > /sys/class/rtc/rtc1/wakealarm`、`preventScreenSaver 0`、刪 PID。

---

## 3. 需求變更與最終版面

| 項目 | 最初 | 最後（依使用者回饋） |
|---|---|---|
| 圖檔託管 | `study.flymymind.com/kindle/<TOKEN>/board.png` | `raw.githubusercontent.com/Y0112358/kindle-homework-board/board-assets/kindle/<TOKEN>/board.png`（不建網站、不碰 Docusaurus） |
| CSV 來源 | Sheets 發布到網路 | GAS Web App `doGet?action=csv&key=<CSV_TOKEN>` |
| 手動更新 | SPEC 的「立即同步至看板」 | 保持：sticky 按鈕「⟳ 立即更新看板」→ GAS `triggerBoardRender`（用 gh CLI OAuth token 當 `GH_TOKEN`） |
| Header 頂端 | y 0–84、無保留 | **TOP_MARGIN=20 純黑**（與 Header 連成一條，避開 Kindle 原生狀態列）；Header 區塊 0–104、文字中心 y=62 |
| 任務字型 | Bold 28 / 備註 Regular 20 | **Bold 34 / Regular 24**（各 +20% 左右） |
| 行高與間距 | 行高 34 / 備註行高 22 / 項目間距 4 / 核取方塊 26 | **行高 46 / 備註 34 / 項目間距 12 / 核取方塊 32**、溢位字 24、空狀態字 28 |
| Tasks 區域 | y 84–650 | y **104–650** |

> 中間曾試過 `TOP_MARGIN=60` 白邊，使用者覺得留白太多 → 改為 20px 且黑色。`TOP_MARGIN` 是單一常數，之後要微調只改它（測試會檢查 20px 黑色區內無文字）。

---

## 4. 部署現況（截至本文）

- GitHub：`Y0112358/kindle-homework-board`（Public）；`main`（程式碼）、`board-assets`（只有 `kindle/<BOARD_PATH_TOKEN>/board.png` 的孤兒分支）。
- GAS：試算表「Kindle 作業看板」＋綁定腳本；Web App 已部署（Execute as Me / Anyone）；`setupAll()` 已執行（Tasks/Schedule 存在、每日 00:05 觸發器已安裝）；ScriptProperties 已設 `APP_PIN`、`CSV_TOKEN`、`GH_TOKEN`、`GH_REPO`、`GH_WORKFLOW_ID=kindle-board.yml`、`GH_REF=main`。CSV 端點實測回傳正確 CSV（Tasks 略過空白核取方塊列）。
- 使用者在手機網頁已成功新增兩筆作業（數學 `Chap2, p45-56`、國語 `第二課 生字`），GitHub Actions 已據此產圖；線上 `board.png` 為最新 20px 黑底 Header 版（19,293 bytes）。
- Kindle：越獄／5.6.1.1／Hotfix/KUAL/curl/CA/腳本/擴充選單全部裝好；**已成功顯示過一次看板**（22:03 成功下載 16,048 bytes 並 `eips` 刷出）。之後一次更新失敗是因 `wlan0` 消失（見 §5 問題 11），最新版面已上線，待下次重開機後在裝置上確認。
- 本機工作目錄 `C:\Users\askal\kindle_jailbreak_work\`：下載的韌體/越獄檔（`files/`）、`docs/`（kindlemodding 文件 clone，含 jailbreak zip 與 MRPI）、`stage/`、`kindle_backup/documents`（98MB 備份）、`kindle_deploy/`（已填 token 的 `update.sh` 與 KUAL 檔）、`verify/`（各版 PNG 預覽）、`deploy.env`、`GAS_PROPERTIES.txt`、`chunked_dl.py`。**`deploy.env` 與 `GAS_PROPERTIES.txt` 含真實秘密，不要 commit／上傳；確認穩定後可刪除。**

---

## 5. 遇到的問題與解法（照時間順序）

1. **相依 flymymind.com**：使用者只要 Google Sheets 當資料來源、不想維護網站。
   → 改成 GAS 提供 CSV 端點＋GitHub 自己的 `board-assets` 分支＋`raw.githubusercontent.com`；README／workflow／`update.sh` 全部移除 flymymind。
2. **手動更新按鈕需 GH_TOKEN**：`triggerBoardRender` 需 `GH_TOKEN/GH_REPO`。
   → 用使用者本機已登入的 `gh auth token`（OAuth，scopes 含 repo、workflow）寫入 GAS ScriptProperties；`gh` 的 token 可直接 POST `.../dispatches`（實測 204）。
3. **`clasp create --type sheets` 覆寫 `appsscript.json`**（時區變 America/New_York、webapp 設定消失）。
   → 每次 create 後重新寫回 `appsscript.json` 再 `clasp push`；`clasp run` 因權限不足不可用，改請使用者在編輯器手動跑 `setupAll()` 與貼 6 個 ScriptProperties（一次）。
4. **GAS addTask 被核取方塊擠到第 501 列**：`insertCheckboxes()` 讓 F2:F500 都是 `FALSE`，`getLastRow()`＝500。
   → `codeFindFreeTaskRow_()` 找第一個 id 與 task 皆空的列。
5. **CI 單元測試在 Linux 失敗（寬度多 2.4px）**：`getlength(prefix) + getlength("…")` ≠ `getlength(prefix + "…")`（平台 FreeType/shaping 差異）。
   → `_fit_with_ellipsis` 一律量測「prefix + 省略號」完整字串；新增假字型回歸測試。這也證明跨平台 CI 跑測試的價值。
6. **`update_kindle_5.4.4.bin` 被 Kindle 判「無效更新文件」**（B024、5.6.1.1；MD5 與 FTVDB 官方一致）。
   → 改用 `update_kindle_5.4.4.2.bin` 且**不退出 USB、插著線長按電源 20–30 秒強制重開**，成功降到 5.4.4.2。（MobileRead 對同症狀的建議就是 5.4.4.2＋強制重開。）
7. **Windows 複製檔後拔出，檔案消失**：可能是 FAT 寫入快取。→ 之後都用 PowerShell Shell.Application `InvokeVerb('Eject')` 安全退出再操作（本機對 USB 磁碟的 RemovalPolicy=1 快速移除，之後未再發生）。複製後一律 `sha256sum` 核對。
8. **KUAL 點 Start 後只關閉 KUAL、什麼都沒發生**（`update.log` 沒有 start.sh 的紀錄）。
   兩個原因：
   - KUAL JSON 選單項目要加 `"exitmenu": true`（否則走 stop() 的延後執行路徑）。
   - KUAL 以擴充資料夾為 cwd 執行 action 字串，`"action": "start.sh"` 不含斜線會被當 PATH 指令查找失敗（stderr 只寫到 `/var/tmp/KUAL.log`）；要寫 `"./start.sh"`（官方範例是 `./bin/xxx.sh`）。
   → 兩者都改；`start.sh` 開頭加 log 方便追蹤。
9. **舊 `update.sh` 殘留**：按 Start 被 `/tmp/board.pid` 的存活程序擋住（且訊息無處可看）。
   → `start.sh` 改成先依 PID 檔與 `ps` 掃描殺掉舊 process 再啟動新版。
10. **curl 錯誤 60（SSL 憑證 unable to get local issuer certificate）**：Kindle 2015 年根憑證不認識 raw.githubusercontent.com 的 Let's Encrypt 鏈（ISRG Root X1）。
    → 下載 curl.se `cacert.pem` 放 `/mnt/us/bin/ca-bundle.crt`，`update.sh` 加 `--cacert`。確認 curl 8.21 musl 靜態版可在 PW1 kernel 2.6.31 執行（`curl -V` 成功）。
11. **PNG 驗證連續誤判**（檔其實已完整下載，`last_download.bin` 與線上 SHA-256 相同）：
    - 先用過 `od -An -tx1`（不確定 BusyBox 行為）→ 改 `head -c 8 | md5sum`，但 **Kindle BusyBox 的 `head` 不支援 `-c`**，輸出空字串 → md5 是 `d41d8cd9…`（空字串的 md5）→ 還是誤判。
    - 最終：`dd if="$1" bs=1 count=8 | md5sum` 比對 `e9dd2797018cad79186e03e8c5aec8dc`（PNG 前 8 bytes 的 md5）。
    - 新增 `last_download.bin` 永久保留在 `/mnt/us/dashboard/`，以後可直接用電腦檢查下載內容。
12. **`eips` 找不到**：KUAL 背景程序的 PATH 只有 `/usr/bin:/bin`，`eips` 在 `/usr/sbin/eips`、`gasgauge-info` 在 `/usr/bin/gasgauge-info`。
    → 啟動時 `resolve_bin` 逐一試 `eips /usr/sbin/eips /usr/bin/eips …`，log 印出實際路徑。
13. **Wi-Fi 冷啟動重連超過 30 秒**（前幾次剛好已連線才 1 秒成功）。
    → `WIFI_WAIT_SEC` 30→60；等待中每 10 秒重送 `wirelessEnable 1`；逾時 log 印 `ifconfig wlan0` 輸出。
14. **有一次 `wlan0` 整個消失**（`wlan0: 無輸出`，重送無效）——多次休眠/USB 插拔後 Wi-Fi 驅動卡死。
    → 沒有可靠的軟體復活法，**重開機**即可恢復（KUAL 選單：設定 → 重新啟動）。若再發生可考慮在失敗時提示或自動排程重開。
15. **畫面無反應／觸控失效／USB 不列舉**：其實是 `rtcwake -m mem` 已休眠（螢幕停在最後畫面，Wi-Fi 也被 `wifi_off` 顯示成飛航模式）。
    - 一按 Start 或按電源喚醒後腳本馬上又跑一輪並立刻休眠 → 使用者體感「卡頓／當機」。
    - 對策：`is_charging`（`lipc-get-prop com.lab126.powerd isCharging`）為真時**不連網、不休眠**，每 20 秒待命；拔線才恢復。並把原始值寫 log。USB 插著要接電腦前建議先 KUAL → Stop（或靠充電待命）。
    - 另一個現象：Kindle 在 USB mass-storage 模式時，Kindle 端會 unmount `/mnt/us`，所以那段時間 `update.log` 不會有新行（不是腳本掛了）。
16. **`rtcwake` 有時失敗 `short write`**（第一次 `-d /dev/rtc1` 印 `wakeup from "mem" at Thu Jan 1 … 1970`，第二次預設 RTC 印正確時間但同樣 short write）→ 推測該次 suspend 被中斷（例如 USB／喚醒源或 Wi-Fi 狀態不穩），失敗後腳本 `sleep 300` 後再試；成功時（22:03）可正常休眠到使用者按電源喚醒（`rtcwake 完成`）。現在 log 會完整記錄 rc 與輸出，方便日後再查。
17. **KUAL 啟動後看不到 `Run Hotfix` 是否跑完**：無法從 USB 確認 `/var/local` 狀態；驗證方式就是能否打開 KUAL（簽章錯誤代表 Hotfix 未生效）。最後 KUAL 可正常開啟＝Hotfix OK。
18. **Kindle 原生狀態列覆蓋 Header**：framework（awesome/pillow）會重繪頂部狀態列在 framebuffer 上。一開始誤判需要 40–50px；先做 60px 白邊，使用者回饋「太多、要黑色、約 1/3」→ 最終 `TOP_MARGIN=20` 且併入黑色 Header；文字中心 y=62。若日後仍被壓到，只需調整 `TOP_MARGIN`（`HEADER_TEXT_CENTER_Y = TOP_MARGIN + 42`）。
19. **電子紙可讀性**：使用者要求待辦字型 +20%、行高與間距加大 → 見 §3 最終數值；因字變大，能顯示的任務數自然變少（溢位提示保留）。

---

## 6. 驗證指令速查

```bash
# 單元測試（36 項）
python -m unittest discover -s renderer/tests -p "test_*.py" -v

# 本機用 mock CSV 產預覽 PNG（--now 可模擬時間切換）
python renderer/render_board.py \
  --tasks-file renderer/tests/fixtures/tasks_sample.csv \
  --schedule-file renderer/tests/fixtures/schedule_sample.csv \
  --output dist/sample_board.png --now 2026-12-21T15:59

# 檢查 GAS CSV 端點（key = GAS 的 CSV_TOKEN）
curl -sL "<WEB_APP_URL>?action=csv&sheet=tasks&key=<CSV_TOKEN>"
curl -sL "<WEB_APP_URL>?action=csv&sheet=schedule&key=<CSV_TOKEN>"

# 手動觸發 workflow / 查看
gh workflow run kindle-board.yml --repo Y0112358/kindle-homework-board
gh run watch --repo Y0112358/kindle-homework-board
gh run view <run-id> --log | grep -E "SHA-256 相同|已更新 Y0112358"

# 檢查線上圖檔
curl -sI "https://raw.githubusercontent.com/Y0112358/kindle-homework-board/board-assets/kindle/<BOARD_PATH_TOKEN>/board.png"

# Kindle 端（USB 接上後看）
#   /mnt/us/dashboard/update.log        執行過程
#   /mnt/us/dashboard/last_download.bin 最近一次下載原始檔（應為 758x1024 L PNG）
#   /mnt/us/dashboard/board_cur.png     目前畫面上的圖
#   /mnt/us/dashboard/curl_error.log    curl 錯誤
```

---

## 7. 下次類似專案的檢查清單（Lessons Learned）

- **先做端到端最小驗證**：GAS CSV 端點 → GitHub Actions → raw 網址 → 本機下載 PNG，再接硬體；每個環節都有可獨立檢查的檔案（CSV、workflow log、PNG、`last_download.bin`）。
- **永遠保留下載原檔**：驗證失敗時不要刪掉暫存檔，複製一份到可從 USB 讀到的位置，否則只能猜。
- **BusyBox 陷阱**：Kindle 的 `head` 沒有 `-c`、`od` 參數不齊；能用 `dd` + `md5sum` 就別用 `head -c`/`od`。寫 shell 前先確認 BusyBox applet 選項。
- **PATH 陷阱**：KUAL/框架背景程序的 PATH 很短（`/usr/bin:/bin`）；`eips` 在 `/usr/sbin`。執行檔一律在啟動時用 `resolve_bin` 找絕對路徑並寫 log。
- **KUAL 擴充**：`menu.json` 每個項目要 `"exitmenu": true`；`action` 一定要含路徑（`./start.sh` 或 `bin/xxx.sh`），否則找不到且靜默失敗（錯誤在 `/var/tmp/KUAL.log`）。action 每次執行完 KUAL 會關閉，屬正常。
- **單一實例**：Start 前先殺舊程序（PID 檔＋`ps` 掃描）；log 第一行就寫啟動訊息。
- **舊裝置憑證**：2015 年前的 Kindle 根憑證不足 → 自備 Mozilla CA bundle + `curl --cacert`；不要用 `-k`。
- **舊韌體降級**：官方 `.bin` 被拒（invalid update file）時，試同版次的小改版（5.4.4→5.4.4.2）並用「不退出 USB＋長按電源強制重開」；事前查 MD5/SHA-256、只留一個 `.bin`、保飛航模式、不 factory reset（老機無法再註冊）。
- **USB 與電源狀態**：偵測 `com.lab126.powerd isCharging` 決定待命；USB 儲存模式時裝置端 `/mnt/us` 會被 unmount（裝置端寫 log 會靜默失敗）；離開前先在 KUAL 按 Stop。
- **休眠即「無反應」**：用 `rtcwake` 後螢幕停在最後畫面是正常；文件/UI 要說清楚，或像本專案在充電時不睡。`rtcwake` 失敗時記錄 rc/輸出再退避重試。
- **狀態列／框架重繪**：`eips` 直寫 framebuffer 會被系統狀態列覆蓋頂端；用可調 `TOP_MARGIN` 預留（本機實測 20px 黑底剛好）。
- **字型量測**：跨平台（Windows/Linux）FreeType 寬度可能不同，凡「前綴＋省略號」等字串都量測最終要畫的完整字串；CI 一定要跑單元測試。
- **部署憑證/秘密**：GAS 只用 ScriptProperties；`update.sh` 放 repo 的版本永遠是 placeholder，實際 token 只在部署副本（`kindle_deploy/update.sh`）與 Kindle 上；public repo 不要出現任何 token/PIN。
- **GitHub Actions 防膨脹**：部署分支用孤兒分支、內容相同時以 SHA-256 跳過 commit、auth 用 `base64(x-access-token:token)` 放 `http.extraheader`（避免 token 出現在 remote URL log）。
- **CI 字型**：repo 內放字型 OTF（約 11MB）可讓 CI 不依賴下載；workflow 仍保留「缺檔才下載」的 fallback。

---

## 8. v2 橫式黃金比例版面（2026-12-25）

依 `SPEC_Layout_kindle.md` 與 `board_template.svg` 改版：設計畫布 **1024×758**（橫式），
輸出時旋轉為 **758×1024** 給 KPW1 `eips -g`。**§1–§7 為 v1 直式版面的歷史紀錄**；
目前正式線上版本已改為本節的 v2（GAS 部署版本 3、main commit `1d85139`）。

### 8.1 已定案的設計決策（使用者確認）

1. **底部狀態列（Sync／電量）＝方案 A：純雲端渲染**。FBInk CLI 沒有通用的文字旋轉參數（`FORCE_ROTA` 只支援 Kobo/sunxi），
   因此不做終端疊印；電量採「更新當下的電量」即可（非即時）：
   Kindle 每次連網更新時把 `gasgauge-info -s` 的電量回報 GAS，GAS 以伺服器時間記錄；
   下次 workflow 產圖前讀取 status 並把 Sync 時間與電量畫進 footer。
2. **氣象＝Open-Meteo**（免 API key）：`renderer/weather.py` 抓 daily forecast（`timezone=Asia/Taipei`, 3 天），
   WMO code → 5 種圖示類別（clear/partly/overcast/rain/thunder）＋中文描述；抓取失敗仍輸出 `available:false`，看板顯示「尚無天氣資料」。
3. **旋轉與 LEFT_MARGIN**：`BOARD_ROTATE=270`（預設，順時針 90°：設計畫布左緣 → 直式影像頂端，對應 Kindle 原生狀態列）、
   `BOARD_LEFT_MARGIN=40`（狀態列仍啟用；停用後可設 20＝規格書預設），左側預留區改純白（不畫模板灰色輔助條）。
   兩者皆可用環境變數／CLI 參數覆寫。
4. **待辦 >7 筆＝動態縮小字型與行高**（不是 6 筆＋溢位）：1–7 筆列高 76／字 26；
   8 筆列高 66／字 23；9 筆列高 59／字 20；>9 筆列高 57（k=0.75）／字 20，顯示 8 筆＋第 9 列 `...尚有 N 項未顯示`。
   核取方塊、科目膠囊、備註、分隔線同步依 k 縮放；7×57＝399 以內，不超出待辦區 y 168–700。

### 8.2 新架構與檔案

```text
Google Sheets → GAS CSV 端點 ─┐
GAS status 端點（電量/時間） ─┼─▶ GitHub Actions
Open-Meteo API → weather.json ┘      │ renderer/render_board.py
                                      ├─ Jinja2 templates/board.svg.j2 → SVG 1024×758
                                      ├─ resvg_py.svg_to_bytes（載入 Regular/Medium/Bold OTF，skip_system_fonts=True）
                                      ├─ Pillow convert("L")（1024×758 預覽，選配 PREVIEW_PATH）
                                      ├─ transpose ROTATE_270/ROTATE_90 → 758×1024
                                      └─ save optimize=True → board.png
                                             │ 有變才 git commit --amend + force-push
                                             ▼
                                      board-assets 分支（固定 1 個 commit）
                                             │
Kindle update.sh：curl 下載 → 驗證 → eips → report_battery（?action=report&bat=XX）→ 休眠
```

- `renderer/templates/board.svg.j2`：完整橫式模板（沿用 `board_template.svg` 的座標／色票／CSS 類別 `.font-sans/.bold/.medium/.regular`）。
  向量天氣圖示 5 種（晴＝圓＋8 射線；多雲＝太陽＋白底雲；陰＝前後兩朵雲；雨＝模板雨雲；雷雨＝雲＋閃電；
  路徑座標皆在 96×85 內）。文字內容全部由 Python 計算後傳入；`autoescape=True` 防止任務文字中的 `<>&"` 破壞 SVG。
- `renderer/weather.py`：`classify_wmo`、`parse_open_meteo`、`build_open_meteo_url`、`fetch_open_meteo`（永不丟例外）、
  `select_weather_panel`（`now.hour < 16` → 今日，`>=16` → 明日，回傳 `label_night`）、`weather_advice`
  （pop ≥ 40 → 建議攜帶雨具 emphasis；否則 tmin < 16 → 注意保暖外套；否則降雨機率低）、`load_weather_file`、CLI。
  環境變數 `WEATHER_PLACE`／`WEATHER_LAT`／`WEATHER_LON`（空字串會用預設值）。
- `renderer/render_board.py`（重寫為 SVG 管線，保留資料層：日期/CSV 解析、`select_tasks`、`select_schedule`、`wrap_text`、`truncate_to_width`、`_fit_with_ellipsis`）：
  - 新增 `compute_geometry(left_margin)`：`split_x = M + round((1024-M)*0.382)`；`lx=M+24, lr=split_x-24, rx=split_x+30, rr=994`。
    M=20 → split 404、l=44..380(336)、r=434..994(560)（與 SPEC 範本完全一致）；M=40 → split 416、l=64..392(328)、r=446..994(548)。
  - `BoardRenderer`：建構子 `(bold_font_path, medium_font_path, regular_font_path, left_margin)`；
    `build_metrics(row_h)` 產生 `TaskMetrics`（等比縮放）；`plan_tasks(tasks)` 產生 `TaskPlan(layouts, hidden_count, metrics, overflow_y, overflow_text)`；
    `_build_weather_context`、`_build_schedule_context`、`_build_tasks_context`、`_build_footer_context`；`build_svg` → `render`（1024×758 L）。
  - 輸出 API：`render_board_image(...)`／`generate_board_image(...)` 回傳 1024×758 橫式 L 影像；
    `rotate_for_kindle(img, rotate=270)` 回傳 758×1024 L；`save_png` 只存 L、optimize=True。
  - CLI：`--now --output --preview --tasks-file --schedule-file --weather-file --status-file --left-margin --rotate`；
    環境變數 `TASKS_CSV_URL SCHEDULE_CSV_URL OUTPUT_PATH PREVIEW_PATH WEATHER_JSON_PATH KINDLE_STATUS_JSON_PATH BOARD_ROTATE BOARD_LEFT_MARGIN FONT_*_PATH`。
  - 狀態 JSON 解析 `parse_kindle_status`：`battery` 或 `bat`（0–100 整數，字串可）、`syncedAtMs` 或 `synced_at_ms`
    （>1e11 視為毫秒，否則秒）；轉 Asia/Taipei 成 `Sync: MM/DD HH:MM`；電量條內寬最大 28px，`fill_w = round(28*bat/100)`；
    缺失顯示 `Sync: --/-- --:--`、`--%`。footer 文字左側為 `Open-Meteo · Google Sheets`（未使用 CWA 資料，故不列 CWA）。
  - 版面細節：天氣 `[今日]` 白底黑框／`[明日]` 黑底白字；高低溫文字若過寬自動縮字（44→最小 28）；膠囊 x=`lr-204`（M=20 → 176）；
    課表徽章 x 依標題實際量測寬度 `lx + width + 12`（「下週一課表」5 字不與 4 字重疊）；7 節行高 34、結束 y=572（距必帶框 20px）；
    必帶框有空／無兩種狀態；待辦列：一般（空心框＋淺灰膠囊＋Bold 26）、逾期（黑底白字「逾期」膠囊＋`[科目]` 前綴）、
    已完成（`#555` 打勾＋灰字＋刪除線）。進度條寬 160，填充寬 `round(160*done/total)`。
  - 依賴：`requirements.txt` 新增 `Jinja2>=3.1`、`resvg-py==0.6.0`；新增 `renderer/fonts/NotoSansTC-Medium.otf`（5,695,744 bytes）。
- `gas/Code.gs`：`doGet` 新增
  - `action=report&key=<CSV_TOKEN>&bat=<0-100>` → `codeHandleBatteryReport_`：驗 key、整數 0–100、寫 ScriptProperties
    `KINDLE_BATTERY`、`KINDLE_SYNCED_AT_MS = Date.now()`，回傳 `OK`（錯誤：`Unauthorized` / `Bad battery`）。
  - `action=status&key=<CSV_TOKEN>` → `codeServeStatus_`：回 JSON `{ok:true,battery,syncedAtMs}`（未回報為 null）；key 錯回 `{ok:false,error:'Unauthorized'}`。
  - 已 `clasp push --force`、`clasp version`（版本 3）、`clasp update-deployment <原 deploymentId> -V 3`（URL 不變）。
    實測：初始 status `{"ok":true,"battery":null,"syncedAtMs":null}`；`bat=abc` → `Bad battery`；wrong key → `Unauthorized`；
    `bat=88` → `OK`；之後 status → `{"ok":true,"battery":88,"syncedAtMs":1798174084462}`（這是測試回報值，Kindle 下次連網會以實際電量覆蓋）。
- `.github/workflows/kindle-board.yml`：
  - 新增 Medium 字型下載 fallback；`Fetch weather (Open-Meteo)`（vars `WEATHER_PLACE/LAT/LON`）；
    `Fetch Kindle status`（由 `TASKS_CSV_URL` 用 Python urlsplit/parse_qs 換成 `action=status`；curl 失敗或 JSON 無 ok → 寫 `{}`）；
  - Render 步驟加 `FONT_MEDIUM_PATH`、`WEATHER_JSON_PATH`、`KINDLE_STATUS_JSON_PATH`、`PREVIEW_PATH=/tmp/board_preview.png`、
    `BOARD_ROTATE`（預設 270）、`BOARD_LEFT_MARGIN`（預設 40）；
  - 發佈步驟：分支存在且 SHA-256 相同 → 跳過；不同 → `git commit --amend --no-edit` + `git push --force`（維持孤兒分支僅 1 個 commit）；
    分支不存在則建立孤兒分支。
  - 實測 run `51727358098`（workflow_dispatch，2026-12-25 12:50 台北）：21 秒成功；log：
    `[weather] available=True place=新北市新莊區 days=3`、`Kindle status: battery=88 syncedAtMs=...`、
    `[render_board] /tmp/board.png | 758x1024 mode=L | rotate=270 left_margin=40 | schedule=今日課表 | weather=今日 rain | sync=Sync: 12/25 12:48 battery=88%`、
    `已更新（amend 單一 commit + force-push）`。線上 raw PNG HTTP 200、image/png、41,403 bytes、758×1024 mode L、無透明；
    `board-assets` 分支 commit 數 = 1。
- `kindle/update.sh`：移除全部 `eips` 疊印（`overlay_status`、`OVERLAY_STATE_FILE`、狀態變更重刷邏輯），新增 `report_battery()`：
  在 Wi-Fi 連線期間（`process_download` 之後、`wifi_off` 之前）以 `gasgauge-info -s` 取得電量，
  `curl -sSL --max-time 20 --cacert ... "${REPORT_URL}&bat=${bat}"`；尚未替換 `REPLACE_*` 或取不到電量時只寫 log 不中斷。
  `REPORT_URL="REPLACE_WEB_APP_URL?action=report&key=REPLACE_CSV_TOKEN"`（repo 內永遠是 placeholder）。
  已重新產生 `kindle_jailbreak_work/kindle_deploy/update.sh`（填入實際 BOARD_URL 與 REPORT_URL）並在 Kindle 接上 USB（D:）時
  寫入 `D:\dashboard\update.sh`（舊版備份為 `update.sh.bak_v1`）。**Kindle 上舊迴圈程序仍在跑舊腳本，需在 KUAL 重新按一次
  Start Homework Board（start.sh 會先殺舊程序）才會開始回報電量。**

### 8.3 驗證與測試

- 單元測試：`renderer/tests/test_render_board.py`（重寫）＋新增 `renderer/tests/test_weather.py`，共 **89 項全部通過**（本機約 2.5 秒）。
  覆蓋：日期/任務/課表挑選、幾何（M=20/40）、LEFT_MARGIN/ROTATE 正規化、斷行/省略號（含非加性字型回歸）、
  氣象今日/明日切換與 3 種建議、缺天氣佔位、課表 5/7 節行高與不重疊必帶框、標題徽章動態位置、必帶框空/滿/2 行截斷、
  待辦 1/5/7/8/9/10/25 筆的列高/字型/溢位、邊界不重疊、長標題/備註/科目截斷、逾期/完成/一般列格式、
  進度條與統計、footer 狀態解析與 SVG 內容、橫式/直式輸出尺寸模式、旋轉方向像素對應、LEFT_MARGIN 白邊與可調、
  16:00 切換只影響左欄、週五 16:05 與週日同為下週一課表、狀態只影響 footer、同輸入決定性、CLI 參數/env/錯誤、weather 解析與 mock 抓取。
- 視覺檢查（`dist/*_preview.png`）：5 種天氣圖示、今日/明日徽章、三種建議膠囊、5/7 節課表、必帶框空/滿、7 節不重疊、
  5 筆含逾期/完成列、8 筆（列高 66）、9 筆（列高 59）、11 筆（8＋溢位列）、25 筆、M=20 與 M=40 皆正常；
  線上實際 PNG 已確認（使用者目前 6 筆皆逾期、今日預報「毛毛雨 13°–20°C、降雨 96%」、footer Sync 12/25 12:48 88%）。

### 8.4 v2 遇到的問題與解法

1. **Jinja 模板變數靜默空白**：`{{ m.cb_size }}` 等欄位名稱與 Python `TaskMetrics` 欄位（`checkbox_size`、`capsule_x`…）不一致，
   Jinja 未定義變數預設輸出空字串 → SVG `width=""` 導致待辦核取方塊、科目膠囊全部消失（文字仍在，所以只看圖會以為是繪圖 bug）。
   → 對齊模板與 dataclass 欄位名稱；測試加入 SVG 內容斷言；除錯時把 SVG 寫到 `dist/debug.svg` 檢查。
2. **Jinja `s.items` 與 Python dict 的 `.items` 方法衝突**：`_build_schedule_context` 的 `items` key 在模板用 `s.items.has_items`
   被解析成 `dict.items` 方法（不是 key）→ 必帶物品永遠走「無特別攜帶物品」分支，但 Python context 完全正確。
   → key 改名為 `items_box`（模板同步改 `s.items_box`）。**教訓：傳給 Jinja 的 dict 不要用 `items`/`keys`/`values`/`get` 當 key。**
3. **resvg-py 0.6.0 整合**：`svg_to_bytes(svg_string=..., font_files=[...], skip_system_fonts=True, background="#ffffff")` 回 PNG bytes；
   三個 OTF（Regular/Medium/Bold）一起載入後，模板 CSS `.bold/.medium/.regular`（font-weight 700/500/400）可正確選到對應字型；
   先確認回傳的 PNG 是 1024×758 再 `convert("L")`。
4. **沒有通用文字旋轉**：一度考慮 KPW1 裝 FBInk 疊印 footer，但 FBInk CLI 的 `FORCE_ROTA` 只支援 Kobo/sunxi，Kindle 無效 →
   才定案方案 A（雲端把 Sync/電量畫進圖片）。代價是每次電量/時間變動 PNG 就變 → 發佈改成 amend 單一 commit + force-push。
5. **GAS 回傳 redirect**：GAS Web App 回應是 302 轉到 `script.googleusercontent.com`，Kindle 的 `curl` 回報電量要用 `-L`（`-sSL`）；
   `json` 狀態讀取用 `curl -fsSL`。`REPORT_URL` 含 CSV_TOKEN，log 絕不印 URL，只印回應文字與電量。
6. **Windows 時間／路徑**：工作目錄曾在 `gas/` 等子目錄，Python 用相對路徑 `README.md` 會找不到 → 腳本改用絕對路徑；
   部署副本與 repo 版 `update.sh` 分開，repo 版保持 `REPLACE_*` placeholder，掃描 staged diff 確認未含任何真實 token（GAS `WEB_APP_URL`、`CSV_TOKEN`、`BOARD_PATH_TOKEN` 等）。
7. **`KINDLE_STATUS_JSON_PATH` 尚未有真實回報**：目前 GAS 的 88%／12:48 是端點測試時人工回報的；Kindle 換上新 `update.sh` 並重啟 KUAL 迴圈後第一次連網更新就會覆蓋為實際值。

### 8.5 目前狀態與下一步

- GitHub `main`：`1d85139`（v2 版面、workflow、GAS 端點、update.sh、測試、文件）；`board-assets`：單一 amend commit，線上 PNG 已是 v2。
- GAS：部署版本 3（同一 deploymentId，URL 不變）；report/status 端點已實測。
- Kindle：D:\dashboard\update.sh 已換成 v2 腳本（需在 KUAL 重新 Start/Stop 讓舊程序結束並載入新腳本）；之後每小時週期會回報電量。
- 可調參數：若要停用 Kindle 原生狀態列可把 GitHub Variable `BOARD_LEFT_MARGIN` 設 20；若支架方向相反把 `BOARD_ROTATE` 設 90；
  天氣地點用 `WEATHER_PLACE/LAT/LON`；實際 Kindle 若覺得左側留白 40px 太多，也可先改 `BOARD_LEFT_MARGIN=20` 測試。

### 8.6 上線後問題修正：按 Start 後沒有畫面／電量未回報（2026-12-25 下午）

上線後使用者在 Kindle 按 **Start Homework Board**：KUAL 退出但螢幕沒有出現看板。檢查 `D:\dashboard\update.log`、`last_download.bin`、`board_cur.png` 與線上 PNG 後確認：

- **圖片與下載都正常**：線上 raw PNG 41403 bytes、758×1024 L；Kindle `last_download.bin` 與 `board_cur.png` 和線上檔 **byte-for-byte 相同**。
  12:55:30 log 有 `更新畫面（內容變更）` 且 `eips -g` 成功，之後每輪都是 `看板內容未變更（md5 …），無需重繪`。
- **原因 1（沒有畫面）**：KUAL 關閉時會把畫面重繪回書庫；之後再按 Start，因為下載的 PNG 與 `board_cur.png` md5 相同，
  `process_download` 直接跳過 `eips` 重繪，所以看到的是書庫畫面而不是看板。舊版有 `eips` 疊印 Sync/Bat 至少會畫字，v2 移除疊印後問題才浮現。
  → 新增 `draw_board_image()`（統一 `eips -c` + `eips -g` 並把 rc 與輸出寫入 log）；`main()` 啟動時先等 `STARTUP_DRAW_DELAY=4` 秒
  （讓 KUAL 關閉重繪完成）再用 `eips` 顯示快取的 `board_cur.png`，成功後 `FORCE_FIRST_DRAW=0`（之後下載相同圖不再全刷）；
  若沒有快取或啟動顯示失敗，`FORCE_FIRST_DRAW=1` 讓首次成功下載強制繪製。
- **原因 2（電量未回報）**：log 顯示 `未設定 REPORT_URL（仍為預留值）`，但部署檔明明已替換成真實 URL。
  原因是 `report_battery()` 用 `REPORT_URL_PLACEHOLDER="REPLACE_WEB_APP_URL?action=report&key=REPLACE_CSV_TOKEN"` 做字串比對，
  而產生部署檔時的全域取代也把這個「預留值字面」一起換成真實 URL，導致 `REPORT_URL` 永遠等於 `REPORT_URL_PLACEHOLDER`。
  → 改成 `case "$REPORT_URL" in ""|*REPLACE_*) … ;; esac`（只檢查是否含 `REPLACE_`），部署檔中不再有第二份會被打包換掉的 URL；
  以假 curl／gasgauge 測試：真實 URL → log `已回報電量 76%…`、`REPLACE_*` → 略過。
- 已重新產生 `kindle_deploy/update.sh`（19038 bytes、LF）並覆寫 `D:\dashboard\update.sh`（備份 `update.sh.bak_v2`）。
  預期行為：拔掉 USB → KUAL Start → 約 4 秒後直接顯示快取看板（log `eips -g 顯示成功（啟動顯示快取）`）→ Wi-Fi 連線後
  （若 PNG 未變）略過重繪、呼叫 report 端點（log `已回報電量 XX%`）→ 下次 workflow 的 footer 會顯示實際電量與新 Sync 時間。

### 8.7 v2.1 版面微調與網頁介面改版（2026-12-25 下午，使用者實機確認畫面更新正常後）

使用者回饋「畫面更新沒有問題」並提出第二輪調整（含一則中途補充：「逾期」的氣泡用項目前的圖示表示即可）。已全部完成：

**看板 layout（`renderer/render_board.py`、`renderer/templates/board.svg.j2`）**

1. **標題改為「今日事」**：`select_schedule` 回傳 `今日事`／`明日事`／`下週一事`（16:00 切換與週末邏輯不變）；`_build_schedule_context` 預設標題 `今日事`。
2. **左欄字型放大一級（課表項目＋氣象，待辦不變）**：
   - 氣象：地區 16→18、時段徽章 14→16、描述 20→24、高低溫 44→48（最小 30，過寬自動縮）、體感 16→18、降雨標籤 13→15、降雨數值 24→28、建議膠囊 18→20；垂直位置跟著微調（desc_y 90、temp_y 146、feels_y 176、pop label/value y 12/40）。
   - 課表：標題 26→30、星期徽章 16→18、科目 24→28（基線 top+24）、節次數字 18→20、必帶標籤 16→18、內容 22→26（基線 650/680、標籤 618）、空狀態 20→24；7 節列高仍 34、最後一節 top 544、結束 572（距必帶框 592 仍有 20px）。
3. **列首狀態符號＋footer 圖例**：
   - 一般待辦＝空心方框（沿用），逾期＝實心黑方框，例行（DAILY，rank=2）＝空心愛心（`HEART_PATH` 曲線，以 `translate + scale(cb/28)` 等比例縮小、stroke 反向縮放維持視覺 3px），已完成＝灰底白勾方框（沿用）。
   - 依使用者補充，**移除逾期列的黑底「逾期」膠囊與 `[科目]` 前綴**：逾期列與一般列一樣顯示科目膠囊，只靠列首實心黑方框辨識。
   - footer 在 `Sync:` 前方加入向量圖例：`□待辦 ■逾期 ♡例行 ☑完成`（13px 向量符號＋15 Medium `#444` 文字；位置由 Sync 文字實際寬度往左推算：`legend_right = sync_start - 24`，確保不與左側 `Open-Meteo · Google Sheets` 重疊）。
4. 又一次踩到 **Jinja dict key 衝突**：footer 圖例原用 `legend.items`，在模板被解析成 `dict.items` 方法（`'builtin_function_or_method' object is not iterable`）→ 改名 `legend.entries`（如同先前 `s.items` → `s.items_box`）。**規則：傳入 Jinja 的 dict 永久避開 `items/keys/values/get/update/pop/clear` 等 key。**
5. 測試更新為 **93 項全部通過**：新增氣象/課表字型尺寸、新位置、符號狀態、逾期膠囊移除、footer 圖例位置與內容等測試；`dist/v21_preview.png`（M=40、雨、7 節＋2 行必帶物品）、`dist/v21_preview_m20_1601.png`（M=20、16:01 晴、明日事）視覺確認正常。

**網頁管理介面（`gas/Index.html`、`gas/Code.gs`，已部署 GAS 版本 4）**

1. **分頁獨立與命名**：底部兩個分頁改名為 **待辦事項** 與 **課表（今日事）**，topbar 標題隨分頁切換；切到課表頁會自動結束批次選取與編輯狀態。
2. **課表（今日事）＝週表格編輯（每週重複）**：保留原 `Schedule` 資料結構（weekday 1–5、periods、items），改以「週一～週五 × 第 1–7 節」表格呈現，每格一個科目輸入框（空白＝沒課），下方一列為每天必帶物品 textarea；今天欄位標示「・今天」；按「儲存整週課表」一次呼叫新後端 API `updateScheduleWeek(pin, rows)`（同一個 Lock 內更新 5 天，缺少的 weekday 自動新增），支援手機左右滑動。
3. **待辦事項**：
   - **編輯既有任務**：每列新增 ✎ 按鈕，展開行內編輯表單（今天／明天／每日例行膠囊、日期、科目、備註、任務內容），儲存呼叫新 API `updateTask(pin, id, payload)`（欄位驗證與 addTask 相同，done 不變）。
   - **批次操作**：列表上方「☑ 批次選取」進入選取模式（點列或左側方框選取，已選取列有外框），底部固定操作列提供「完成／取消完成／刪除／結束」（Promise.all 呼叫 toggleTask/deleteTask，刪除前確認）；批次模式隱藏同步列與單列編輯/刪除按鈕。
   - 保留原本樂觀 UI 勾選完成、單筆刪除、新增表單與「立即更新看板」按鈕。
4. **驗證**：`node --check` 通過（Index.html 內嵌 JS 與 Code.gs）；DOM id 無缺漏、無重複，前端呼叫的 API 與 Code.gs 函式完全對應；用 headless Chrome + 注入 mock `google.script.run` 截圖檢查四個狀態（待辦頁、週表格、批次模式、行內編輯），並自動化互動測試確認：
   - 修改週一第 1 節並儲存 → 呼叫 `updateScheduleWeek`，送出 5 天 rows，內容正確；
   - 行內編輯第一筆任務 → 呼叫 `updateTask`，payload `{date, category, task, note}` 正確；
   - 批次選取兩筆按「完成」→ 呼叫兩次 `toggleTask(id, true)`。
   - 已 `clasp push --force`、`clasp version`（版本 4）、`clasp update-deployment <原 id> -V 4`；抓取線上 Web App HTML 確認含新字串（待辦事項、課表（今日事）、批次選取、updateScheduleWeek、updateTask、儲存整週課表）。
5. 同時確認 **v2 電量回報修正生效**：GAS status 端點已由 Kindle 實際回報更新為 `{"ok":true,"battery":99,"syncedAtMs":1798176555392}`（先前 88% 為測試值）。

### 8.8 v2.2 每週行程（週一～週日、無節次）、21:00 切換、網頁每日行程卡片（2026-12-25 下午）

使用者進一步說明：小朋友是自學生，沒有固定節次的課表，而是每週固定的每日行程（例如週一鋼琴課、週二吉他課、晚上英文課），
因此改成「每週一到週日的固定行程、不需要節次」。經 AskUserQuestion 確認：

- 名稱：**每週行程／待辦事項**；看板左欄標題改「今日行程／明日行程／下週一行程」；網頁分頁「待辦事項」與「每週行程」。
- 待辦頁上方顯示所選日期的當天行程（唯讀提醒），下方才是待辦事項。
- 每天多行文字（每行一項）＋保留必帶物品欄。
- 切換時間：原 16:00，使用者在實作途中補充改為 **21:00 後切換為「明日」**（氣象與行程同步 21:00 切換）。

**看板（`renderer/`）**

- `select_schedule`：`<21:00` → `今日行程`＋今天 weekday；`>=21:00` → `明日行程`＋明天 weekday；週日 >=21:00 → `下週一行程`＋週一。
  週六、週日都有行程（週五 21:00 後顯示週六、週六 21:00 後顯示週日）。`WEEKDAY_NAMES` 擴充 1..7（週一～週日）。
- `weather.select_weather_panel`：`SWITCH_HOUR=21`，`<21:00` 今日預報、`>=21:00` 明日預報（與行程同步）。
- 行程資料：`Schedule` 分頁沿用既有 `weekday, periods, items` 欄位；`periods` 現在存放**當日行程文字（每行一項）**，`items` 為必帶物品。
  解析函式 `parse_schedule_csv` 接受 weekday 1..7；新增 `split_daily_plan()` 以換行切割、去空白行、壓縮行內空白。
- 左下行程區（不再有節次數字徽章）：標題 30 Bold＋星期徽章（週一～週日）；每項為黑色圓點（cx=lx+8, r=4）＋文字 28 Medium（text_x=lx+24）。
  依項數自動縮小字型與列高：1–4 項 28px/46、5 項 26px/42、6 項 24px/38、7 項 22px/34；
  超過 7 項只顯示前 6 項＋第 7 列灰字 `...尚有 N 項`（N = 總數-6）。無行程顯示「無行程安排」。
  必帶物品框維持不變（`#1A1A1A` 底、標籤 18、內容 26 Bold、最多 2 行、空為虛線框）。
- `renderer/tests/fixtures/schedule_sample.csv` 改為 7 天、多行行程範例；單元測試更新為 **96 項全部通過**
  （含 21:00 邊界、週五/週六/週日晚間切換、7 天解析、行程自適應字級/溢位/截斷/星期徽章等）。
  視覺預覽：`dist/v22_preview.png`（2 項行程）、`dist/v22_many_preview.png`（10 項→6＋`...尚有 4 項`）。

**GAS 後端（`gas/Code.gs`、`gas/Setup.gs`）**

- `readSchedule_` 回傳 weekday 1..7；`codeSheetToCsv_` Schedule 保留 1..7；`updateSchedule` 與 `updateScheduleWeek` 接受 1..7；
  `updateScheduleWeek` 缺少的列（例如第一次儲存的週六、週日）自動新增。
- `Setup.gs` 新環境預設補齊 weekday 1..7、資料驗證 1..7；`periods` 欄自動換行註解更新為每日行程。
- 已部署 GAS 版本 5（原 deploymentId、URL 不變）；抓取線上 HTML 確認包含「每週行程」、`day-plan`、`day-plan-input`、
  「儲存整週行程」、`tab-sync`，且舊 `sync-bar` 已移除。

**網頁介面（`gas/Index.html`）**

- **底部分頁列**：`待辦事項`、`每週行程`、最右側深色 **⟳ 立即更新看板** 按鈕（原待辦頁的 sync-bar 卡片移除）；
  按鈕文字顯示「更新中…／冷卻中 N 秒／立即更新看板」，冷卻狀態與上次更新時間改放 title tooltip。
- **待辦事項頁**：新增 `#day-plan` 卡片（在新增表單下方、清單上方）：
  標題依所選日期顯示「今日行程／明日行程／當日行程（週X）」＋日期，列出該 weekday 的行程項目與必帶物品（唯讀）；
  切換今天／明天／每日例行膠囊或日期欄位、或儲存每週行程後都會更新。原本的編輯、批次選取、新增、完成、刪除全部保留。
- **每週行程頁**：改為週一～週日七天的直向表單（無節次），每天兩個 textarea：「行程（每行一項）」與「必帶物品」；
  今天那列有「今天」標籤；按「儲存整週行程」一次送出 7 天 rows（`periods` 以 `\n` 連接各行）呼叫 `updateScheduleWeek`。
- **驗證**：`node --check` 通過（Index.html 內嵌 JS、Code.gs、Setup.gs）；DOM id 與 API 名稱一致；
  headless Chrome + mock 後端截圖（`dist/ui_v22_tasks.png` 待辦頁含今日行程卡片＋右側更新按鈕、`dist/ui_v22_schedule.png` 七天行程頁）
  與互動測試：儲存整週行程 → `updateScheduleWeek` 7 rows、週一 `periods="鋼琴課\n英文會話"`；切換明天 → 行程卡片變「明日行程（週六）12/26 (六) 家族活動、圖書館」；
  按更新按鈕 → `triggerBoardRender` 1 次、按鈕變「冷卻中 30 秒」disabled。

**上線驗證**

- `main` 已推送 `1d8bcae`；workflow run `51745892593` 成功（21 秒）：render log `schedule=今日行程 | weather=今日 rain | sync=Sync: 12/25 14:31 battery=99%`，
  `board-assets` 維持單一 amend commit；線上 PNG HTTP 200、43,121 bytes、758×1024 L。
- 目前線上圖左欄顯示「今日行程 週五 / 無行程安排 / 無特別攜帶物品」（因為使用者尚未在網頁填每週行程；填好後儲存並按立即更新看板即可看到行程列表）。
- 線上實際回報電量已更新為 99%（sync 14:31），確認 update.sh 的 `REPORT_URL` 修正與 GAS status 串接正常。

### 8.9 v2.4 DayPilot 整合、控制網頁改版與新看板版面（2026-12-25 深夜）

使用者提供 `Kindle_calendar1/`（另一位作者在 v2.2 上新增的 `gas/DayPilotSync.gs`、`tests/daypilot_sync_test.js`、Setup/Code 選單）與 `KEY.txt`（內含 `DAY_PILOT_SA_KEY` 服務帳戶 JSON 與 `DAY_PILOT_UID`），要求：
1. 行程完全以 DayPilot 為主，整合進主專案並部署到 GAS；
2. 行程以 DayPilot 為主並更新控制網頁；
3. 看板排版改成附圖的新樣子（過程中經 AskUserQuestion 與多次回饋確認：左欄下方「待辦事項」精簡任務列＋進度；右欄上方「今日行程」＋星期徽章＋DayPilot 行程清單；必帶物品框移到右下；標題與內容對應正確）。

**DayPilot 資料源實測（KEY.txt）**
- 用 `KEY.txt` 的服務帳戶 JWT（RS256，Node crypto 簽章）換 access token → HTTP 200。
- GET `projects/daypilot-608e2/databases/(default)/documents/users/{UID}/save/main` → HTTP 200，`fields.data.stringValue` 約 48,815 bytes JSON，含 `weeklyMissions`（週一 11 筆、週二 10、週三 9、週四 10、週五 8、週六 9、週日 6）、`completedLog`、`unableLog`、`projects` 等。
- 用 `dpBuildDesired_` 實際轉換得到：每日有時間行程 週一 7、週二 6、週三 5、週四 3、週五 4、週六 5、週日 2；本週 `dp_` 任務 32 筆；今日（12/25）行程 `10:00 每次2個影片/單字50個`、`13:00 國文1課/文史1/文言文2/翰林影片`、`17:00 練吉他`、`17:20 練鋼琴`。`items` 維持手動不被覆寫。
- 未帶 token 的 Firestore 請求回 403，確認必須有憑證；`KEY.txt` 已加入 `.gitignore`（`/KEY.txt`），絕不可提交。

**GAS 整合（部署版本 6）**
- 主專案 `gas/` 加入 `DayPilotSync.gs`（另一位作者完整程式）與 `tests/daypilot_sync_test.js`，合併 `Code.gs`（屬性說明）與 `Setup.gs`（選單：⟳ 立即同步 DayPilot 行程／③ 安裝 DayPilot 每 15 分鐘同步／✕ 移除；`setupAll()` 自動安裝同步觸發器）。
- `Code.gs` 新增 `updateScheduleItemsWeek(pin, rows)`：只更新 `Schedule.items`（必帶物品），weekday 1～7，缺少的列且 items 非空時自動新增（periods 留空），**完全不動 DayPilot 同步的 `Schedule.periods`**；供網頁「每週行程」頁使用。
- 測試 `tests/daypilot_sync_test.js` 新增 `testUpdateScheduleItemsWeek`，全部 **8 項 PASS**。
- `clasp push --force`、版本 6、更新原 deployment；線上 HTML 已確認包含「DayPilot 自動同步」「儲存整週必帶物品」「updateScheduleItemsWeek」「day-schedule-readonly」。
- **尚待使用者手動做的事（已由後續部署完成，見下）**：在 Apps Script 專案設定→指令碼屬性貼上 `DAY_PILOT_SA_KEY`（KEY.txt 第 2～14 行的 JSON）與 `DAY_PILOT_UID`（最後一行值）→ 重新整理試算表（即回到試算表分頁按 F5，讓「看板管理」自訂選單重新載入）→ 看板管理 →「⟳ 立即同步 DayPilot 行程」（第一次授權 UrlFetchApp）→「③ 安裝 DayPilot 每 15 分鐘同步」。

**GAS 部署版本 7～10 與實際同步驗證（2026-12-25 23:05–23:20）**
- 使用者表示已在指令碼屬性加上兩個 DayPilot 值，但 `action=daypilot_status` 回報 `has_sa_key:false`、`has_uid:false`（屬性不在部署中的同一個指令碼／或名稱不符）。因此 `Code.gs` 加入 `doGet` 診斷端點 `action=daypilot_status`（只回報是否存在／格式有效／專案 ID／trigger 數／last_error，**不回傳秘密內容**）與 `action=daypilot_sync`（部署版本 7）。
- 版本 8 暫時加入 `doPost` 一次性設定端點 `daypilot_configure`（需 `CSV_TOKEN`，從 `KEY.txt` 本機讀取後 POST，金鑰只寫入 ScriptProperties、不進原始碼與 log）；**成功寫入 `DAY_PILOT_SA_KEY`（2369 字元）、`DAY_PILOT_UID`（28 字元），`project_id=daypilot-608e2`**。
- 接著安裝每 15 分鐘 `syncDayPilot` 觸發器（版本 9 暫時擴充設定端點；trigger_count=1）。之後**完全移除 `doPost` 臨時端點**並部署版本 10（最終線上版本）；驗證 POST 已不再回傳設定 JSON、Web App HTML 仍含 DayPilot 唯讀行程與「儲存整週必帶物品」。
- `action=daypilot_status` 最終回傳：`has_sa_key:true, sa_key_valid:true, sa_key_length:2369, sa_project_id:"daypilot-608e2", has_uid:true, uid_length:28, has_email:false, sync_trigger_count:1, last_sync_at:"2026-12-25T23:13:03", last_error:""`。
- 第一次 `action=daypilot_sync` 回傳：`{"ok":true,"today":"2026-12-25","weekday":5,"tasks":32,"inserted":32,"updated":0,"cleared":0,"scheduleUpdated":7}`；再次執行 idempotent：`tasks:32, inserted:0, updated:0, cleared:0, scheduleUpdated:0`。
- 線上 CSV 驗證：`Schedule` 7 天皆為 DayPilot `HH:mm 任務名稱`（週一 7 項、週二 6、週三 5、週四 3、週五 4、週六 5、週日 2；items 保留原值「吉他」「電池、無人機」）；`Tasks` 有 32 列 `dp_` 任務＋4 列手動任務（手動列未被覆寫）。
- 重新 dispatch workflow（run `51805561830`，success，`main@40e61d9`）；線上 `board.png` HTTP 200、42,742 bytes、758×1024 L。實際預覽：標題「明日行程 週六」（23:15 已過 21:00 切換），右欄 5 項（09:00 貓貓班、12:00 貓貓班(作業小考思考題紙本)、13:30 yay、17:00 練吉他、17:20 練鋼琴），左欄待辦 0/4（今日週五 4 筆未完成），必帶物品虛線框「無特別攜帶物品」，footer Sync 12/25 22:01、電池 98%。
- 「重新整理試算表」的意義：回到 Google 試算表分頁按瀏覽器重新整理（F5），讓綁定的 Apps Script 重新執行 `onOpen`、自訂選單「看板管理」載入最新項目；不是 GAS 的 API 呼叫。目前已由部署直接設定好屬性與觸發器，使用者不需再做此步驟（若之後要在試算表選單手動操作才需要 F5）。
- 文件更新：README DayPilot 設定步驟（重新整理說明、狀態驗證）、Web App 端點新增 `daypilot_status`／`daypilot_sync`；PROJECT_SUMMARY 補本節。

**控制網頁（`gas/Index.html`）**
- 分頁維持「待辦事項」與「每週行程」；底部分頁列最右側深色「⟳ 立即更新看板」按鈕（v2.2 已改，冷卻時顯示秒數）。
- 待辦事項頁上方「當日行程」卡片會顯示 DayPilot 同步的 `HH:mm 任務名稱` 與必帶物品；`dp_` 任務也會出現在待辦清單（修改將於下次同步被覆寫）。
- 每週行程頁改為 **DayPilot 行程唯讀＋必帶物品可編輯**：每天顯示「行程（DayPilot 自動同步，唯讀）」灰色虛線框清單（無行程顯示「尚無行程（等待 DayPilot 同步）」）與「必帶物品（可編輯）」textarea；按鈕改為「儲存整週必帶物品」，呼叫 `updateScheduleItemsWeek`（只送 weekday/items），成功後更新本地 items 並重繪當日行程卡片。
- 用 headless Chrome + mock 後端截圖與互動測試：週表格已無 `textarea.day-plan-input`、有 7 個 `.day-schedule-readonly`；修改週五必帶物品儲存 → `updateScheduleItemsWeek` 收到 7 筆 rows、`wd5={weekday:5,items:"吉他、鉛筆盒、水壺"}`、不含 periods；切回待辦頁「當日行程（週五）」同步顯示新 items 與 DayPilot 行程。

**看板版面 v2.4（`renderer/render_board.py`、`renderer/templates/board.svg.j2`）**
- 經過三輪調整（v2.3 初版→標題互換版→最終內容依標題正確配置）：
  - **左欄上方**：日期 `YYYY/MM/DD`（44 Bold）＋`(五)`（30 Bold）移到最上方；氣象區整體下移（地區 122、圖示 140、描述 162、高低溫 218、體感 246、降雨/膠囊 278），左欄分隔虛線 y=344。
  - **左欄下方「待辦事項」**（30 Bold，y=380）：標題右側 `已完成 X / Y` 16 Bold（基線 366）＋進度條 160×10（y=372）；任務列從 y=394 開始、寬 lw（328@M40）。
    改為**精簡列**：基準列高 48px（任務 22 Bold、核取方塊 22、科目膠囊 44×24 字 13、備註 13 Medium 右對齊、符號/打勾/愛心依 22px 縮放）；
    依筆數列高：1–5 筆 56、6 筆 50、7 筆 43、8 筆 38、9 筆 34、>9 筆 32（顯示 8 筆＋第 9 列 `...尚有 N 項未顯示`），字型與元件等比例縮小（下限任務 18、備註 12、膠囊 11）。長文字以「…」截斷。1–5 筆常用狀態字級 22。
  - **右欄上方「今日行程」**（`今日行程／明日行程／下週一行程`，21:00 前今日、21:00 起明日、週日 21:00 後「下週一行程」）30 Bold y=64＋星期徽章（1..7，18 Bold，x 依標題寬度動態、y=42）。
    行程清單在 y 96–578、寬 rw 的寬敞區域：空心圓項目符號（半徑隨字級 4.5–5.8）＋文字，自動選最大字級 36→18px 使內容放入（可折 2 行、完整顯示不截斷），超過 7 項顯示前 6 項＋灰字 `...尚有 N 項`；無行程「無行程安排」26 Medium。
    用真實 DayPilot 資料驗證：週一 7 項（含 `15:00 貓貓班(作業小考思考題紙本)`、`20:00 歷史/地理/公民 課本習作/自修/影片`）以 36px 完整顯示（2 項自動折 2 行）；週五 4 項同樣完整。
  - **右欄下方必帶物品框**（x=rx、y=592、寬 rw=560/548、高 96）：非空 `#1A1A1A` 底＋必帶物品提醒 18＋白 26 Bold 最多 2 行；空為虛線框「無特別攜帶物品」24 Medium。
  - 底部狀態列（來源文字、圖例、Sync、電池）不變；`任務列起點 TASKS_TOP=394`、寬度改 lw，超過 9 筆溢位列 y=394+8×32=650。
  - 測試更新為 **97 項 Python 全部通過**（含新精簡列尺寸/縮放、列高表、右欄議程字級與換行、真實長行程不截斷、標題/徽章位置、21:00 切換只影響左上天氣與右欄、必有物品框位置等）。
  - 預覽：`dist/v24_final_monday.png`（M=40、DayPilot 週一 7 項、5 筆任務）、`dist/v24_final_friday_m20.png`（M=20、週五 4 項）。

### 8.10 v2.4.1 行程完成狀態灰階、取消項目圓點、續行對齊時間（2026-12-25 深夜）

使用者要求：
1. 檢查行程是否有「完成／未完成」狀態，若有要加進顯示，已完成項目以灰階區分未完成全黑；
2. 取消行程項目最前方的圓點；
3. 行程項目第二排（長文字換行）要縮排對齊到時間之後。

**狀態來源與資料格式**
- DayPilot 的 `dpBuildDesired_()` 原本就為每個任務（包含有 `scheduledTime` 的行程任務）計算 `done`（週期任務看本週 `completedLog`、單次任務看 `isCompleted`），只是 `Schedule.periods` 行文字沒帶狀態。
- `DayPilotSync.gs` 新增 `DP_DONE_PREFIX_ = '✓ '`：產生行程文字時已完成項目改為 `✓ HH:mm 任務名稱`，未完成維持 `HH:mm 任務名稱`；時間排序仍用獨立 `time` 欄不受影響。`tests/daypilot_sync_test.js` 更新期望值（`✓ 07:30 已完成的週期`），8 項測試全數 PASS。
- 部署版本 11 後執行 `action=daypilot_sync`，線上 `Schedule.periods` 已寫入標記：週一～週四所有行程皆有 `✓ `（對應 Tasks 已完成 7/6/5/3 筆），週五～週日未完成無標記（`scheduleUpdated=4`）。

**看板渲染（`renderer/render_board.py`、`renderer/templates/board.svg.j2`）**
- 新增 `AgendaItem(text, done)` 與 `parse_agenda_line()`／`parse_agenda_items()`：解析行程文字時把開頭 `✓ `、`✔ ` 或 `[完成] ` 視為已完成並從顯示文字移除。
- `_plan_agenda()` 接受 `AgendaItem` 清單：列 `done` 為 True 時使用 `AGENDA_DONE_FILL = "#777777"`，未完成 `#000000`，溢位列維持 `#555555`；模板改為逐行 `line.x`、`row.fill`。
- 取消圓點：刪除 `AGENDA_TEXT_OFFSET` 與模板 `<circle>`，文字 x 直接等於 `rx`，可用寬度改為 `rw - 4`。
- 續行對齊：新增 `_wrap_agenda_item()`；以 `^(\d{1,2}:\d{2})[ \t]+(.+)$` 取出 `HH:mm ` 前綴，續行 x 位移 `font.getlength("HH:mm ")`，並以扣除前綴寬度後的 `body_w` 斷行（最多 2 行、超長加「…」）；無時間前綴的項目不縮排。
- 測試更新／新增：`test_render_board.py` 共 **99 項全部通過**，包含取消圓點、`✓` 解析與灰／黑 fill、續行 x 對齊時間後方、右緣不超出、既有所 overflow／21:00／徽章／必帶物品測試。
- 以線上 DayPilot 資料產預覽驗證：
  - 週六（`dist/v241_live_sat_preview.png`，23:30 切「明日行程」）：5 項無圓點，`12:00 貓貓班(作業小考思考題紙本)` 折 2 行且第二行 `本)` 對齊「貓貓班」起點，全黑（皆未完成）。
  - 週一（`dist/v241_live_mon_preview.png`，`--now 2026-12-21T09:00`）：7 項全部已完成為灰色，較長的兩項折行後第二行對齊時間後方。

**控制網頁（`gas/Index.html`）**
- CSS 移除 `.day-plan-list li::before` 圓點與左內距；`li` 改為 flex：`.agenda-time`（時間 + 空白，不換行）＋`.agenda-text`（可換行，續行自動對齊文字欄起點）；`li.done` 顏色 `#777777`（週行程唯讀框同樣套用）。
- JS 新增 `parseAgendaLine()`（去除 `✓ `／`✔ `／`[完成] ` 並拆出 `HH:mm` 前綴）與 `fillAgendaList(ul, lines)`，待辦頁「當日行程」卡片與「每週行程」唯讀清單都改用它；抽出 `<script>` 以 `node --check` 驗證語法 OK。

**部署／文件**
- `clasp push --force` → 版本 11 → 更新原 deployment；線上 HTML 確認含新 `parseAgendaLine`／`agenda-time` 程式。
- README 更新 Schedule CSV、網頁介面、DayPilot 規則表與 v2.4 版面說明；commit 後 push 並重新 dispatch workflow 更新線上 `board.png`。

### 8.11 v2.4.2 行程前小方框（☐／🗹）、待辦列首改小圓點、圖例精簡為兩種（2026-12-25 深夜）

使用者要求：
1. DayPilot 行程項目前：未完成顯示小方框（☐）、完成顯示小方框中間帶勾（🗹）；
2. 待辦事項列首的小方框改成小圓點；
3. 下方圖例只需要「待辦」與「完成」兩種。

**看板渲染（`renderer/render_board.py`、`renderer/templates/board.svg.j2`）**
- 行程清單：新增 `_agenda_marker_metrics(font_size)`（字級 36→小方框 23px、間距 11、圓角 3、框線 2.3；依字級等比縮到 18→12px），`_plan_agenda()` 逐字級計算 marker→文字起點 `text_x = rx + marker_size + marker_gap` 與扣除 marker 後的換行寬度；每列記錄 `marker_y`、`marker_color`、`done`。模板於每列畫小方框：
  - 未完成：白底、黑框（`#000000`）空心方框；文字全黑。
  - 已完成：白底、灰框（`#777777`）＋灰勾；文字灰階 `#777777`。
  - 溢位列 `...尚有 N 項` 不畫方框；續行縮排仍以 `text_x + font.getlength("HH:mm ")` 對齊任務文字起點。
- 待辦事項列首：`TaskMetrics` 新增 `dot_cx`、`dot_r`（直徑約 14px@22）、`done_dot_r`（約 16px）；把所有列首方框改為圓點：
  - 待辦：空心圓（白底黑框）；逾期：實心黑圓；例行：空心愛心（沿用）；完成：灰底白勾圓（沿用灰 `#555555`）。
- 底部圖例：`spec` 由 4 項縮為 `[("todo","待辦"), ("done","完成")]`；模板以圓形畫「待辦」空心小圓點與「完成」灰底白勾小圓點（`todo_r=4.4`、`done_r=5.5`），移除逾期／例行圖例。
- 測試更新 `test_render_board.py`：新增／調整行程小方框尺寸、未完成黑框 vs 完成灰框帶勾、待辦列首圓點、圖例只兩項且不再出現「逾期」「例行」等斷言；**99 項 Python 全部通過**。
- 預覽驗證：
  - 週六（`dist/v242_live_sat_preview.png`）：5 項前皆為空心黑方框、第二行 `紙本)` 對齊「貓貓班」。
  - 週一（`dist/v242_live_mon_preview.png`）：7 項已完成皆灰色文字＋灰框勾；待辦列首為灰底白勾小圓點。
  - fixture（`dist/v242_fixture_preview.png`）：待辦空心圓、逾期實心黑圓、例行愛心、完成灰勾圓；右下圖例只剩 `○待辦 ◉完成`。

**部署／文件**
- 僅渲染器與模板變更（GAS 無變更）；更新 README 版面說明並 commit／push，重新 dispatch workflow 產圖。

### 8.12 v2.4.3 行程間距採版本 2（放寬＋細虛線）、必帶物品框下移 30% 框高（2026-12-25 深夜）

使用者回饋「每日行程項目看起來有點擁擠」，要求提供版本比較後選定 **版本 2**，並將必帶物品框再往下移動框高的 30%。

**候選版本（CLI `--agenda-style`）**
- `renderer/render_board.py` 新增 `AGENDA_STYLES` 與 `normalize_agenda_style()`、`BOARD_AGENDA_STYLE`／`--agenda-style`：
  - `current`：原本行高係數 1.16、項目間距 0.22、無虛線。
  - `loose`：行高係數 1.22、間距 0.40、無虛線。
  - `loose-dashed`（**現為預設**）：同 `loose`，每個行程項目之間畫細虛線 `#AAAAAA`、1.2px、`4 4`（虛線 y 落在項目間距中央；最後一項／溢位列下方不畫線）。
- 以真實 DayPilot 資料產出三種版本週一（7 項）與週六（5 項）預覽供比較：`dist/agenda_versions/mon_*_preview.png`、`sat_*_preview.png`；使用者選定版本 2。
- 測試：`test_agenda_style_loose_and_dashed_options` 驗證預設 `loose-dashed`、放寬後基線間距變大、虛線位置在項目之間且最後一項無線、SVG 虛線屬性數量；`normalize_agenda_style()` 預設回傳 `loose-dashed`。

**必帶物品框縮高與下移**
- 高度由 96px 降為 **77px**（80%，96×0.8=76.8→77）。
- 位置由 y=592 再下移 `ITEMS_BOX_SHIFT_DOWN = 23`（round(77×30%)=23）→ **y=615–692**，距 footer 線（712）20px。
- 內部文字位置：單行 `label_y=636`、`line_y=665`、空框 `empty_y=661`；兩行時改用 `ITEMS_FONT_TWO_LINES=22`、`label_y=635`、`line_ys=[662,684]` 以確保不碰框底（`ITEMS_BOX_H`、`ITEMS_BOX_SHIFT_DOWN` 測試已更新）。
- 最終預覽：`dist/agenda_versions/final_mon_preview.png`（週一 7 項、放寬＋虛線、全部已完成灰階）、`final_sat_preview.png`（週六 5 項）、`final_long_items_preview.png`（長必帶物品兩行縮字檢查）。
- 測試 **100 項 Python 全部通過**；更新 README 版面說明，commit／push 並重新 dispatch workflow 更新線上 `board.png`（GAS 無變更）。

### 8.13 v2.4.4 右欄標題放大 2 級、待辦完成度移除、行程完成度移到右欄標題後方（2026-12-26 凌晨）

使用者要求：
1. 放大「今日行程」字型大小 2 級；
2. 取消「待辦事項」後面的完成度；
3. 在「今日行程」後方加入今日行程的完成度。

**看板渲染（`renderer/render_board.py`、`renderer/templates/board.svg.j2`）**
- 新增 `TASKS_TITLE_FONT = 30`；`SCHED_TITLE_FONT` 由 30 改為 **34**（放大 2 級＝+4px，仿先前「放大一級」的級距）；`_build_schedule_context` 同時輸出 `title_font=34` 與 `left_title_font=30`，模板左欄改用 `s.left_title_font`，因此只有右欄「今日行程／明日行程／下週一行程」變大，左欄「待辦事項」維持 30。星期徽章 x 依新標題寬度重算（margin 20 今日行程：434+4×34+12=582）。
- 移除左欄待辦完成度：模板刪掉待辦標題右側的 `已完成 {{ t.done }} / {{ t.total }}` 文字、160×10 進度條外框與填色；`_build_tasks_context` 仍保留內部統計欄位供測試/其他用途，但不再繪出。任務列位置不變（y394 起）。
- 右欄新增行程完成度（`SCHED_PROGRESS_TEXT_FONT=16`、`SCHED_PROGRESS_TEXT_Y=50`、`SCHED_PROGRESS_BAR_Y=56`、`SCHED_PROGRESS_BAR_W=160`、`SCHED_PROGRESS_BAR_H=10`）：
  - 由 `parse_agenda_items()` 的 `AgendaItem.done` 計算 `progress_done` / `progress_total`（所有行程項目，含溢位收合者）；`progress_fill_w = round(160 × done / total)`（total=0 時 0）、圓角 `min(5, fill_w/2)`。
  - 模板於右欄標題列右對齊 `rr`：`已完成 X / Y` 16 Bold（fill `#222222`，基線 y=50）＋進度條外框（x=rr-160、y=56、160×10、rx=5、白底黑框 2px）＋黑色填色（>0 才畫）。垂直位置與舊左欄完成度相對標題基線的關係一致；與徽章/標題不重疊（例如 margin40 badge 結束 ~650、進度條起點 834）。
- 測試更新／新增：`test_right_title_and_badge_x_follow_title_width`（34px、badge x 582、SVG 字串）、`test_schedule_fonts_enlarged_one_level`（右標題 34、左標題 30）、`test_overdue_and_done_rows_formatting`（左欄不再有 已完成 1/3、右欄無行程顯示 0/0）、新增 `test_schedule_progress_after_title_and_tasks_progress_removed`（2/4 → 填色 80、SVG 文字/座標/填色條、空行程 0/0）；**101 項 Python 全部通過**。
- 預覽：`dist/agenda_versions/final2_mon_preview.png`（週一 7/7 全滿）、`final2_sat_preview.png`（週六 0/5 空條）、`final2_mixed_preview.png`（混合 4/7 半滿，確認進度條填色與灰/黑勾選對應）。
- 更新 README 版面說明，commit／push 並重新 dispatch workflow 更新線上 `board.png`（GAS 無變更）。

### 8.14 v2.4.5 待辦頁移除當日行程卡片、必帶物品框移到左欄底部、Kindle 更新改每 30 分鐘且夜間不更新（2026-12-26 早上）

使用者要求：
1. 先前把「今日行程」加到「待辦事項」頁顯示，現在不需要了；
2. 「攜帶物品」清單（必帶物品框）改到左欄「待辦事項」最底下；
3. Kindle 更新頻率由每小時一次改為每半小時一次，晚上 23:00 之後到隔天 05:00 不更新。

**控制網頁（`gas/Index.html`，GAS 版本 12）**
- 移除「待辦事項」分頁上方的 `#day-plan` 當日行程卡片：刪除 HTML 區塊、`els.dayPlan`、`renderDayPlan()`、`selectedPlanDate()` 及所有呼叫（`loadBoardData`、`setQuick`、日期 change、儲存必帶物品、`switchTab`）；保留 `weekdayNumberFromYMD`／`scheduleByWeekday`／`splitPlanLines`／`fillAgendaList` 給「每週行程」唯讀清單使用。
- 刪除只用於卡片的 CSS（`.day-plan`、`.day-plan-head/title/date/items` 等），保留 `.day-plan-list`、`.day-plan-empty` 與 `li.done` 灰階樣式給週行程頁。`node --check` 語法 OK；`clasp push` → 版本 12 → 更新 deployment。

**看板版面（`renderer/render_board.py`、`renderer/templates/board.svg.j2`）**
- **必帶物品框移到左欄最底下**：在 `_build_schedule_context` 的 `items_box` 改 `box_x=self.lx`、`box_w=self.lw`（M40：x64、寬328；M20：x44、寬336），y 維持 615–692、高 77；文字換行寬度改 `lw - 38`。右欄下方（原 x=rx、y615–692）留白。
- **待辦列可容納高度縮小**：`TASKS_BOTTOM = ITEMS_BOX_TOP - 10 = 605`（原 700），可用高度 394–605 = 211px，確保與左欄物品框（y615）留 10px。
- **列高表改為配合 211px**：1–3 筆 56px、4 筆 52、5 筆 42、6 筆 35、7 筆 30、8 筆 26（全部顯示）；>8 筆列高 26 顯示前 7 筆＋第 8 列溢位提示（`VISIBLE_ROWS_MANY=7`；原 >9 筆顯示 8 筆）。`build_metrics` 同步修正極小列高：`task_x = max(round(80*scale), cap_x+cap_w+4)` 避免任務文字與最小寬度 34px 科目膠囊重疊；`sep_y` 依列高調整（<28 → row_h-2、28–31 → row_h-4、32–47 → row_h-6、≥48 → row_h-8），避免 26px 列的分隔虛線壓到膠囊。
- 預覽：`dist/agenda_versions/v245_sat_preview.png`（9 筆待辦 → 7 筆＋`...尚有 2 項未顯示`、左欄底部虛線必帶框）、`v245_fixture_preview.png`（11 筆 → 7＋4、左欄底部黑底必帶框）、`v245_mon_preview.png`（8 筆全顯示、灰階完成）。視覺確認列高 26px 仍可讀、任務列不重疊物品框。
- 測試更新：列高表、7+溢位、TASKS_BOTTOM、物品框 x/w、長字寬度改 lw-38、21:00 切換改比對左欄待辦區域不變而物品框/右欄變、空白畫面裁切範圍；**101 項 Python 全部通過**。

**更新頻率（`.github/workflows/kindle-board.yml`、`kindle/update.sh`、裝置 `D:\dashboard\update.sh`）**
- GitHub Actions cron 改為 `0,30 21-23 * * *` 與 `0,30 0-14 * * *`：台灣時間 **05:00、05:30、…、22:30 每 30 分鐘**產圖，UTC 15:00–20:59 無排程 → 台灣 **23:00–04:59 不產圖**（原為 06:00 及 15:45–21:45 每小時）。
- `kindle/update.sh` 的 `compute_sleep_seconds()` 重寫：**05:00–22:59** 每 30 分鐘一次且喚醒時間對齊 **:10／:40**（下一個 :10 或 :40，22:40 之後直接睡到隔日 05:10）；**23:00–04:59** 不更新、睡到隔日 **05:10**（讓 05:00 的雲端產圖先完成，也避開 raw 5 分鐘快取）；最短睡眠 60s。以 14 個時間點（04:59、05:00、05:10、05:40、21:30、22:39、22:40、22:59、23:00、00:00 等）離線驗證秒數正確，`sh -n` 語法 OK。
- 已把新的 `compute_sleep_seconds()` 套用到本機部署副本 `kindle_jailbreak_work/kindle_deploy/update.sh` 與 Kindle 掛載磁碟 `D:\dashboard\update.sh`（保留原 BOARD_URL／REPORT_URL；備份 `update.sh.bak_v3`）。**Kindle 上的舊迴圈程序仍在記憶體中，需在 KUAL 重新按 Start Homework Board 才會載入新腳本**。
- 網頁「立即更新看板」按鈕 tooltip 同步改為「每 30 分鐘自動更新，05:00–22:30；23:00–05:00 不更新」。
- README 更新流程圖、網頁介面、cron 說明、版面規格（列高表／物品框位置）與 Kindle 休眠時段表。

### 8.15 v2.4.6 DayPilot「準備物品」prepareItems → Schedule.items 必帶物品＋雨傘規則（2026-12-26 上午）

夥伴提供 DayPilot 新增欄位規格：每張任務卡新增 `prepareItems`（字串陣列，已正規化 trim、去重、每項最多 30 字、最多 12 項；專案會帶到每週實例任務上）。要求把 DayPilot 當天任務的準備物品彙整成 `Schedule.items`（必帶物品），並依 Open-Meteo 降雨機率自動加「雨傘」；DayPilot 成為唯一來源，不再手寫固定物品。

**檢查過程**
- 最初檢查雲端存檔（`users/{uid}/save/main`）時還沒有 `prepareItems`（74 個頂層欄位與 23 個任務欄位都和舊存檔相同，整份存檔搜尋不到「必帶／攜帶／物品」）；確認 Firestore 只有 `save/main` 一份文件、沒有其他子集合。
- 檢查時用暫時的 `daypilot_raw`／`daypilot_probe` 端點（需 CSV_TOKEN）讀取，之後已完全移除並部署乾淨版本（v16）；使用者期間刪除 `KEY.txt` 不影響，因服務帳戶金鑰／UID 已存在 ScriptProperties。
- 實作部署 v17 後第一次同步，DayPilot 存檔已帶 `prepareItems`：`itemsUpdated=5`，線上 Schedule.items 為：
  週一 ''、週二「悠遊卡、吉他」、週三「大量水、悠遊卡」、週四／週五／週六「雨傘」、週日 ''（該週末 Open-Meteo 顯示 12/26 起有雨，週六今日降雨機率 100%）。

**GAS 同步（`gas/DayPilotSync.gs`）**
- 常數：`DP_RAIN_UMBRELLA_POP_ = 40`、`DP_UMBRELLA_ITEM_ = '雨傘'`、預設座標 `25.036`／`121.446`（可用 ScriptProperties `WEATHER_LAT`／`WEATHER_LON` 覆寫）。
- `dpFetchRainProbabilities_(now)`：`UrlFetchApp.fetch` Open-Meteo `daily=precipitation_probability_max&timezone=Asia%2FTaipei&forecast_days=7`，回傳 `{ 'yyyy-MM-dd': number }`（null 不放入）；HTTP 非 200、網路錯誤、JSON 壞掉都 `dpWarn_()`（console.warn，無則 console.log）記一行 warning 並回 `{}`，不丟例外。
- `dpBuildDesired_(save, now, rainProbabilities)`：
  - 在每天通過既有過濾規則的任務迴圈中收集 `prepareItems`（`dpNormalizePrepareItems_`：非陣列或含非字串元素→[]；字串 trim、略過空字串；舊存檔缺 key→[]）。
  - `dpPrepareEntryOrder_` 排序：有時間者依 `HH:mm` 升冪（同時間維持原順序），無時間者接在後維持原順序；依序展開、去重保留第一次，以「、」串接。
  - `dpNextOccurrenceDate_(week, wd)`：該 weekday 從今天起算下一次出現日（今天含在內；今天之後的日期直接用，已過者 +7 天，例如週五的週一＝下週一）。
  - 該日期 `pop >= 40` → 末尾加「雨傘」（清單已含「雨傘」不重複）；`<40`／無值／天氣失敗不加。
  - 回傳 desired 新增 `items: {1..7: 文字}`。
- `dpApplySchedule_(sheet, scheduleByDay, itemsByDay, stats)`：同時比對／寫入 `periods` 與 `items`；只更新有差異的欄位，設 `@` 文字格式、`=` 開頭以 `codePlainText_` 加單引號；新增空列條件放寬為 periods 或 items 任一非空；`stats.scheduleUpdated`（periods）與 `stats.itemsUpdated`（items）分開統計。`dpSyncEntry_`/`dpSummaryText_` 回傳與顯示 `itemsUpdated`。沒有物品且不下雨 → 寫入空字串（清除舊手動內容）。

**控制網頁（`gas/Index.html`，部署 v17）**
- 「每週行程」頁的必帶物品從 textarea＋「儲存整週必帶物品」按鈕改為**唯讀顯示**：標籤「必帶物品（DayPilot 自動同步，唯讀）」，內容為 `Schedule.items`（空顯示「無特別攜帶物品」虛線灰框），CSS 新增 `.day-items-readonly`；移除 `updateScheduleItemsWeek` 呼叫與儲存按鈕；頁面提示改「行程與必帶物品由 DayPilot 自動同步（唯讀，每 15 分鐘更新）；降雨機率較高時會自動加上『雨傘』。」後端 `updateScheduleItemsWeek` 依規格保留不動。
- 線上 HTML 確認含 `day-items-readonly`／新標籤、不含「儲存整週必帶物品」與舊 textarea；GAS 已部署版本 17。

**測試（`tests/daypilot_sync_test.js`）**
- fake `UrlFetchApp` 新增 Open-Meteo stub（預設 7 天 12/25–12/31 機率 `[10,20,30,40,39,null,0]`，可自訂 weather 物件／weatherHandler 模擬錯誤），fake console 新增 warn。
- fixture `buildSave()` 補上各任務 `prepareItems`（含重複、跨任務合併、無時間任務、被排除任務的準備物品）。
- 新增／更新 11 項測試全數 PASS：`testBuildDesired`（items 順序／去重／雨天週一加雨傘、39/null/0 不加、排除任務物品不出現）、`testHelpers`（normalize、下次出現日）、`testApplyDesired`（itemsUpdated=6、舊 items 被清空、冪等）、`testApplyScheduleCreatesMissingWeekday`（items-only 的 weekday 2 也建列）、`testPrepareItemsAndWeatherRules`（URL 參數、WEATHER_LAT/LON 覆寫、40 vs 39 vs 無值、已有雨傘不重複、舊存檔缺 key、壞格式→[]）、`testScheduleItemsOnlyWritesAndEscape`（只寫 items／= 跳脫／清空）、`testWeatherFailureDoesNotFailSync`（網路錯誤、HTTP 503、非 JSON 都只 warning、同步仍成功且不寫雨傘）。
- Python 101 項全部通過。

**線上驗證**
- `action=daypilot_sync` 回傳 `itemsUpdated`（第一次 5）；Schedule CSV 顯示上述 items；dispatch workflow 後線上 `board.png` 的左下必帶物品框顯示「必帶物品提醒 雨傘」（`dist/live_check/board_online_v246c_preview.png`）。
- 注意：GAS trigger 在 10:26、11:41 執行時天氣抓取疑似瞬時失敗，items 的雨傘曾被清空；手動 sync 後恢復。為此部署 v18：`dpFetchRainProbabilities_` 失敗自動重試一次（Utilities.sleep 400ms）；兩次都失敗時把時間與錯誤寫入指令碼屬性 `DAY_PILOT_LAST_WEATHER_WARN`（`action=daypilot_status` 新增 `last_weather_warn` 欄位），成功後清除；仍維持「失敗不加雨傘、只 warning、不影響同步」。`daypilot_sync` 端點仍是即時恢復手段。

### 8.16 v2.4.8 行程不再加入待辦事項；Kindle 顯示後延遲 20 秒重繪清除狀態列黑條（2026-12-26 中午）

使用者回報：
1. 待辦事項仍有很多項目，但已在 DayPilot 處理到只剩兩項測試，懷疑同步又把「行程」加進「待辦事項」；要求行程項目不要再加入待辦事項。
2. Kindle 顯示圖片後，網路狀態變動會讓 framework 重繪部分螢幕，在畫面最左側留下狀態列黑條；提議顯示後隔 20 秒重新顯示一次圖片來去掉黑條。

**DayPilot 同步（`gas/DayPilotSync.gs`，GAS 版本 19）**
- `dpBuildDesired_` 在收集 `lines` 與 `itemEntries` 後，對有 `scheduledTime`（`dpTimeHm_` 非空）的任務直接 `continue`：只寫入 `Schedule.periods`／`Schedule.items`，**不再 push 到 `desired.tasks`（Tasks 待辦事項）**。`Tasks` 只同步沒有 `scheduledTime` 的任務；已完成／排除規則不變。
- 線上同步驗證：`action=daypilot_sync` 回傳 `{"tasks":0,"cleared":32,...}` — 舊的 32 筆計時行程 `dp_` 列全部由 Tasks 清除，只剩 4 筆手動列（皆為舊的已完成列）；目前雲端存檔中沒有未計時的任務（若使用者建立的兩項測試任務有設定時間，會歸類為行程而非待辦）。
- Node 測試更新：`testBuildDesired` 期望 Tasks 只剩 6 筆未計時任務、計時行程不得出現在 Tasks；`testApplyDesired` 驗證舊計時 dp 列被清空（`cleared=2`、`inserted=6`）；`testEntryFetchesAndWrites` `res.tasks=6`；11 項全部 PASS。

**Kindle 端（`kindle/update.sh`，同步到 `kindle_deploy` 與 `D:\dashboard\update.sh`，備份 `.bak_v4`）**
- 新增 `POST_DRAW_REDRAW_DELAY=20`、`DRAWN_THIS_CYCLE` 狀態；`draw_board_image` 成功時設 `DRAWN_THIS_CYCLE=1`。
- 新增 `redraw_board_after_status_settle()`：主迴圈 `wifi_off` 之後若本輪顯示過看板，等待 20 秒讓 Wi-Fi 狀態變化穩定，再執行 `eips -g "$IMG_CUR"` 重新顯示目前看板一次，覆蓋 Kindle 狀態列更新造成的左側黑條；記錄「等待 20 秒後重新顯示看板」與「延遲重繪成功／失敗」log。若本輪未顯示看板則不重繪。
- `sh -n` 語法檢查 OK。**需在 KUAL 重新按 Start Homework Board 讓舊迴圈換載新腳本**。

### 8.17 v2.4.9 元件命名、Kindle 活動紀錄（20 筆）、更新頻率釐清、電量異常診斷、Google Keep 評估（2026-12-27 上午）

使用者提出六點：命名、GAS/Kindle 更新頻率與舊畫面原因、Kindle 抓取 log、電量顯示異常、是否改由 Kindle 本地顯示電量、以及用 Google Keep 記事清單當待辦來源。

**元件命名**
- 定義四個名稱：**DayPilot**（Firestore 來源）、**GAS 中控台**（Apps Script Web App＋Sheets，管理網頁、端點、DayPilot 15 分鐘同步，不產圖）、**Renderer 產圖器**（GitHub Actions＋Python，讀 GAS CSV/status/天氣產 `board.png`）、**Kindle 看板**（PW1 `update.sh` 抓圖、顯示、回報電量、休眠）。README 新增「元件命名約定」與「更新頻率與資料流」。

**更新頻率（實際設定）**
- DayPilot → GAS：GAS 時間觸發器每 15 分鐘（05:00–22:59）主動拉 Firestore；非 Kindle 觸發。
- GAS → board.png：GitHub Actions cron 每 30 分鐘（台灣 05:00、05:30、…、22:30），加網頁手動 dispatch；23:00–05:00 不排程。
- board.png → Kindle：Kindle 05:00–22:59 每 30 分鐘於 :10/:40 喚醒抓圖，23:00–05:10 休眠；GAS 網頁為開啟／操作時載入，非自動推播。
- 舊畫面原因（Kindle log 證據）：12/26 18:10 回報 96% 後，18:40、18:49 Wi-Fi 逾時，18:41/18:43/18:49 rtcwake `short write` 失敗；之後完全沒有 log 直到 12/27 10:30 使用者以 KUAL 重新啟動（USB 充電 isCharging=1，10:36 拔線後抓到新圖並回報 78%）。夜間裝置未成功更新（疑似休眠失敗／低電關機），所以早上看到的是舊快取畫面與舊 Sync/電量。

**Kindle 活動紀錄（GAS 版本 20）**
- `Code.gs`：`action=report` 除了寫 `KINDLE_BATTERY`/`KINDLE_SYNCED_AT_MS`，新增 `codeReadKindleLog_`、`KINDLE_REPORT_LOG` 環狀 buffer（最多 20 筆 `{at: 'yyyy-MM-dd HH:mm:ss', atMs, battery}`，舊→新）；`getBoardData` 回傳最新在前的 `kindleLog`；新增 `action=kindle_log&key=<CSV_TOKEN>` JSON 端點。
- `Index.html`：待辦事項頁最下方新增「Kindle 活動紀錄」卡片（最近 N/20 筆時間＋電量，≤15% 標紅），載入時由 `renderKindleLog()` 顯示；CSS `.kindle-log-*`。
- Node 測試新增 `testKindleReportLogRingBuffer`（回報 25 次後保留最後 20 筆、最新在前、時間格式、未授權拒絕）；**12 項全部 PASS**。GAS 已部署版本 20；線上 `action=kindle_log` 初始回 `{"ok":true,"log":[]}`（從 v20 起記錄，下次 Kindle 回報即會出現），HTML 確認含新卡片與函式。

**電量顯示**
- 現行即為使用者說的方案 4：`update.sh` 每次成功連網都 `action=report&bat=XX`；GAS 存最新電量與伺服器時間；Renderer 讀 `action=status` 畫在 footer（Sync 時間即回報時間、電池百分比即回報電量）。此次異常是 Kindle 18:49 後整晚未再回報，圖片保留 12/26 18:10 的 96%；10:36 重新啟動後回報 78%，新圖會顯示 78%。GAS 活動紀錄可看出最後回報時間。
- 未實作方案 5（Kindle 本地以 `eips` 文字疊印電量在保留區）：早期版本曾在 footer 用 `eips row col "Bat: XX%"` 疊印，但會有字型/方向/殘影與需自行清字問題；目前先維持雲端渲染方案並靠活動紀錄診斷。

**Google Keep 評估**
- 查官方 Google Keep API 文件：需在 Google Cloud 啟用 Keep API、建立服務帳戶，透過 Google Workspace 超級管理員設定 **domain-wide delegation**（scope `https://www.googleapis.com/auth/keep`）並模擬 Workspace 網域使用者；個人 Gmail 帳號不支援此 API（社群工具亦一致指出無 consumer 路徑）。Google Tasks API 雖支援個人帳號，但 Google Tasks 清單同樣沒有原生分享／委派 API，家人無法共同編輯同一清單。
- 待使用者確認帳號類型：若為 Google Workspace 且有管理員權限，可再試 Keep API；若為個人 Gmail，建議改用共享的 Google Sheets 分頁（家人可直接用 Sheets App 編輯，GAS 讀取最簡單）或共享 Google Docs 清單。尚未開始實作 Keep 來源，等使用者提供記事清單資料／選擇替代方案。

### 8.18 v2.6.0 Keep 式待辦清單、LOG 分頁（活動紀錄＋看板預覽）、拖曳排序（2026-12-27 中午）

使用者需求：
1. 將 GAS 中控台的「Kindle 活動紀錄」移到下方獨立 **LOG** 分頁。
2. 簡化「待辦事項」頁面，做成 Google Keep 風格的一頁式核取清單，方便新增、刪除、排列。
3. 補充：LOG 頁面應有圖片預覽。

**GAS 中控台（`gas/Index.html`，GAS 版本 21）**
- 底部分頁改為 **待辦事項／每週行程／LOG**（右側仍為「立即更新看板」按鈕）；`view-log` 獨立頁面含看板預覽卡片（上）與 Kindle 活動紀錄（下），待辦事項頁不再有活動紀錄。
- **待辦事項 Keep 式清單**：移除原日期膠囊新增表單、批次選取工具列／批次列與分組標題；改為單一白色卡片清單：
  - 每列：左側 `☰` 拖曳把手（Pointer Events 拖曳，桌機支援 ↑↓ 鍵）、圓角核取方塊、標題＋科目／逾期或日期／備註 chips、右側 `✕` 刪除。
  - 點文字進入既有行內編輯表單（日期膠囊／科目／備註／任務內容，`updateTask`），☐ 切換完成（`toggleTask`），✕ 刪除（`deleteTask`）；列表不再自動重排，完成項目原地灰階刪除線。
  - 卡片底部固定 **＋ 新增項目** 快速新增列（Enter／＋ 呼叫 `addTask`，預設日期今天、科目 `其他`、備註空白）。
  - 拖曳放開或鍵盤排序後呼叫 `reorderTasks(pin, ids)`，成功／失敗皆重新載入 `getBoardData`；`state.busy.reorder` 防競態，拖曳時鎖定編輯。
- **LOG 頁看板預覽**：切到 LOG 首次自動呼叫 `getBoardPreview(pin, false)`，GAS 以 GitHub Contents API 讀取 `board-assets` 分支最新 `kindle/<16碼>/board.png`，回傳 `{imageBase64, contentType, size, sha, fetchedAtMs}`；前端以 `data:image/png;base64,...` 顯示，CSS 以 74.023% 容器寬＋`rotate(-90deg)` 將原生 758×1024 圖轉正成 1024:758 橫式預覽。標題列顯示大小與取得時間，**⟳ 重新整理**按鈕帶 `force=true` 強制重抓。
- CSS 新增 `.keep-*`（單列、把手、圓角核取方塊、新增列、提示）與 `.board-preview-*`；移除舊批次／列表工具列／`add-card` 使用（部分舊 `.task-item` 樣式保留未用）。

**GAS 後端（`gas/Code.gs`，部署版本 20 → 21）**
- `getBoardData`：不再自動排序（`done`／逾期／日期排序移除），改依 `Tasks` 工作表列順序回傳；**保留未來日期任務**（之前 `key > todayKey` 被略過），仍略過無效日期與昨日以前已完成。因此拖曳排序與快速新增在重整後可保留。
- 新增 `reorderTasks(pin, ids)`：以 ScriptLock 讀取 Tasks 全部列，找指定 id 的列位置，按 ids 順序把整列內容（含 done、note、category、id）放回原選定位置，其餘列與空白列不動；重複 id 去重、未知 id 略過、相同順序不寫入（`reordered:0`）；上限 500 項；DayPilot 同步仍以 `dp_` id 原地更新，不受列搬動影響。
- 新增 `getBoardPreview(pin, force)`＋`codeFetchBoardPreview_`／`codeGithubFetchJson_`：需 `GH_REPO`；先列 `contents/kindle?ref=board-assets` 找 16 碼目錄，再讀 `contents/kindle/<dir>/board.png?ref=board-assets`，去除 content 換行後回傳 base64；不在前端暴露圖檔路徑。`GH_TOKEN` 若無 Contents 權限（401/403）自動退回匿名讀公開儲存庫。成功結果寫入 CacheService（key `CODE_BOARD_PREVIEW_V1`，TTL 300 秒，>90,000 字元不快取）；`force=true` 略過快取。
- `Code.gs` 標頭指令碼屬性說明更新：`GH_TOKEN`／`GH_REPO` 也用於 LOG 看板預覽。

**測試**
- `tests/daypilot_sync_test.js` 新增 `testReorderTasks`（PIN 驗證、只搬指定列、空白列與未選列不動、done/note 保留、相同順序 `reordered:0`、未知 id／重複 id）與 `testBoardPreview`（目錄與檔案解析、base64 換行清除、Authorization 標頭、缺 `GH_REPO`、GH_TOKEN 403 自動匿名退回）；**14 項全部 PASS**；Python renderer 測試 101 項全部 PASS。
- 本機 mock 視覺與互動驗證（`dist/keep_tasks.png`、`dist/keep_log.png`、`dist/keep_edit.png`）：Keep 清單／編輯表單／LOG 預覽（實際線上 board.png 轉正 1024×758）正常；CDP 實測快速新增、勾選完成、點文字編輯／取消、拖曳把手排序呼叫 `reorderTasks`、LOG 首次載入與重新整理 `force=true` 均正常。

**線上部署與驗證**
- `clasp push --force` → version 21 → `clasp update-deployment <DEPLOYMENT_ID> -V 21`（line 對應 v2.6.0）。
- 以 headless Chrome 開線上 Web App（PIN 登入、唯讀不修改資料）：分頁列為「☑ 待辦事項／🗓 每週行程／🕘 LOG／⟳ 立即更新看板」；LOG 頁看板預覽成功載入 `data:image/png;base64,...`（naturalWidth 758、naturalHeight 1024、base64 長度 42,226；實際檔案 31 KB；標題顯示取得時間），目前線上 `kindle_log` 為 0 筆（v20 後尚無 Kindle 回報）、`getBoardData` 可見任務為 0 筆。
- 文件更新：README §6 網頁管理介面、指令碼屬性 `GH_TOKEN`/`GH_REPO`、目錄結構與測試說明。

### 8.19 v2.6.1 待辦事項再簡化：不顯示類別標籤、移除細項設定（2026-12-27 下午）

使用者回饋：
1. 「待辦事項」顯示不需要顯示類別。
2. 也不需要點入之後的細項設定，像 Keep 那樣簡單就行。

**GAS 中控台（`gas/Index.html`，GAS 版本 22）**
- `buildKeepItem` 移除整個 meta 區塊（科目 chip、逾期／日期 chip、備註）：每列只保留 `☰` 拖曳把手、圓角核取方塊、任務文字、`✕` 刪除；快速新增列與 LOG 預覽不變。
- 移除舊的 `.task-edit` 詳細表單（日期膠囊、日期輸入、科目下拉、備註、textarea、儲存變更／取消）；改為 Keep 式單行改名：點文字變為 `.keep-edit-row`（單一 `input.keep-edit-input` ＋ ✓／✕ 按鈕），Enter／✓ 儲存、Esc／✕ 取消；文字未變直接關閉；空白驗證與 500 字上限沿用。
- 改名呼叫新後端 `renameTask(pin, id, task)`，不再需要（且不會）修改日期／科目／備註／完成狀態；成功後重新載入清單。
- 移除未再使用的 `LAST_CATEGORY_KEY`、`CATEGORIES`、`addDays`、`formatShortDate`；CSS 新增 `.keep-edit-row`／`.keep-edit-input`／`.keep-edit-btn`，移除 `.keep-meta` 與 `.task-edit*`。
- 提示文字更新為「點文字可修改內容；拖曳左側 ☰ 可調整順序；按 ☐ 標記完成。」

**GAS 後端（`gas/Code.gs`）**
- 新增 `renameTask(pin, id, task)`：ScriptLock 下依 id 找列，只更新 `task` 欄（`@` 純文字格式、`=` 開頭以 `codePlainText_` 跳脫），`date`／`category`／`note`／`done` 完全不動；驗證 PIN、非空、最多 500 字。`updateTask` 保留不變。

**測試與驗證**
- Node 新增 `testRenameTask`（只改 task、保留其他欄位、`=` 跳脫、PIN／空白／找不到／過長錯誤）；**15 項全部 PASS**。
- 本機 mock（`dist/keep_tasks_v2.png`、`dist/keep_edit_v2.png`）與 CDP smoke：每列無任何 chip/meta、點文字只出現單行 input 無 select/date/textarea、未改文字直接關閉、改名呼叫 `renameTask(pin, id, 新文字)` 並更新清單、快速新增／勾選／拖曳排序／LOG 預覽皆正常。

### 8.20 v2.6.2 看板待辦列移除科目膠囊、體感溫度字型放大（2026-12-27 下午）

使用者回饋：
1. 「待辦事項」的項目不需要顯示類別，例如「其他」的小方框（指 Kindle 看板左欄任務列）。
2. 體感溫度的字型可以大一點。

**Renderer 產圖器（`renderer/render_board.py`、`renderer/templates/board.svg.j2`）**
- 待辦事項列**移除科目膠囊**：模板不再繪製 `capsule_x/w/h` 與 `category_label`；`TaskMetrics` 移除 `capsule_*`／`cap_*` 欄位（保留任務欄位），`TaskLayout` 移除 `category_label`，`_format_task_texts` 改回傳 `(text, note)`；`_build_tasks_context` 不再輸出 `category_label`。
- 任務文字起點改為 `task_x = max(cb_size + 8, _round(32 * scale))`（列高 56/48→32、43→29、38→25、34/32/26→24），不再預留 80px 科目欄位，文字可用寬度增加；列首符號（空心／實心圓、愛心、完成灰勾）、右對齊備註、完成刪除線與溢位提示不變。
- 體感溫度 `WEATHER_FEELS_FONT` 18 → **22** Medium（仍 Medium #555555、基線 y=246；實測寬度 143px，遠小於 `desc_max_w` 218px，不截斷、不與高低溫重疊）。
- 更新 `renderer/tests/test_render_board.py`：`feels_font` 期望 22；`TaskMetrics` 移除膠囊斷言並改驗證各列高 `task_x`；`test_long_task_title_truncated_with_ellipsis` 改用 `lw`；`test_overdue_and_done_rows_formatting`／`test_task_symbols_match_state` 改驗證 SVG 不含科目文字；`test_long_category_capsule_truncated` 改為 `test_category_not_rendered`。**Python 101 項全部通過**。
- 預覽 `dist/v261_preview.png`（demo 5 筆＋體感 22）：任務列只有列首符號＋任務文字＋右側備註，無「其他」等科目小方框；「體感 14°–21°C」明顯放大且版面不重疊。
- README 版面規則摘要更新（體感 22、移除科目膠囊／task_x 規則）。

### 8.21 v2.7.1 DayPilot ToDo 成為待辦事項唯一來源（2026-12-27 傍晚）

使用者提供夥伴的 DayPilot ToDo 規格：
- 存檔 JSON 新增 `"todos": [{"id":"todo_...", "text":"...", "isDone":false, "rewarded":false, "createdAt":"YYYY-MM-DD"}]`、`todoRewardsToday`、`todoRewardDate`；舊存檔沒有 `todos` → 空清單。
- 建議映射到看板 Tasks：`id = dp_todo_<id>`、`date = DAILY`、`category = 其他`、`task = text`、`note = ''`、`done = isDone`。
- 需求：GAS 網頁的「待辦事項」改用 DayPilot ToDo 資料。

**DayPilot 同步（`gas/DayPilotSync.gs`）**
- 新增 `dpBuildTodoTasks_(save)`：讀取 `save.todos`（非陣列／舊存檔 → `[]`）；略過非物件、缺 id、空白 text、重複 id（取第一筆）；`text` trim；保留陣列順序；全部項目（含已完成）都同步成 `{id:'dp_todo_'+id, date:'DAILY', category:'其他', task:text, note:'', done:isDone===true}`（`isDone` 僅嚴格 `true`）。
- `dpBuildDesired_.tasks` 改為 `dpBuildTodoTasks_(save)`；**所有 mission（含原本沒有 `scheduledTime` 的）都不再寫入 Tasks**，只保留 Schedule.periods 與 Schedule.items（prepareItems）計算。移除已無用的 `dpCategoryFor_`、`DP_CATEGORY_BY_SUBTAG_`、`DP_ROUTINE_SUBTAGS_`。
- 舊 `dp_` mission 列、DayPilot 已刪除的 todo 列由既有 `dpApplyTasks_` 自動清除；`dp_todo_` 列原地更新（列位置不變），手動列不動。
- 更新檔案標頭與 `dpBuildDesired_` 註解。

**GAS 中控台（`gas/Code.gs`、`gas/Setup.gs`、`gas/Index.html`，GAS 版本 24）**
- `getBoardData`：Tasks 只回傳 id 以 `dp_todo_` 開頭的列（含已完成；`date=DAILY` 全部顯示），Sheets 內舊手動／歷史列不再出現在網頁；**未完成在前、已完成在後**（同組維持工作表列順序，拖曳排序有效）。
- `codeSheetToCsv_`（`action=csv&sheet=tasks`）：只輸出 `dp_todo_` 列，因此 Renderer／Kindle 看板的待辦事項也同步只顯示 DayPilot ToDo，舊手動列不會留在看板。
- `Setup.gs` `resetDailyTasks`：`dp_todo_` 列不列入每日 DAILY 重設（完成狀態由 DayPilot `isDone` 管理）；一般 DAILY 例行仍每日重置。
- `Index.html` 待辦事項改為**唯讀 Keep 風格清單**：每列只留 `☰` 拖曳把手（拖曳／↑↓ 可調整工作表列順序，`reorderTasks` 保留）、唯讀核取方塊（`span.keep-check-readonly`，依 done 顯示打勾＋刪除線）、任務文字；移除新增列、✕ 刪除、點擊改名／細項表單與相關 JS（`buildTaskEditItem`、`onToggleTask`、`onDeleteTask` 等）。提示文字：「資料來自 DayPilot ToDo（約 15 分鐘同步）；新增、勾選、刪除請在 DayPilot 操作；拖曳左側 ☰ 可調整顯示順序。」空清單顯示「目前沒有 DayPilot ToDo 項目／請在 DayPilot 新增待辦事項」。
- 後端 `addTask`／`updateTask`／`renameTask`／`toggleTask`／`deleteTask`／`reorderTasks` 保留（前五個網頁不再呼叫）。

**測試（`tests/daypilot_sync_test.js`）**
- `buildSave()` 加入 `todos` fixture（未完成、已完成、需 trim、null、缺 id、空白 text、重複 id）；`testBuildDesired` 改驗證 Tasks 只含 3 筆 `dp_todo_todo_*` 對應（DAILY／其他／空 note／done 與順序），mission 不進 Tasks；`testApplyDesired`、`testEntryFetchesAndWrites` 同步更新（inserted 3、res.tasks 3）。
- 新增 `testDayPilotTodos`（舊存檔／壞格式→空、對應、略過無效、`isDone` 嚴格 bool）、`testTasksOnlyDayPilotTodos`（`getBoardData` 只含 `dp_todo_`、未完成在前；Tasks CSV 只含 `dp_todo_`，排除手動與舊 dp_ mission）、`testDailyResetSkipsTodos`（`dp_todo_` done 不重置、一般 DAILY 仍重置）。**18 項全部 PASS**。

**部署與線上驗證**
- `clasp push --force` → version 23（加入排序修正）→ version 24 → update-deployment；呼叫 `action=daypilot_sync` 成功（`ok:true, tasks:0, inserted:0, cleared:0`）：目前雲端存檔尚無 `todos` 項目（或為空），因此 Tasks 尚無 `dp_todo_` 列；之後在 DayPilot 新增 ToDo 後，下次 15 分鐘同步或手動 `daypilot_sync` 即會寫入。
- 線上 `action=csv&sheet=tasks` 目前只回表頭（舊手動列 燒飯洗衣／打掃庭院 已不再輸出至網頁與看板）；線上 GAS 網頁（headless Chrome 登入唯讀驗證）`hasAdd:false`、清單 0 筆、LOG 預覽／活動紀錄（11 筆）正常。
- 本機預覽 `dist/todo_tasks_v2.png` 與 CDP smoke：唯讀三列（2 未完成、1 已完成刪除線），無新增／刪除／編輯控制、點核取方塊不呼叫 API、拖曳把手呼叫 `reorderTasks` 正常。
- README 更新：`action=csv` Tasks 只輸出 `dp_todo_`、網頁待辦事項唯讀說明、DayPilot 同步規則表（todos 映射）與注意事項。

### 8.22 v2.7.2 待辦事項「⟳ 重新整理」即時抓 DayPilot；Firestore 寫入權限探測（2026-12-27 傍晚）

使用者需求：
1. 「待辦事項」增加「重新整理」，即時抓取 DayPilot 資料。
2. 試試看能不能在 GAS 端增減待辦事項項目。

**立即重新整理（GAS 版本 26）**
- `Code.gs` 新增公開 API `refreshDayPilot(pin)`：PIN 驗證後直接呼叫 `dpSyncEntry_(true)`（強制立即同步，略過 05:00–22:59 時段限制），失敗時寫 `dpSetLastRun_(false, msg)` 並回傳標準 `{ok:false,error}`；成功回傳同步統計。
- `Index.html` 待辦事項卡片上方新增 `.keep-head`（「DayPilot ToDo」標題＋`#todo-refresh`「⟳ 重新整理」按鈕）；點擊時按鈕變「同步中…」並停用，呼叫 `refreshDayPilot`，成功 toast `已從 DayPilot 更新（N 筆待辦）` 並 `loadBoardData()`；失敗 toast 顯示錯誤。提示文字更新加入「按『⟳ 重新整理』可立即抓取」。
- 測試新增 `testRefreshDayPilot`（成功同步 3 筆 todo 並寫入 Tasks、Schedule/items 更新數、PIN 錯誤、未設定 SA key 錯誤）；**19 項全部 PASS**。本機 CDP smoke 驗證按鈕點擊呼叫 `refreshDayPilot(pin)`、重新載入清單（mock 新增第 4 筆）；截圖 `dist/todo_tasks_v3.png`。
- 線上驗證：部署 version 26 後，以 headless Chrome 登入實際按「⟳ 重新整理」，toast 顯示「已從 DayPilot 更新（2 筆待辦）」；Tasks CSV 出現 2 筆 `dp_todo_`（date=DAILY、category=其他、note=''、done=FALSE），證實即時抓到 DayPilot 新建立的 2 筆 ToDo；已重新 dispatch workflow 產圖。

**GAS 端增減待辦事項可行性（已探測，目前不可行）**
- 以服務帳戶 token 對 Firestore `save/main` 做 **non-mutating** 寫入權限探測（`documents:commit` 帶過期 `updateTime` precondition，不會真的修改資料），回傳 `403 PERMISSION_DENIED: Missing or insufficient permissions.` → 目前服務帳戶（建議角色 Cloud Datastore Viewer）為唯讀，無法由 GAS 寫入 DayPilot 的 `todos`。
- 因此本版未加入 GAS 端新增／刪除按鈕（避免寫入失敗或只在 Sheets 改、下次同步被覆寫）。若要在 GAS 增減，需先在 Google Cloud IAM 給服務帳戶可寫角色（例如 Cloud Datastore User），並注意 DayPilot App 若用本地舊狀態覆寫雲端會蓋掉 GAS 修改；較安全是合作夥伴提供寫入 API。已寫入 README。
- 探測用臨時 endpoint 已從原始碼與 live 部署移除（live 版本 26 確認 HTML 無 `diag_write_perm`／`codeDiagWritePerm_`）。

### 8.23 v2.7.3 Kindle 看板模式攔截觸控（board_guard）；只有電源鍵可退出看板模式（2026-12-27 傍晚）

使用者回報：Kindle 已顯示看板圖片，但在畫面上亂按會進入書本或書庫畫面；應改成觸控無反應、Kindle 睡眠、時間到才更新，只有電源鍵有反應。

**原因**
- `update.sh` 只用 `eips` 覆蓋畫面，Kindle framework（cvm/awesome/pillow）仍持續執行並接收觸控事件；每次排程醒來（Wi-Fi/下載/20 秒延遲重繪）或充電待命期間、甚至被喚醒時，點畫面就會被 framework 當成操作而開啟書本／書庫。log 也顯示 17:10 後多次提早 `rtcwake` 醒來（非排程喚醒）又完整跑一輪同步。

**輸入守衛（新檔 `kindle/bin/board_guard`、`kindle/tools/board_guard.c`）**
- 以 musl.cc `arm-linux-musleabi-cross` 靜態編譯（ARM EABI5、static non-PIE、約 38KB）。
- 自動掃描 `/dev/input/event*`：
  - 有 `ABS_X` 或 `ABS_MT_POSITION_X` 的觸控裝置 → `EVIOCGRAB` 獨佔開啟，事件讀取後全部丟棄，framework 完全看不到觸控。
  - 有 `KEY_POWER`／`KEY_SLEEP`／`KEY_WAKEUP`／`KEY_POWER2` 的電源鍵裝置 → `EVIOCGRAB` 獨佔；收到按下事件（value=1）寫入 `/tmp/board_exit_request`，其餘事件忽略。
  - 啟動/結束時以 stderr 輸出抓到哪些裝置（`/mnt/us/dashboard/board_guard.log`）；收到 SIGTERM/SIGINT 會釋放所有 grab。
- O_RDONLY grab 失敗時改試 O_RDWR；雖未 grab 仍會輪詢電源鍵（log `OPEN-NO-GRAB`）。

**`kindle/update.sh` 變更**
- 啟動時解析 `/mnt/us/bin/board_guard`，立即 `start_board_guard`（PID `/tmp/board_guard.pid`，log `board_guard.log`）；之後定期 `ensure_board_guard`，守衛死亡會重啟。
- 等 `STARTUP_DRAW_DELAY` 後呼叫 `ui_suppress`：`lipc-set-prop com.lab126.pillow disableEnablePillow disable`，再 `eips -g` 畫看板；`ui_restore` 會 enable Pillow、`preventScreenSaver 0`、`appmgrd start app://com.lab126.booklet.home`。
- 新增 `exit_board_mode`：收到 `/tmp/board_exit_request`（電源鍵）→ 停 guard（釋放 grab）、關 Wi-Fi、恢復 Kindle 介面、清 PID/flag、清 wakealarm、結束腳本。
- 新增可中斷等待 `wait_or_exit`：Wi-Fi 等待、20 秒延遲重繪、充電待命（改每 5 秒）期間按電源鍵都能盡快退出。
- 新增 `sleep_until_schedule`：包住 `rtcwake`；醒來後先等 1 秒讓 guard 寫旗標，若電源鍵退出旗標存在即退出看板模式；若是非充電且比預計醒來時間早超過 60 秒（非排程喚醒），只記 log「非排程喚醒…重新休眠」，不連網、不更新、直接重新睡；USB／充電喚醒則回主迴圈待命。
- `on_signal` 終止時也會停 guard、恢復 Kindle 介面與清除 flag。
- 更新檔頭與流程說明；`sh -n` 語法檢查 OK。

**KUAL scripts**
- `start.sh`：啟動前先停舊 `board_guard`（PID 檔＋ps 掃描）、清除 `/tmp/board_exit_request`、對 `/mnt/us/bin/board_guard` chmod +x。
- `stop.sh`：除了終止 update.sh／rtcwake／清 wakealarm 外，也殺 guard、清退出旗標，並 `disableEnablePillow enable`、`preventScreenSaver 0`、`appmgrd start app://com.lab126.booklet.home` 恢復 UI。

**已部署到裝置（透過 USB 磁碟）**
- `D:\dashboard\update.sh`（保留原 BOARD_URL／REPORT_URL，備份 `update.sh.bak_v5`）、`D:\extensions\homework-board\start.sh`／`stop.sh`（備份 `.bak_v5`）、`D:\bin\board_guard`；同步到 `kindle_jailbreak_work\kindle_deploy`。
- 待使用者在 KUAL 重新按 **Start Homework Board** 換載新腳本後驗證：看板上亂按應完全無反應、按電源鍵退出看板模式回首頁；log 會記錄 `guard: grabbed ...`。若 guard 未抓到觸控／電源裝置，可由 `/mnt/us/dashboard/board_guard.log` 診斷再調整 event 篩選。

### 8.24 v2.7.4 電源鍵退出看板模式（提早醒來判定）、GAS 待辦字型 +2px（2026-12-27 傍晚）

使用者回饋：
1. 按電源鍵只有電源鍵旁小燈亮、螢幕好像亮一下，但畫面沒變化，沒有退出看板模式。
2. 「待辦事項」字型增加兩號。

**診斷（裝置 log 與 guard log）**
- 17:33 重新啟動新腳本後：`board_guard` 抓到 `/dev/input/event0` 觸控 `cyttsp`（grabbed=1），但 `power(found=0 grabbed=0)` — PW1 實機的 `/dev/input/event*` 只有觸控裝置，電源鍵不是 evdev `KEY_POWER` 節點。
- 使用者按電源鍵時 log 出現多次「非排程喚醒（2~12 秒 < 預計 300 秒），不更新、重新休眠」：電源鍵確實會喚醒裝置，但舊版把提早醒來一律重新休眠，因此不會退出。`/proc/bus/input/devices` 已加入 `update.sh` 開機複製到 `input_devices.txt` 供後續確認。

**電源鍵退出修正（`kindle/update.sh`、`kindle/tools/board_guard.c`）**
- `board_guard`：觸控事件除丟棄外，建立 `/tmp/board_touch_event`（O_EXCL，一輪只寫一次）；若未來有 evdev 電源鍵（KEY_POWER／KEY_SLEEP／KEY_WAKEUP／KEY_POWER2）仍會獨佔並寫 `/tmp/board_exit_request`。
- `update.sh`：`sleep_until_schedule` 在 `rtcwake` 前清除 `TOUCH_FLAG`；醒來等 1 秒後：
  - `EXIT_FLAG` 存在 → 退出看板模式。
  - 充電／USB 喚醒 → 回待命迴圈。
  - 比預計早 60 秒以上醒來且非充電：
    - 有 `TOUCH_FLAG` → 記錄「偵測到觸控喚醒（已由守衛攔截）」，清除後重新休眠，不更新。
    - 沒有 `TOUCH_FLAG` → 記錄「偵測到電源鍵喚醒」，回傳退出 → `exit_board_mode`（停 guard、關 Wi-Fi、`ui_restore`：Pillow enable＋preventScreenSaver 0＋appmgrd 回首頁、清 flags/PID/wakealarm、結束腳本）。
  - 正常排程醒來 → 3 秒後下一輪。
- 啟動／退出／KUAL start/stop 都會清除 `TOUCH_FLAG`、`EXIT_FLAG`；`update.sh` 開機記錄 `/dev/input/event*` 並複製 `/proc/bus/input/devices` 到 `/mnt/us/dashboard/input_devices.txt`。
- 已重新部署到 `D:\dashboard\update.sh`、`D:\extensions\homework-board\start.sh`／`stop.sh`、`D:\bin\board_guard` 與 `kindle_deploy`；`sh -n` 全部 OK。**需再次到 KUAL 按 Start Homework Board 換載新版**，之後在休眠狀態按電源鍵應退出看板模式回首頁。

**GAS 網頁待辦字型（`gas/Index.html`，GAS 版本 27）**
- `.keep-title` 字型 `16.5px → 18.5px`（+2px，即「兩號」），其餘標題／提示不變；本機預覽 `dist/todo_tasks_v4.png` 確認列高與版面正常。線上 HTML 已確認 `font-size: 18.5px`。
- 文件更新：README Kindle 看板操作、除錯與流程（電源鍵以提早醒來判定、觸控喚醒旗標、input_devices.txt）；README 待辦清單樣式無須改（未列 font size）。

### 8.25 v2.7.5 釐清字型需求：Kindle 看板待辦清單項目放大（GAS 網頁字型還原）（2026-12-27 傍晚）

使用者釐清：「兩號」是指 **Kindle 看板上的待辦清單項目字型**，不是 GAS 網頁待辦清單。

- **GAS 網頁還原**：`gas/Index.html` `.keep-title` 由 18.5px 改回原 16.5px，部署 GAS 版本 28；線上確認 `font-size: 16.5px`、無 18.5px。
- **Renderer 看板待辦項目字型放大**：`renderer/render_board.py` `build_metrics` 的 `task_font = max(18, _round(26 * scale))`（原 22，基準列高 48；+4px＝2 級）；其餘元件（列首符號、備註 13、task_x）不變。各列高字型：56/52/48→26、43/42→23、38→21、35→19、34/32/30/26→18（縮小下限維持 18）。更新 `BASE_ROW_H` 註解。
- 測試更新 `test_fonts_and_components_shrink_with_row_height` 期望（m56/m48→26、m43→23、m38→21，其餘不變）；Python 101 項全部通過。
- 預覽 `dist/v275_preview.png`（2 筆待辦）：26px Bold 任務文字與列首愛心、分隔虛線間距正常；待 dispatch workflow 更新線上 `board.png`。
- README 待辦列版面規則更新：任務基準字型 26 Bold（原 22 放大 2 級 +4px）。

### 8.26 備份與程式碼／檔案清理（2026-12-27 傍晚）

功能已足後先備份再做不影響功能的清理。

**備份（保留在本機 workdir，勿提交）**
- `C:\Users\askal\kindle_jailbreak_work\backups\Kindle_calendar_backup_20261227_1831.zip`（15.4MB）：目前原始碼工作樹（排除 `.git`、`dist`、舊備份）＋ `LayoutArrangement.pptx` ＋ `kindle_deploy` 實機部署檔（含真實 URL，僅本機）＋ `BACKUP_INFO.txt`（git HEAD、GAS v28）。
- `C:\Users\askal\kindle_jailbreak_work\backups\Kindle_calendar_git_20261227_1831.bundle`（15.3MB）：完整 git history bundle。
- `LayoutArrangement.pptx` 另複製一份至 `backups\`。

**清理內容**
- `gas/Index.html`：移除舊版表單／日期膠囊／舊任務列表（task-item、chips、batch）／舊 sync-bar／舊行程編輯器（sched-*）等已不存在的 CSS 約 137 行，以及未使用的 `formatYMD`；移除未使用 CSS 變數 `--primary-dark`、`--danger-bg`。清理後 CSS class 使用檢查 0 個未匹配，剩餘頁面為 DayPilot ToDo 唯讀清單／每週行程唯讀／LOG 預覽與活動紀錄。
- `gas/Code.gs`：移除已無呼叫端的舊 RPC 與死碼約 522 行：`addTask`、`updateTask`、`renameTask`、`toggleTask`、`deleteTask`、`updateSchedule`、`updateScheduleWeek`、`updateScheduleItemsWeek`、`codeTaskRank_`、`codeFindFreeTaskRow_`、`codeBackfillMissingIds_`、`CODE_CATEGORIES_` 及空章節註解；保留實際使用中的 `verifyPin`、`getBoardData`、`reorderTasks`、`refreshDayPilot`、`getBoardPreview`、`triggerBoardRender`、CSV／report／status／kindle_log／daypilot_* 端點與相關 helper。
- `tests/daypilot_sync_test.js`：同步移除 `testUpdateScheduleItemsWeek`、`testRenameTask`；**17 項全部 PASS**。
- `renderer/render_board.py`：移除 6 個未使用的常數（`FOOTER_BATTERY_OFFSET`、`SCHED_BADGE_TOP`、`SCHED_BADGE_TEXT_Y`、`PROGRESS_BAR_H`、`WEEKDAY_FONT_SIZE`、`EMPTY_TASKS_FONT_SIZE`）；Python **101 項全部 PASS**。
- `gas/DayPilotSync.gs`：更新一行註解（不再引用已移除的 addTask）。
- 刪除專案根目錄舊備份：`Kindle_calendar.zip`（33MB）、`Kindle_calendar1.zip`（33MB）、`Kindle_calendar1/`（37MB 舊 snapshot）、`LayoutArrangement.pptx`（已備份至 backup zip／backups 目錄）。
- 清理 `dist/` 舊測試輸出（僅保留 3 個最新預覽：`todo_tasks_v4.png`、`v275_preview.png`、`live_check/board_online_v275_preview.png`）與 `__pycache__`。
- README 更新：目錄結構描述、已移除的舊 RPC 說明。

**驗證**
- `clasp push` → GAS 版本 29 → 更新 deployment；線上 headless 驗證：待辦 2 筆、拖曳把手 2、無新增／編輯控制、LOG 預覽與 18 筆活動紀錄正常、按「重新整理」成功顯示「已從 DayPilot 更新（2 筆待辦）」；線上 HTML 已無 `task-item`／`chip-cat`／`sched-card`／`date-row`／`formatYMD`，保留 `keep-title`／`todo-refresh`／`refreshDayPilot`。
- 本機 mock 重建後 CDP smoke：拖曳排序呼叫 `reorderTasks`、重新整理呼叫 `refreshDayPilot` 並更新清單皆正常。

### 8.27 新增 PLAYBOOK.md 專案執行手冊（2026-12-27 晚上）

- 新增 [PLAYBOOK.md](PLAYBOOK.md)：整理一頁總覽、元件命名與資料流、更新時序、核心不變量、從零建置七階段 Playbook、GAS／DayPilotSync／Renderer／GitHub Actions／Kindle 實作細節、測試驗證策略、部署維運 Runbook、踩坑診斷表、下次類似專案重用清單與 Definition of Done。
- README 新增 PLAYBOOK 連結、目錄結構補上 PLAYBOOK.md、合併重複的 Setup.gs 說明、修正 Node 測試數（11→17）。

### 8.28 今日行程動態塞滿、GAS 自動 dispatch 看板產圖（2026-12-28 晚上）

使用者回饋兩個問題：
1. 今日行程超過 6 項時就出現 `...尚有 2 項`，但下方仍有大量空白；希望依可用區域自動計算可放幾項，不提早收合也不超出顯示區。
2. 看板圖片不會自己更新：DayPilot 已勾選完成且 GAS 每 15 分鐘同步確實執行，但圖片右下角 Sync 時間仍停在早上／昨天。

**問題 1：右欄行程清單動態排版（`renderer/render_board.py::_plan_agenda`）**
- 移除固定「超過 7 項顯示前 6 項」；改為先從 `AGENDA_MAX_FONT=36` 往 `AGENDA_MIN_FONT=18` 嘗試，選出能完整容納**所有項目**（含長行最多折 2 行、行高 1.22、間距 0.40、虛線不影響高度）的最大字級。
- 若最小字級 18px 仍放不完，才以 `RIGHT_AGENDA_TOP=96`～`RIGHT_AGENDA_BOTTOM=580` 的實際高度逐項計算最多可放幾個項目，最後一列顯示精確的 `...尚有 N 項`；不超出區域、不留下可用空間卻提早收合。
- 以 8 項實際週一行程驗證：全部 8 項以 33px 顯示（最後基線 y=538 < 580），無溢位提示；30 項短行程在最長可放 15 項＋`...尚有 15 項`（16 列，最小字級 18px），不會超過邊界。
- 測試更新 `test_agenda_fits_and_overflow`、新增 `test_agenda_dynamic_fit_shows_all_eight_items_without_wasted_space`；Python **102 項全部通過**。

**問題 2：自動產圖（`gas/Code.gs`、`gas/DayPilotSync.gs`，GAS 版本 30）**
- 根因：GitHub Actions 的 `schedule` cron 自 2026-08 平台問題後常延遲數十分鐘或整天漏跑（近 8 天僅 19 次 schedule run、52 次 workflow_dispatch；board-assets 最新 commit 停在 16:33；GAS 同步 19:11 正常）。GAS 的 15 分鐘 DayPilot 同步本身沒有問題。
- `Code.gs` 抽出共用 `codeDispatchBoardWorkflow_(props)`（手動 `triggerBoardRender` 與自動共用）；新增 `codeMaybeDispatchScheduledBoard_(now)`：台灣時間 05:00–22:59 內每個 15 分鐘時段（slot `yyyyMMdd-HH-quarter`，存 `BOARD_AUTO_RENDER_LAST_SLOT` 去重）自動呼叫 GitHub Actions `workflow_dispatch`；成功寫 `BOARD_AUTO_RENDER_LAST_AT`、清空 `BOARD_AUTO_RENDER_LAST_ERROR`；失敗記錄錯誤、不更新 LAST_SLOT 可重試；未設定 `GH_TOKEN`／`GH_REPO` 靜默跳過；同 slot 重複觸發不重送（不影響同步結果）。
- `DayPilotSync.gs::syncDayPilot()` 以 `finally` 呼叫 `codeMaybeDispatchScheduledBoard_(new Date())`（同步成功或失敗都會嘗試產圖；手動 `syncDayPilotNow` 不自動 dispatch）。
- `action=daypilot_status` 新增 `board_auto_render_last_slot`／`board_auto_render_last_at`／`board_auto_render_last_error` 三個診斷欄位（不回傳 token）。GitHub Actions 內建 30 分鐘 cron 保留為備援。
- Kindle 維持每 30 分鐘喚醒（:10/:40）省電設計，改抓最新產出的 board.png；GAS 每 15 分鐘 dispatch 使圖片與資料最多落後約 15 分鐘。
- 測試新增 `testBoardAutoRenderDispatch`、`testSyncTriggerAutoDispatchesBoard`（時段邊界、slot 去重、自訂 workflow/ref、失敗重試、手動 dispatch 共用、`status` 診斷、同步失敗仍 dispatch、夜間不觸發）；Node **19 項全部通過**。
- `gas/Index.html` 立即更新看板按鈕 tooltip 更新為「每 15 分鐘自動更新，05:00–22:59」。
- 部署：`clasp push` → GAS 版本 30 → 更新 deployment；`daypilot_status` 線上已回傳新欄位。
- 文件更新：README、PLAYBOOK（版本基準、更新時序、GAS 自動 dispatch、Renderer 動態行程、測試數、除錯表）與本摘要。

**線上驗證（2026-12-28 19:41）**
- GAS 第 30 版上線後第一次 15 分鐘觸發器於台北 19:41:28 執行：`last_sync_at=2026-12-28T19:41:28`、`last_error=""`、`board_auto_render_last_slot="20261228-19-2"`、`board_auto_render_last_at="2026-12-28T19:41:28"`、`board_auto_render_last_error=""`。
- GitHub Actions 自動出現 `workflow_dispatch` run（19:41:29→19:41:59，success，約 30 秒），`board-assets` 分支 commit `ec2a860b` 於 11:41:54Z 更新 `board.png`。
- 下載線上 `board.png` 轉正檢查（`dist/live_check/board_online_auto_preview.png`）：週一 8 項行程全部顯示（33px，無 `...尚有`）、待辦 2 項、footer `Sync: 12/28 19:40`、電量 94%，確認自動更新與動態行程排版皆生效。

### 8.29 產圖觸發緊扣 GAS 同步成功（含手動同步立即更新）（2026-12-28 晚上）

使用者確認繪圖頻率與觸發來源，要求「GAS 更新 DayPilot 資料後就順便更新圖片」。

**行為調整（GAS 版本 31）**
- 將看板產圖 dispatch 從 `syncDayPilot()` 的 `finally`（不論成敗都 dispatch）移到 `dpSyncEntry_()` **成功寫入 Sheets 之後**呼叫 `codeMaybeDispatchScheduledBoard_(now, !!force)`：只有真正更新完 DayPilot 資料時才順便重繪；同步失敗／跳過（未設定、夜間窗外）不 dispatch。
- 定時同步（`force=false`）：台灣 05:00–22:59 每個 15 分鐘 slot 去重後 dispatch 一次，寫入 `BOARD_AUTO_RENDER_LAST_SLOT`。
- 手動同步（`force=true`：網頁「⟳ 重新整理」`refreshDayPilot`、選單「立即同步」`syncDayPilotNow`、`action=daypilot_sync`）：同步成功後**立即** dispatch，不受夜間窗外與同 slot 去重限制，且不覆寫 `BOARD_AUTO_RENDER_LAST_SLOT`（避免壓掉下一次定時產圖）；仍更新 `BOARD_AUTO_RENDER_LAST_AT`、清空 `BOARD_AUTO_RENDER_LAST_ERROR`。
- 測試更新：`testSyncTriggerAutoDispatchesBoard` 驗證同步失敗不 dispatch；`testBoardAutoRenderDispatch` 新增 `force=true` 窗外／同 slot 不覆寫 LAST_SLOT 的驗證；新增 `testManualSyncDispatchBoardRender`（23:30 網頁重新整理與手動同步都會 dispatch）；Node **20 項全部通過**。
- 部署：`clasp push` → 版本 31 → 更新 deployment；線上 `action=daypilot_sync`（20:36）驗證成功同步後立即出現 `workflow_dispatch` run，`board_auto_render_last_at` 更新、`board_auto_render_last_slot` 維持前一個定時 slot、`board_auto_render_last_error=""`。
- 實際頻率：GAS 於 05:00–22:59 每 15 分鐘同步並在成功後重繪（GitHub Actions 約 30 秒完成）；手動「重新整理／立即同步」立即重繪；GitHub 內建 30 分鐘 cron 僅備援；Kindle 每 30 分鐘（:10/:40）只負責下載既有 `board.png`，不是重繪的觸發者。
- 文件更新：README、PLAYBOOK（頻率表、GAS 方法說明、版本基準、測試數）與本摘要。

### 8.30 GAS 整點／:15／:30／:45 重繪、22:30（含）切換明日行程（2026-12-31 晚上）

使用者需求：
1. 因 Kindle 每 30 分鐘（:10／:40）喚醒抓圖，GAS 改為每整點與接續每 15 分鐘（:00／:15／:30／:45）重繪圖片。
2. 今日行程與明日行程分界改到 22:30 之後，**包含 22:30 那次**為明日行程。

**GAS 整點對齊排程（`gas/DayPilotSync.gs`，版本 33）**
- 實測 Apps Script `everyMinutes(15)` 會偏移到任意分鐘（本專案原為 :11／:26／:41／:56），無法對齊整點；改為安裝 `everyMinutes(1)` 的 `syncDayPilot` 觸發器（`installDayPilotSyncTrigger`），由 `dpScheduledSyncGate_()` 以 15 分鐘 slot（`yyyyMMdd-HH-quarter`，存 `DAY_PILOT_LAST_TRIGGER_SLOT`）去重：每個 slot 只放行第一次呼叫，正常落在整點與接續每 15 分鐘（:00／:15／:30／:45）執行同步；若 Google 排程稍延遲則在該 slot 第一個執行分鐘補跑。05:00–22:59（最後 22:45）有效，23:00–04:59 窗外跳過不標記。
- 同步成功後仍由 `dpSyncEntry_` 呼叫 `codeMaybeDispatchScheduledBoard_()` 自動 `workflow_dispatch` 產圖；手動「重新整理／立即同步」成功後 force 立即 dispatch 不變。
- 透過臨時端點 `admin_reset_sync_trigger`（版本 32，已於版本 33 完全移除並確認線上回傳 HTML 首頁）重裝觸發器：`sync_trigger_count=1`；線上 20:15:55 首次於 slot 20-1 執行、`board_auto_render_last_at=20:15:53`、GitHub Actions `workflow_dispatch` run `52962906592` 於 20:15:56→20:16:24 成功。
- `.github/workflows/kindle-board.yml` 移除 `schedule` cron（GitHub 平台排程不穩且會與 GAS 固定時段重複），只保留 `workflow_dispatch`（GAS 自動 dispatch＋手動按鈕／GitHub 手動 Run）。
- Node 測試更新：trigger 安裝改驗 `everyMinutes(1)`；新增 `testScheduledSyncClockQuarterGate`（04:59 窗外、05:00 slot 0 放行、同 slot 其他分鐘跳過、05:15/30/45 新 slot、22:30/22:45 可執行、22:59 同 slot 跳過、23:00 窗外）、同步成功後 12:00 與 12:15 slot 各執行一次並 dispatch、同 slot 12:14 跳過；**21 項全部通過**。

**Renderer 22:30 切換（`renderer/render_board.py`、`renderer/weather.py`）**
- `SWITCH_HOUR=22`、`SWITCH_MINUTE=30`、`SWITCH_TIME_MINUTES=1350`：`select_schedule` 與 `select_weather_panel` 改為 `<22:30` 今日、`>=22:30`（含 22:30）明日；週日 >=22:30 為「下週一行程」；左上天氣 `[今日]`／`[明日]` 同步切換。
- 測試更新 21:00 → 22:30 邊界：`22:29` 今日、`22:30` 明日、`22:30` 週日下週一；氣象面板與看板影像切換測試改以 22:29／22:30 驗證（只變更左欄上方氣象/日期區、右欄與必帶物品框）；**Python 102 項全部通過**。本機預覽確認 22:29 今日行程、22:30 明日行程。
- 文件更新：README、PLAYBOOK（版本基準 33、更新時序表、GAS 1 分鐘閘門說明、22:30 分界、移除 cron 備援說明、測試數 Node 21）與本摘要；workflow 註解同步更新。
