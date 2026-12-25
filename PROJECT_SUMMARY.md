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
