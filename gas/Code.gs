/**
 * Code.gs — Kindle 作業看板 Web App 後端
 *
 * 部署設定：Execute as: Me、Who has access: Anyone
 * 驗證：每個公開函式第一個參數皆為 pin，與 ScriptProperty APP_PIN 比對，失敗回傳 Unauthorized。
 *
 * 所有提供給 google.script.run 的公開函式皆回傳標準格式：
 *   { ok: true, data: ... } 或 { ok: false, error: '...' }
 *
 * 指令碼屬性（專案設定 → 指令碼屬性）：
 *   DayPilot 同步（選配，見 DayPilotSync.gs）：
 *   DAY_PILOT_SA_KEY  Firebase 服務帳戶金鑰 JSON（唯讀 Firestore）
 *   DAY_PILOT_UID     DayPilot 帳號的 Firebase UID
 *   DAY_PILOT_EMAIL   選配，DAY_PILOT_UID 未設時查 UID 用
 *   APP_PIN           必填，4～6 位數 PIN（前端登入用）
 *   CSV_TOKEN         必填，隨機字串；GitHub Actions 與 Kindle 透過 Web App 端點讀寫資料：
 *                       <WEB_APP_URL>?action=csv&sheet=tasks&key=<CSV_TOKEN>
 *                       <WEB_APP_URL>?action=csv&sheet=schedule&key=<CSV_TOKEN>
 *                       <WEB_APP_URL>?action=report&key=<CSV_TOKEN>&bat=<0-100>
 *                       <WEB_APP_URL>?action=status&key=<CSV_TOKEN>
 *   GH_TOKEN          選配，GitHub PAT（看板儲存庫 Actions: read and write），供「立即更新看板」按鈕使用；LOG 頁看板預覽也會使用（無 Contents 權限時自動退回公開讀取）
 *   GH_REPO           選配，owner/repo（看板專案所在的 GitHub 儲存庫）；「立即更新看板」與 LOG 頁看板預覽使用
 *   GH_WORKFLOW_ID    選配，workflow 檔名或 ID，預設 kindle-board.yml
 *   GH_REF            選配，dispatch 要執行的分支，預設 main
 *
 * 由 action=report 自動寫入的指令碼屬性（不需手動設定）：
 *   KINDLE_BATTERY       Kindle 最近一次回報的電量（整數 0~100）
 *   KINDLE_SYNCED_AT_MS  Kindle 最近一次回報的伺服器時間（毫秒 epoch），看板 Sync 時間即取自此值
 *   KINDLE_REPORT_LOG    Kindle 最近 20 次回報紀錄 JSON（[{at, atMs, battery}]，由 action=report 自動寫入）
 *
 * 由 DayPilot 同步成功後自動寫入的指令碼屬性（不需手動設定）：
 *   BOARD_AUTO_RENDER_LAST_SLOT   最近一次定時同步自動 dispatch 成功的 15 分鐘時段代碼（yyyyMMdd-HH-quarter）
 *   BOARD_AUTO_RENDER_LAST_AT     最近一次 dispatch 成功時間（台灣時間，含手動同步）
 *   BOARD_AUTO_RENDER_LAST_ERROR  最近一次 dispatch 失敗訊息（成功時清空）
 */

var CODE_TZ_ = 'Asia/Taipei';
var CODE_KINDLE_LOG_LIMIT_ = 20;
var CODE_BOARD_PREVIEW_CACHE_KEY_ = 'CODE_BOARD_PREVIEW_V1';
var CODE_BOARD_PREVIEW_CACHE_TTL_ = 300;
var CODE_BOARD_PREVIEW_CACHE_MAX_CHARS_ = 90000;
var CODE_TASKS_SHEET_ = 'Tasks';
var CODE_SCHEDULE_SHEET_ = 'Schedule';
var CODE_DAY_PILOT_TODO_ID_PREFIX_ = 'dp_todo_';

/* =====================================================================
 * Web App 入口
 * ===================================================================== */

function doGet(e) {
  var params = (e && e.parameter) || {};
  // GitHub Actions 產圖引擎使用的唯讀 CSV 端點（來源仍是 Google Sheets，不需另外「發布到網路」）：
  //   <WEB_APP_URL>?action=csv&sheet=tasks&key=<CSV_TOKEN>
  //   <WEB_APP_URL>?action=csv&sheet=schedule&key=<CSV_TOKEN>
  if (params.action === 'csv') {
    return codeServeCsv_(params);
  }
  // Kindle 更新腳本回報當下電量（伺服器時間即為該次同步時間）：
  //   <WEB_APP_URL>?action=report&key=<CSV_TOKEN>&bat=<0-100>
  if (params.action === 'report') {
    return codeHandleBatteryReport_(params);
  }
  // 產圖流程讀取最近一次回報的電量與同步時間：
  //   <WEB_APP_URL>?action=status&key=<CSV_TOKEN>
  if (params.action === 'status') {
    return codeServeStatus_(params);
  }
  // Kindle 最近 20 次回報紀錄（診斷用）：
  //   <WEB_APP_URL>?action=kindle_log&key=<CSV_TOKEN>
  if (params.action === 'kindle_log') {
    return codeServeKindleLog_(params);
  }
  // DayPilot 同步狀態（不回傳任何金鑰內容，只回報是否已設定／是否有效）：
  //   <WEB_APP_URL>?action=daypilot_status&key=<CSV_TOKEN>
  if (params.action === 'daypilot_status') {
    return codeServeDayPilotStatus_(params);
  }
  // 由 Web App 觸發一次 DayPilot 同步（需 key=<CSV_TOKEN>；與選單「立即同步」相同）：
  //   <WEB_APP_URL>?action=daypilot_sync&key=<CSV_TOKEN>
  if (params.action === 'daypilot_sync') {
    return codeHandleDayPilotSync_(params);
  }
  return HtmlService.createHtmlOutputFromFile('Index')
    .setTitle('作業看板管理')
    .addMetaTag('viewport', 'width=device-width, initial-scale=1, maximum-scale=1, user-scalable=no')
    .setXFrameOptionsMode(HtmlService.XFrameOptionsMode.ALLOWALL);
}

/* =====================================================================
 * 公開 API（供 google.script.run 呼叫）
 * ===================================================================== */

/**
 * 驗證 PIN 是否正確。
 */
function verifyPin(pin) {
  try {
    assertPin_(pin);
    return ok_(true);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * GAS 網頁「待辦事項 → ⟳ 重新整理」：立即向 DayPilot 抓取最新存檔（略過 05:00–23:00 時段限制），
 * 同步 Tasks（todos）與 Schedule 後回傳同步結果統計。
 */
function refreshDayPilot(pin) {
  try {
    assertPin_(pin);
    var res;
    try {
      res = dpSyncEntry_(true);
    } catch (err) {
      var msg = errMessage_(err);
      try { dpSetLastRun_(false, msg); } catch (e) { /* ignore */ }
      throw err;
    }
    if (!res || res.ok !== true) throw new Error((res && res.error) || 'DayPilot 同步失敗');
    return ok_(res);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 回傳今日日期（Asia/Taipei）、所有 DayPilot ToDo 同步的 Tasks（id 以 dp_todo_ 開頭，含已完成）以及 Schedule 全週課表。
 * Tasks 只顯示 DayPilot ToDo 資料；Sheets 內其他手動／歷史列不列入（date=DAILY，皆會列出）。
 */
function getBoardData(pin) {
  try {
    assertPin_(pin);
    var today = Utilities.formatDate(new Date(), CODE_TZ_, 'yyyy-MM-dd');
    var todayKey = codeParseDateKey_(today);
    var all = readTasks_();

    var undoneTasks = [];
    var doneTasks = [];
    for (var i = 0; i < all.length; i++) {
      var t = all[i];
      if (!t.task) continue;
      if (!codeIsDayPilotTodoId_(t.id)) continue;   // 待辦事項只顯示 DayPilot ToDo 同步列
      var overdue = false;
      if (t.date === 'DAILY') {
        overdue = false;
      } else {
        var key = codeParseDateKey_(t.date);
        if (key === null) continue;                 // 無法解析的日期不顯示
        if (key < todayKey && t.done) continue;     // 昨日以前已完成不顯示
        overdue = (key < todayKey) && !t.done;
      }
      var item = {
        id: t.id,
        date: t.date,
        category: t.category,
        task: t.task,
        note: t.note,
        done: t.done,
        overdue: overdue
      };
      if (t.done) doneTasks.push(item);
      else undoneTasks.push(item);
    }

    // 未完成在前、已完成在後（同組維持 Sheets 列順序；拖曳排序可由 reorderTasks 自訂）
    var tasks = undoneTasks.concat(doneTasks);
    return ok_({
      today: today,
      tasks: tasks,
      schedule: readSchedule_(),
      kindleLog: codeReadKindleLog_(getScriptProps_()).slice(-CODE_KINDLE_LOG_LIMIT_).reverse()
    });
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 依 ids 陣列重新排列 Tasks 工作表中指定任務列的相對順序（Keep 式清單拖曳排序）。
 * 只搬動 ids 指定的列，其餘列（含未來/其他任務）位置不變；內容與 done 狀態一併保留。
 */
function reorderTasks(pin, ids) {
  try {
    assertPin_(pin);
    if (!Array.isArray(ids)) throw new Error('參數錯誤');
    var clean = [];
    var seen = {};
    for (var i = 0; i < ids.length; i++) {
      var id = String(ids[i] === null || ids[i] === undefined ? '' : ids[i]).trim();
      if (!id || seen[id]) continue;
      seen[id] = true;
      clean.push(id);
      if (clean.length > 500) throw new Error('一次最多排列 500 項');
    }
    if (!clean.length) throw new Error('缺少任務 id');

    var result = withScriptLock_(function () {
      var sheet = getTasksSheet_();
      var col = codeTasksHeaderColumns_(sheet);
      var lastRow = sheet.getLastRow();
      if (lastRow < 2) throw new Error('找不到任務');
      var lastCol = Math.max(sheet.getLastColumn(), 1);
      var values = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();

      var rowById = {};
      for (var r = 0; r < values.length; r++) {
        var idVal = String(values[r][col.id] === null || values[r][col.id] === undefined ? '' : values[r][col.id]).trim();
        if (idVal && seen[idVal] && rowById[idVal] === undefined) rowById[idVal] = r;
      }
      var positions = [];
      var rowsInOrder = [];
      for (var k = 0; k < clean.length; k++) {
        var idx = rowById[clean[k]];
        if (idx === undefined) continue;
        positions.push(idx);
        rowsInOrder.push(values[idx].slice());
      }
      if (positions.length < 2) {
        return { reordered: 0, ids: clean };
      }
      positions.sort(function (a, b) { return a - b; });
      var newValues = values.map(function (row) { return row.slice(); });
      for (var p = 0; p < positions.length; p++) {
        newValues[positions[p]] = rowsInOrder[p];
      }
      var changed = false;
      for (var r2 = 0; r2 < values.length; r2++) {
        if (JSON.stringify(values[r2]) !== JSON.stringify(newValues[r2])) {
          changed = true;
          break;
        }
      }
      if (!changed) return { reordered: 0, ids: clean };
      sheet.getRange(2, 1, lastRow - 1, lastCol).setValues(newValues);
      return { reordered: positions.length, ids: clean };
    });

    return ok_(result);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 取得目前線上 board.png 縮圖預覽（base64），供 GAS 中控台 LOG 頁面顯示。
 * 透過 GitHub Contents API 讀取 board-assets 分支的 kindle/<16碼>/board.png，
 * 不在前端暴露圖檔路徑；成功結果暫存 CacheService 5 分鐘，force=true 可強制重抓。
 * 需要指令碼屬性 GH_REPO；GH_TOKEN 有 Contents 權限時會一併使用（沒有也能讀公開儲存庫）。
 */
function getBoardPreview(pin, force) {
  try {
    assertPin_(pin);
    var props = getScriptProps_();
    var cache = null;
    try {
      cache = (typeof CacheService !== 'undefined' && CacheService) ? CacheService.getScriptCache() : null;
    } catch (e) {
      cache = null;
    }
    if (cache && !force) {
      var cached = cache.get(CODE_BOARD_PREVIEW_CACHE_KEY_);
      if (cached) {
        try { return ok_(JSON.parse(cached)); } catch (e) { /* ignore corrupt cache */ }
      }
    }
    var data = codeFetchBoardPreview_(props);
    if (cache) {
      try {
        var encoded = JSON.stringify(data);
        if (encoded.length <= CODE_BOARD_PREVIEW_CACHE_MAX_CHARS_) {
          cache.put(CODE_BOARD_PREVIEW_CACHE_KEY_, encoded, CODE_BOARD_PREVIEW_CACHE_TTL_);
        }
      } catch (e) { /* cache is best-effort */ }
    }
    return ok_(data);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

function codeFetchBoardPreview_(props) {
  var repoRaw = props.getProperty('GH_REPO');
  if (!repoRaw) throw new Error('尚未設定 GH_REPO 指令碼屬性，無法取得看板預覽');
  var m = String(repoRaw).trim().match(/^([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)$/);
  if (!m) throw new Error('GH_REPO 格式須為 owner/repo');
  var token = props.getProperty('GH_TOKEN') || '';
  var base = 'https://api.github.com/repos/' + encodeURIComponent(m[1]) + '/' + encodeURIComponent(m[2]);
  var list = codeGithubFetchJson_(base + '/contents/kindle?ref=board-assets', token);
  if (!Array.isArray(list)) throw new Error('GitHub 回傳格式異常（找不到看板目錄）');
  var dir = '';
  for (var i = 0; i < list.length; i++) {
    var entry = list[i];
    if (entry && entry.type === 'dir' && /^[A-Za-z0-9]{16}$/.test(String(entry.name || ''))) {
      dir = String(entry.name);
      break;
    }
  }
  if (!dir) throw new Error('board-assets 分支找不到看板圖片');
  var file = codeGithubFetchJson_(base + '/contents/kindle/' + encodeURIComponent(dir) + '/board.png?ref=board-assets', token);
  if (!file || file.encoding !== 'base64' || typeof file.content !== 'string') {
    throw new Error('GitHub 回傳格式異常（讀不到 board.png）');
  }
  var b64 = file.content.replace(/\s+/g, '');
  if (!b64) throw new Error('看板圖片內容為空');
  return {
    imageBase64: b64,
    contentType: 'image/png',
    size: Number(file.size) || 0,
    sha: String(file.sha || ''),
    fetchedAtMs: Date.now()
  };
}

function codeGithubFetchJson_(url, token) {
  function request(useAuth) {
    var headers = {
      'Accept': 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'User-Agent': 'kindle-homework-board-gas'
    };
    if (useAuth && token) headers['Authorization'] = 'Bearer ' + token;
    return UrlFetchApp.fetch(url, {
      method: 'get',
      headers: headers,
      muteHttpExceptions: true
    });
  }
  var res = request(!!token);
  var code = res.getResponseCode();
  if ((code === 401 || code === 403) && token) {
    // GH_TOKEN 可能只有 Actions 權限；公開儲存庫改以匿名讀取
    res = request(false);
    code = res.getResponseCode();
  }
  if (code !== 200) {
    var body = '';
    try { body = res.getContentText() || ''; } catch (e) { body = ''; }
    if (body.length > 160) body = body.slice(0, 160) + '…';
    throw new Error('GitHub API 回應 ' + code + (body ? '：' + body : ''));
  }
  var text = '';
  try { text = res.getContentText() || ''; } catch (e) { text = ''; }
  try {
    return JSON.parse(text);
  } catch (e) {
    throw new Error('GitHub API 回傳非 JSON');
  }
}

/**
 * （選配）呼叫 GitHub Actions workflow_dispatch，立即觸發看板產圖。
 * 需要指令碼屬性 GH_TOKEN、GH_REPO；可選 GH_WORKFLOW_ID（預設 kindle-board.yml）、GH_REF（預設 main）。
 */
function triggerBoardRender(pin) {
  try {
    assertPin_(pin);
    var props = getScriptProps_();
    var result = codeDispatchBoardWorkflow_(props);
    return ok_(result);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 共用 GitHub Actions workflow_dispatch 呼叫（手動按鈕與定時自動產圖共用）。
 * 成功回傳 {triggered:true,status,workflow,ref}；未設定或 GitHub 回應非 200/204 時丟錯。
 */
function codeDispatchBoardWorkflow_(props) {
  var token = props.getProperty('GH_TOKEN');
  var repo = props.getProperty('GH_REPO');
  var workflow = (props.getProperty('GH_WORKFLOW_ID') || 'kindle-board.yml').trim();
  var ref = (props.getProperty('GH_REF') || 'main').trim();

  if (!token || !repo) {
    throw new Error('尚未設定 GH_TOKEN 與 GH_REPO 指令碼屬性');
  }
  var m = String(repo).trim().match(/^([A-Za-z0-9_.-]+)\/([A-Za-z0-9_.-]+)$/);
  if (!m) throw new Error('GH_REPO 格式須為 owner/repo');

  var url = 'https://api.github.com/repos/' +
    encodeURIComponent(m[1]) + '/' + encodeURIComponent(m[2]) +
    '/actions/workflows/' + encodeURIComponent(workflow) + '/dispatches';

  var res = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    headers: {
      'Authorization': 'Bearer ' + token,
      'Accept': 'application/vnd.github+json',
      'X-GitHub-Api-Version': '2022-11-28',
      'User-Agent': 'kindle-homework-board-gas'
    },
    payload: JSON.stringify({ ref: ref }),
    muteHttpExceptions: true
  });

  var code = res.getResponseCode();
  if (code === 204 || code === 200) {
    return { triggered: true, status: code, workflow: workflow, ref: ref };
  }
  var body = '';
  try {
    body = res.getContentText() || '';
  } catch (e) {
    body = '';
  }
  if (body.length > 200) body = body.slice(0, 200) + '…';
  throw new Error('GitHub API 回應 ' + code + (body ? '：' + body : ''));
}

/**
 * DayPilot 同步成功寫入 Sheets 後呼叫（dpSyncEntry_）「順便」dispatch 看板產圖：
 * - 定時同步（force=false，syncDayPilot）：台灣時間 05:00–22:59 的每個 15 分鐘時段
 *   dispatch 一次，以 BOARD_AUTO_RENDER_LAST_SLOT 去重，補足 GitHub Actions schedule cron
 *   不可靠（常延遲或漏跑）的問題。
 * - 手動同步（force=true，refreshDayPilot／syncDayPilotNow／action=daypilot_sync）：
 *   不受時段與 slot 去重限制，立即 dispatch，且不覆寫定時 slot（避免壓掉下一次定時產圖）。
 * 成功／失敗寫入診斷屬性，失敗只記錄、不影響同步結果；未設定 GH_TOKEN／GH_REPO 時靜默跳過。
 */
function codeMaybeDispatchScheduledBoard_(now, force) {
  var props = getScriptProps_();
  if (!props.getProperty('GH_TOKEN') || !props.getProperty('GH_REPO')) {
    return { ok: true, skipped: 'not-configured' };
  }
  var nowDate = now && typeof now.getTime === 'function' ? now : new Date();
  var hour = Number(Utilities.formatDate(nowDate, CODE_TZ_, 'HH'));
  var minute = Number(Utilities.formatDate(nowDate, CODE_TZ_, 'mm'));
  var slot = Utilities.formatDate(nowDate, CODE_TZ_, 'yyyyMMdd-HH') + '-' + Math.floor(minute / 15);
  var forced = !!force;
  if (!forced) {
    if (hour < 5 || hour > 22) {
      return { ok: true, skipped: 'outside-window' };
    }
    if (props.getProperty('BOARD_AUTO_RENDER_LAST_SLOT') === slot) {
      return { ok: true, skipped: 'already-dispatched', slot: slot };
    }
  }
  try {
    var result = codeDispatchBoardWorkflow_(props);
    if (!forced) props.setProperty('BOARD_AUTO_RENDER_LAST_SLOT', slot);
    props.setProperty('BOARD_AUTO_RENDER_LAST_AT', Utilities.formatDate(nowDate, CODE_TZ_, "yyyy-MM-dd'T'HH:mm:ss"));
    props.setProperty('BOARD_AUTO_RENDER_LAST_ERROR', '');
    console.log('Board auto render dispatch: ' + JSON.stringify(result) + ' slot=' + slot + (forced ? ' (manual)' : ''));
    return {
      ok: true,
      triggered: true,
      forced: forced,
      slot: slot,
      status: result.status,
      workflow: result.workflow,
      ref: result.ref
    };
  } catch (err) {
    var msg = errMessage_(err);
    try {
      props.setProperty(
        'BOARD_AUTO_RENDER_LAST_ERROR',
        Utilities.formatDate(nowDate, CODE_TZ_, "yyyy-MM-dd'T'HH:mm:ss") + ' ' + String(msg).slice(0, 500)
      );
    } catch (e) {
      // 狀態紀錄失敗不影響同步
    }
    console.error('Board auto render dispatch failed: ' + msg);
    return { ok: false, error: msg, slot: slot, forced: forced };
  }
}

/* =====================================================================
 * 內部輔助函式
 * ===================================================================== */

function getScriptProps_() {
  return PropertiesService.getScriptProperties();
}

function assertPin_(pin) {
  var expected = getScriptProps_().getProperty('APP_PIN');
  if (!expected) {
    throw new Error('APP_PIN 尚未設定，請在 Apps Script 專案設定的指令碼屬性中設定 APP_PIN');
  }
  if (pin === null || pin === undefined || String(pin) !== String(expected)) {
    throw new Error('Unauthorized');
  }
}

function ok_(data) {
  return { ok: true, data: data };
}

function fail_(message) {
  return { ok: false, error: message };
}

function errMessage_(err) {
  return err && err.message ? err.message : String(err);
}

function withScriptLock_(fn) {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) {
    throw new Error('系統忙碌中，請稍後再試');
  }
  try {
    return fn();
  } finally {
    lock.releaseLock();
  }
}

function getTasksSheet_() {
  var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(CODE_TASKS_SHEET_);
  if (!sheet) throw new Error('找不到 Tasks 工作表，請先執行 Setup.gs 的 setupSheets()');
  return sheet;
}

function getScheduleSheet_() {
  var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(CODE_SCHEDULE_SHEET_);
  if (!sheet) throw new Error('找不到 Schedule 工作表，請先執行 Setup.gs 的 setupSheets()');
  return sheet;
}

function codeHeaderMap_(headerRow) {
  var map = {};
  for (var i = 0; i < headerRow.length; i++) {
    var key = String(headerRow[i] === null || headerRow[i] === undefined ? '' : headerRow[i])
      .trim()
      .toLowerCase();
    if (key && map[key] === undefined) map[key] = i;
  }
  return map;
}

function codeTasksHeaderColumns_(sheet) {
  var lastCol = Math.max(sheet.getLastColumn(), 1);
  var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
  var col = codeHeaderMap_(header);
  var required = ['id', 'date', 'category', 'task', 'note', 'done'];
  for (var i = 0; i < required.length; i++) {
    if (col[required[i]] === undefined) {
      throw new Error('Tasks 標題列缺少 ' + required[i] + ' 欄位，請重新執行 setupSheets()');
    }
  }
  return col;
}

function pad2_(n) {
  return (n < 10 ? '0' : '') + n;
}

function codeIsTrue_(value) {
  if (value === true) return true;
  if (typeof value === 'string') {
    var s = value.trim().toLowerCase();
    return s === 'true' || s === 'yes';
  }
  return false;
}

/**
 * 將儲存格的值正規化成 'YYYY-MM-DD' 或 'DAILY'（無效值原樣回傳）。
 */
function codeNormalizeDate_(value, tz) {
  if (value === null || value === undefined) return '';
  if (Object.prototype.toString.call(value) === '[object Date]') {
    return Utilities.formatDate(value, tz || CODE_TZ_, 'yyyy-MM-dd');
  }
  var s = String(value).trim();
  if (!s) return '';
  if (/^daily$/i.test(s)) return 'DAILY';
  var m = s.match(/^(\d{4})[-\/](\d{1,2})[-\/](\d{1,2})$/);
  if (m) {
    var y = Number(m[1]);
    var mo = Number(m[2]);
    var d = Number(m[3]);
    var dt = new Date(Date.UTC(y, mo - 1, d));
    if (dt.getUTCFullYear() === y && dt.getUTCMonth() === mo - 1 && dt.getUTCDate() === d) {
      return m[1] + '-' + pad2_(mo) + '-' + pad2_(d);
    }
  }
  return s;
}

/**
 * 將 'YYYY-MM-DD' 轉成可比較的數字 yyyymmdd；非日期（含 DAILY）回傳 null。
 */
function codeParseDateKey_(value) {
  var m = String(value === null || value === undefined ? '' : value).trim()
    .match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return null;
  var y = Number(m[1]);
  var mo = Number(m[2]);
  var d = Number(m[3]);
  var dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return y * 10000 + mo * 100 + d;
}

/**
 * 防止文字被 Google Sheets 當成公式（開頭為 = 時加上單引號前綴）。
 * 呼叫端已將目標儲存格設為純文字格式 '@'。
 */
function codePlainText_(s) {
  if (!s) return '';
  return /^=/.test(s) ? "'" + s : s;
}

/* =====================================================================
 * DayPilot 同步診斷 / 手動觸發（doGet?action=daypilot_status|daypilot_sync）
 * ===================================================================== */

function codeServeDayPilotStatus_(params) {
  var expected = getScriptProps_().getProperty('CSV_TOKEN');
  var provided = String(params.key === null || params.key === undefined ? '' : params.key);
  if (!expected || provided !== String(expected)) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'Unauthorized' }))
      .setMimeType(ContentService.MimeType.JSON);
  }
  try {
    var props = getScriptProps_();
    var saRaw = props.getProperty('DAY_PILOT_SA_KEY') || '';
    var uidRaw = props.getProperty('DAY_PILOT_UID') || '';
    var emailRaw = props.getProperty('DAY_PILOT_EMAIL') || '';
    var saValid = false;
    var saProject = '';
    if (saRaw) {
      try {
        var sa = JSON.parse(saRaw);
        saValid = !!(sa && sa.client_email && sa.private_key);
        saProject = sa && sa.project_id ? String(sa.project_id) : '';
      } catch (e) {
        saValid = false;
      }
    }
    var triggerCount = 0;
    try {
      var triggers = ScriptApp.getProjectTriggers();
      for (var i = 0; i < triggers.length; i++) {
        if (triggers[i].getHandlerFunction() === 'syncDayPilot') triggerCount++;
      }
    } catch (e) {
      triggerCount = -1;
    }
    return ContentService.createTextOutput(JSON.stringify({
      ok: true,
      has_sa_key: !!saRaw,
      sa_key_valid: saValid,
      sa_key_length: saRaw.length,
      sa_project_id: saProject,
      has_uid: !!uidRaw,
      uid_length: uidRaw.length,
      has_email: !!emailRaw,
      sync_trigger_count: triggerCount,
      last_sync_at: props.getProperty('DAY_PILOT_LAST_SYNC_AT') || '',
      last_error: props.getProperty('DAY_PILOT_LAST_ERROR') || '',
      last_weather_warn: props.getProperty('DAY_PILOT_LAST_WEATHER_WARN') || '',
      board_auto_render_last_slot: props.getProperty('BOARD_AUTO_RENDER_LAST_SLOT') || '',
      board_auto_render_last_at: props.getProperty('BOARD_AUTO_RENDER_LAST_AT') || '',
      board_auto_render_last_error: props.getProperty('BOARD_AUTO_RENDER_LAST_ERROR') || ''
    })).setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    console.error('codeServeDayPilotStatus_ failed: ' + (err && err.stack ? err.stack : err));
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'Error' }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}

function codeHandleDayPilotSync_(params) {
  var expected = getScriptProps_().getProperty('CSV_TOKEN');
  var provided = String(params.key === null || params.key === undefined ? '' : params.key);
  if (!expected || provided !== String(expected)) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'Unauthorized' }))
      .setMimeType(ContentService.MimeType.JSON);
  }
  var res;
  try {
    res = syncDayPilotNow();
  } catch (err) {
    res = { ok: false, error: errMessage_(err) };
  }
  return ContentService.createTextOutput(JSON.stringify(res || { ok: false, error: 'No result' }))
    .setMimeType(ContentService.MimeType.JSON);
}

/**
 * Kindle 回報電量：doGet?action=report&key=<CSV_TOKEN>&bat=<0-100>
 * 寫入指令碼屬性 KINDLE_BATTERY 與 KINDLE_SYNCED_AT_MS（伺服器時間）。
 * 成功回傳純文字 OK；金鑰錯誤回傳 Unauthorized；電量不合法回傳 Bad battery。
 */
function codeHandleBatteryReport_(params) {
  var expected = getScriptProps_().getProperty('CSV_TOKEN');
  var provided = String(params.key === null || params.key === undefined ? '' : params.key);
  if (!expected || provided !== String(expected)) {
    return ContentService.createTextOutput('Unauthorized').setMimeType(ContentService.MimeType.TEXT);
  }
  var raw = String(params.bat === null || params.bat === undefined ? '' : params.bat).trim();
  var bat = Number(raw);
  if (!raw || !isFinite(bat) || Math.floor(bat) !== bat || bat < 0 || bat > 100) {
    return ContentService.createTextOutput('Bad battery').setMimeType(ContentService.MimeType.TEXT);
  }
  try {
    var props = getScriptProps_();
    var nowMs = Date.now();
    props.setProperty('KINDLE_BATTERY', String(bat));
    props.setProperty('KINDLE_SYNCED_AT_MS', String(nowMs));
    var reportLog = codeReadKindleLog_(props);
    reportLog.push({
      at: Utilities.formatDate(new Date(nowMs), CODE_TZ_, 'yyyy-MM-dd HH:mm:ss'),
      atMs: nowMs,
      battery: bat
    });
    if (reportLog.length > CODE_KINDLE_LOG_LIMIT_) {
      reportLog = reportLog.slice(reportLog.length - CODE_KINDLE_LOG_LIMIT_);
    }
    props.setProperty('KINDLE_REPORT_LOG', JSON.stringify(reportLog));
    return ContentService.createTextOutput('OK').setMimeType(ContentService.MimeType.TEXT);
  } catch (err) {
    console.error('codeHandleBatteryReport_ failed: ' + (err && err.stack ? err.stack : err));
    return ContentService.createTextOutput('Error').setMimeType(ContentService.MimeType.TEXT);
  }
}

/** 讀取 Kindle 最近回報紀錄（舊→新）；格式錯誤回空陣列。 */
function codeReadKindleLog_(props) {
  try {
    var raw = props.getProperty('KINDLE_REPORT_LOG');
    if (!raw) return [];
    var arr = JSON.parse(raw);
    return Array.isArray(arr) ? arr : [];
  } catch (e) {
    return [];
  }
}

/** Kindle 回報紀錄端點：doGet?action=kindle_log&key=<CSV_TOKEN>（最新在前，最多 20 筆）。 */
function codeServeKindleLog_(params) {
  var expected = getScriptProps_().getProperty('CSV_TOKEN');
  var provided = String(params.key === null || params.key === undefined ? '' : params.key);
  if (!expected || provided !== String(expected)) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'Unauthorized' }))
      .setMimeType(ContentService.MimeType.JSON);
  }
  try {
    var log = codeReadKindleLog_(getScriptProps_()).slice(-CODE_KINDLE_LOG_LIMIT_).reverse();
    return ContentService.createTextOutput(JSON.stringify({ ok: true, log: log }))
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    console.error('codeServeKindleLog_ failed: ' + (err && err.stack ? err.stack : err));
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'Error' }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}

/**
 * 產圖流程讀取 Kindle 狀態：doGet?action=status&key=<CSV_TOKEN>
 * 回傳 JSON：{ ok: true, battery: <0-100 或 null>, syncedAtMs: <毫秒 epoch 或 null> }
 */
function codeServeStatus_(params) {
  var expected = getScriptProps_().getProperty('CSV_TOKEN');
  var provided = String(params.key === null || params.key === undefined ? '' : params.key);
  if (!expected || provided !== String(expected)) {
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'Unauthorized' }))
      .setMimeType(ContentService.MimeType.JSON);
  }
  try {
    var props = getScriptProps_();
    var batRaw = props.getProperty('KINDLE_BATTERY');
    var msRaw = props.getProperty('KINDLE_SYNCED_AT_MS');
    var bat = batRaw === null || batRaw === undefined || batRaw === '' ? null : Number(batRaw);
    var ms = msRaw === null || msRaw === undefined || msRaw === '' ? null : Number(msRaw);
    if (bat === null || isNaN(bat)) bat = null;
    if (ms === null || isNaN(ms)) ms = null;
    return ContentService.createTextOutput(JSON.stringify({ ok: true, battery: bat, syncedAtMs: ms }))
      .setMimeType(ContentService.MimeType.JSON);
  } catch (err) {
    console.error('codeServeStatus_ failed: ' + (err && err.stack ? err.stack : err));
    return ContentService.createTextOutput(JSON.stringify({ ok: false, error: 'Error' }))
      .setMimeType(ContentService.MimeType.JSON);
  }
}

function codeServeCsv_(params) {
  var expected = getScriptProps_().getProperty('CSV_TOKEN');
  var provided = String(params.key === null || params.key === undefined ? '' : params.key);
  if (!expected || provided !== String(expected)) {
    return ContentService.createTextOutput('Unauthorized').setMimeType(ContentService.MimeType.TEXT);
  }
  var which = String(params.sheet || 'tasks').trim().toLowerCase();
  var sheetName = which === 'schedule' ? CODE_SCHEDULE_SHEET_ : (which === 'tasks' ? CODE_TASKS_SHEET_ : '');
  if (!sheetName) {
    return ContentService.createTextOutput('Unknown sheet').setMimeType(ContentService.MimeType.TEXT);
  }
  try {
    var sheet = SpreadsheetApp.getActiveSpreadsheet().getSheetByName(sheetName);
    if (!sheet) throw new Error('找不到 ' + sheetName + ' 工作表，請先執行 Setup.gs 的 setupSheets()');
    var csv = codeSheetToCsv_(sheet, which);
    return ContentService.createTextOutput(csv).setMimeType(ContentService.MimeType.CSV);
  } catch (err) {
    console.error('codeServeCsv_ failed: ' + (err && err.stack ? err.stack : err));
    return ContentService.createTextOutput('Error').setMimeType(ContentService.MimeType.TEXT);
  }
}

/**
 * 將工作表轉成標準 CSV 文字（正確處理引號、逗號、換行；日期轉 YYYY-MM-DD）。
 * Tasks 只輸出 DayPilot ToDo 同步列（id 以 dp_todo_ 開頭）並略過空白列；Schedule 只保留 weekday 1~7（週一～週日）。
 */
function codeSheetToCsv_(sheet, which) {
  var lastRow = sheet.getLastRow();
  var lastCol = Math.max(sheet.getLastColumn(), 1);
  if (lastRow < 1) return '';
  var values = sheet.getRange(1, 1, lastRow, lastCol).getValues();
  var tz = SpreadsheetApp.getActiveSpreadsheet().getSpreadsheetTimeZone() || CODE_TZ_;
  var header = [];
  for (var h = 0; h < values[0].length; h++) {
    header.push(String(values[0][h] === null || values[0][h] === undefined ? '' : values[0][h]).trim().toLowerCase());
  }
  var lines = [codeCsvRow_(values[0], tz)];
  for (var i = 1; i < values.length; i++) {
    var row = values[i];
    if (which === 'tasks') {
      var idCol = header.indexOf('id');
      var taskCol = header.indexOf('task');
      var idVal = idCol >= 0 ? String(row[idCol] === null || row[idCol] === undefined ? '' : row[idCol]).trim() : '';
      var taskVal = taskCol >= 0 ? String(row[taskCol] === null || row[taskCol] === undefined ? '' : row[taskCol]).trim() : '';
      if (!idVal && !taskVal) continue;
      if (!codeIsDayPilotTodoId_(idVal)) continue;
    } else {
      var wd = Number(row[0]);
      if (!(wd >= 1 && wd <= 7) || Math.floor(wd) !== wd) continue;
    }
    lines.push(codeCsvRow_(row, tz));
  }
  return lines.join('\r\n') + '\r\n';
}

function codeCsvRow_(row, tz) {
  var cells = [];
  for (var i = 0; i < row.length; i++) {
    var cell = row[i];
    var s;
    if (cell === null || cell === undefined) s = '';
    else if (Object.prototype.toString.call(cell) === '[object Date]') s = Utilities.formatDate(cell, tz, 'yyyy-MM-dd');
    else if (cell === true) s = 'TRUE';
    else if (cell === false) s = 'FALSE';
    else s = String(cell);
    if (/[",\r\n]/.test(s)) s = '"' + s.replace(/"/g, '""') + '"';
    cells.push(s);
  }
  return cells.join(',');
}

function codeIsDayPilotTodoId_(id) {
  return String(id === null || id === undefined ? '' : id).trim().indexOf(CODE_DAY_PILOT_TODO_ID_PREFIX_) === 0;
}

function readTasks_() {
  var sheet = getTasksSheet_();
  var lastRow = sheet.getLastRow();
  var out = [];
  if (lastRow < 2) return out;

  var lastCol = Math.max(sheet.getLastColumn(), 1);
  var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
  var col = codeHeaderMap_(header);
  var required = ['id', 'date', 'task'];
  for (var r = 0; r < required.length; r++) {
    if (col[required[r]] === undefined) {
      throw new Error('Tasks 標題列缺少 ' + required[r] + ' 欄位，請重新執行 setupSheets()');
    }
  }

  var tz = SpreadsheetApp.getActiveSpreadsheet().getSpreadsheetTimeZone() || CODE_TZ_;
  var values = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();

  for (var i = 0; i < values.length; i++) {
    var row = values[i];
    var id = String(row[col.id] === null || row[col.id] === undefined ? '' : row[col.id]).trim();
    var task = String(row[col.task] === null || row[col.task] === undefined ? '' : row[col.task]).trim();
    var date = codeNormalizeDate_(row[col.date], tz);
    if (!id && !task) continue; // 空白列
    if (!date) continue;

    out.push({
      row: i + 2,
      id: id,
      date: date,
      category: String(col.category !== undefined && row[col.category] !== null && row[col.category] !== undefined
        ? row[col.category] : '').trim(),
      task: task,
      note: String(col.note !== undefined && row[col.note] !== null && row[col.note] !== undefined
        ? row[col.note] : '').trim(),
      done: col.done !== undefined ? codeIsTrue_(row[col.done]) : false
    });
  }
  return out;
}

function readSchedule_() {
  var sheet = getScheduleSheet_();
  var lastRow = sheet.getLastRow();
  var byDay = {};
  for (var d = 1; d <= 7; d++) {
    byDay[d] = { weekday: d, periods: '', items: '' };
  }
  if (lastRow >= 2) {
    var lastCol = Math.max(sheet.getLastColumn(), 3);
    var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
    var col = codeHeaderMap_(header);
    if (col.weekday === undefined || col.periods === undefined || col.items === undefined) {
      throw new Error('Schedule 標題列格式錯誤，請重新執行 setupSheets()');
    }
    var values = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();
    for (var i = 0; i < values.length; i++) {
      var row = values[i];
      var wd = Number(row[col.weekday]);
      if (!(wd >= 1 && wd <= 7) || Math.floor(wd) !== wd) continue;
      byDay[wd] = {
        weekday: wd,
        periods: String(row[col.periods] === null || row[col.periods] === undefined ? '' : row[col.periods]).trim(),
        items: String(row[col.items] === null || row[col.items] === undefined ? '' : row[col.items]).trim()
      };
    }
  }
  return [1, 2, 3, 4, 5, 6, 7].map(function (d) { return byDay[d]; });
}
