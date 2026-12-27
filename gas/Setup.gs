/**
 * Setup.gs — Kindle 作業看板：一鍵初始化試算表
 *
 * 綁定於 Google Sheets 的容器式 Apps Script。重新整理試算表後會出現「看板管理」自訂選單：
 *   ① 初始化／重設工作表      → setupSheets()
 *   ② 安裝每日 00:05 重置排程 → installDailyTrigger()
 *   ▶ 立即執行每日重置        → resetDailyTasks()
 *   ✕ 移除每日重置排程        → removeDailyTrigger()
 *   ⟳ 立即同步 DayPilot 行程  → syncDayPilotNow()（DayPilotSync.gs）
 *   ③ 安裝 DayPilot 每 15 分鐘同步 → installDayPilotSyncTrigger()（DayPilotSync.gs）
 *   ✕ 移除 DayPilot 自動同步   → removeDayPilotSyncTrigger()（DayPilotSync.gs）
 *
 * setupSheets() 可重複執行（idempotent）：只校正標題列、格式、驗證與條件式格式，
 * 不會清除既有的資料列。
 *
 * 指令碼屬性（專案設定 → 指令碼屬性）可選設定：
 *   ARCHIVE_AFTER_DAYS = 14   已完成的歷史任務超過 N 天後自動刪除（設為 0 或 off 可停用）
 *   DayPilot 同步需要的 DAY_PILOT_* 屬性見 DayPilotSync.gs 檔頭
 */

var BOARD_TZ_ = 'Asia/Taipei';
var BOARD_TASKS_SHEET_ = 'Tasks';
var BOARD_SCHEDULE_SHEET_ = 'Schedule';

var BOARD_CATEGORIES_ = ['國語', '數學', '英語', '自然', '社會', '例行', '其他'];

var BOARD_TASKS_HEADERS_ = ['id', 'date', 'category', 'task', 'note', 'done'];
var BOARD_TASKS_WIDTHS_ = [80, 115, 90, 280, 160, 65];

var BOARD_SCHEDULE_HEADERS_ = ['weekday', 'periods', 'items'];
var BOARD_SCHEDULE_WIDTHS_ = [80, 360, 240];

// 樣式／數字格式套用的列數（資料驗證依規格套用到第 500 列）
var BOARD_TASKS_FORMAT_ROWS_ = 1000;
var BOARD_SCHEDULE_FORMAT_ROWS_ = 50;
var BOARD_VALIDATION_LAST_ROW_ = 500;

var BOARD_ARCHIVE_DEFAULT_DAYS_ = 14;

/**
 * 建立自訂選單（每次開啟試算表時由 Google Sheets 自動呼叫）。
 */
function onOpen() {
  SpreadsheetApp.getUi()
    .createMenu('看板管理')
    .addItem('① 初始化／重設工作表', 'setupSheets')
    .addItem('② 安裝每日 00:05 重置排程', 'installDailyTrigger')
    .addSeparator()
    .addItem('▶ 立即執行每日重置', 'resetDailyTasks')
    .addItem('✕ 移除每日重置排程', 'removeDailyTrigger')
    .addSeparator()
    .addItem('⟳ 立即同步 DayPilot 行程', 'syncDayPilotNow')
    .addItem('③ 安裝 DayPilot 每 15 分鐘同步', 'installDayPilotSyncTrigger')
    .addItem('✕ 移除 DayPilot 自動同步', 'removeDayPilotSyncTrigger')
    .addToUi();
}

/**
 * 一次完成「初始化工作表 + 安裝每日重置排程 + 安裝 DayPilot 自動同步排程」。
 * （DayPilot 指令碼屬性尚未設定時，同步觸發器會自動跳過，不會報錯）
 */
function setupAll() {
  var sheets = setupSheets();
  var daily = installDailyTrigger();
  var dayPilot = installDayPilotSyncTrigger();
  return {
    ok: true,
    sheets: sheets && sheets.sheets,
    triggerId: daily && daily.triggerId,
    dayPilotTriggerId: dayPilot && dayPilot.triggerId
  };
}

/**
 * 建立／重設 Tasks 與 Schedule 工作表：
 *   - 標題列、凍結第 1 列、欄寬
 *   - 標題樣式（#2C3E50 底、白色粗體 11pt、置中）
 *   - 資料列隔行變色（LIGHT_GREY）、字體 Noto Sans TC 10pt
 *   - task / periods 自動換行、date 欄純文字 @
 *   - 科目下拉選單、done 核取方塊
 *   - 條件式格式：已完成整列灰底＋灰字＋刪除線；DAILY 日期欄淺藍標記
 */
function setupSheets() {
  var ss = SpreadsheetApp.getActiveSpreadsheet();

  // 讓試算表時區與台灣時間一致（影響日期顯示與觸發器預設時區）
  try {
    if (ss.getSpreadsheetTimeZone() !== BOARD_TZ_) {
      ss.setSpreadsheetTimeZone(BOARD_TZ_);
    }
  } catch (e) {
    // 少數受管理的試算表不允許變更時區，忽略即可（觸發器本身已指定 inTimezone）
  }

  var tasks = setupEnsureSheet_(ss, BOARD_TASKS_SHEET_, BOARD_TASKS_HEADERS_);
  var schedule = setupEnsureSheet_(ss, BOARD_SCHEDULE_SHEET_, BOARD_SCHEDULE_HEADERS_);

  setupTasksSheet_(tasks);
  setupScheduleSheet_(schedule);

  try {
    ss.toast('Tasks 與 Schedule 工作表已初始化完成', '看板管理', 5);
  } catch (e) {
    // 從編輯器或觸發器執行時沒有 UI，忽略
  }
  return { ok: true, sheets: [tasks.getName(), schedule.getName()] };
}

/**
 * 安裝每天台灣時間 00:05 執行的時間驅動觸發器（先移除舊的，避免重複）。
 * 註：Apps Script 的 nearMinute() 會在指定分鐘前後 15 分鐘內隨機微調，
 *     實際執行時間會落在 00:00～00:20 之間，屬 Google 官方負載平衡機制。
 */
function installDailyTrigger() {
  removeDailyTrigger();
  var trigger = ScriptApp.newTrigger('resetDailyTasks')
    .timeBased()
    .everyDays(1)
    .atHour(0)
    .nearMinute(5)
    .inTimezone(BOARD_TZ_)
    .create();
  return { ok: true, triggerId: trigger.getUniqueId() };
}

/**
 * 移除所有 resetDailyTasks 的觸發器。
 */
function removeDailyTrigger() {
  var removed = 0;
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === 'resetDailyTasks') {
      ScriptApp.deleteTrigger(triggers[i]);
      removed++;
    }
  }
  return { ok: true, removed: removed };
}

/**
 * 每日重置（由觸發器呼叫，也可從選單手動執行）：
 *   1. 將所有 date == "DAILY" 的列位，其 done 重設為 FALSE（DayPilot ToDo 同步列 dp_todo_ 除外）。
 *   2. （選配）刪除超過 ARCHIVE_AFTER_DAYS 天（預設 14 天）且 done == TRUE 的歷史任務。
 *      DAILY 列不列入封存；設 ARCHIVE_AFTER_DAYS = 0 或 off 可停用。
 */
function resetDailyTasks() {
  var lock = LockService.getScriptLock();
  if (!lock.tryLock(15000)) {
    return { ok: false, error: '系統忙碌中，請稍後再試' };
  }
  try {
    var ss = SpreadsheetApp.getActiveSpreadsheet();
    var sheet = ss.getSheetByName(BOARD_TASKS_SHEET_);
    if (!sheet) {
      return { ok: false, error: '找不到 Tasks 工作表，請先執行 setupSheets()' };
    }
    var lastRow = sheet.getLastRow();
    if (lastRow < 2) {
      return { ok: true, data: { dailyReset: 0, archived: 0 } };
    }

    var lastCol = Math.max(sheet.getLastColumn(), BOARD_TASKS_HEADERS_.length);
    var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
    var col = setupHeaderMap_(header);
    if (col.date === undefined || col.done === undefined) {
      return { ok: false, error: 'Tasks 標題列缺少 date 或 done 欄位，請重新執行 setupSheets()' };
    }

    var tz = ss.getSpreadsheetTimeZone() || BOARD_TZ_;
    var values = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();
    var archiveDays = setupArchiveDays_();
    var cutoffKey = archiveDays > 0
      ? setupDateKeyFromDate_(new Date(Date.now() - archiveDays * 86400000), BOARD_TZ_)
      : null;

    var rowsToReset = [];
    var rowsToArchive = [];

    for (var i = 0; i < values.length; i++) {
      var rowNum = i + 2;
      var rawDate = values[i][col.date];
      var done = setupIsTrue_(values[i][col.done]);
      var dateStr;
      if (Object.prototype.toString.call(rawDate) === '[object Date]') {
        dateStr = Utilities.formatDate(rawDate, tz, 'yyyy-MM-dd');
      } else {
        dateStr = String(rawDate === null || rawDate === undefined ? '' : rawDate).trim();
      }

      var idVal = col.id !== undefined
        ? String(values[i][col.id] === null || values[i][col.id] === undefined ? '' : values[i][col.id]).trim()
        : '';
      var isDayPilotTodo = idVal.indexOf('dp_todo_') === 0;

      if (/^daily$/i.test(dateStr)) {
        if (done && !isDayPilotTodo) rowsToReset.push(rowNum);
        continue; // DAILY 例行不列入歷史封存；DayPilot ToDo 不重置（完成狀態由 DayPilot 管理）
      }

      if (archiveDays > 0 && done) {
        var key = setupDateKeyFromValue_(dateStr);
        if (key !== null && key < cutoffKey) rowsToArchive.push(rowNum);
      }
    }

    // 1) 重設 DAILY 的 done = FALSE
    for (var r = 0; r < rowsToReset.length; r++) {
      sheet.getRange(rowsToReset[r], col.done + 1).setValue(false);
    }

    // 2) 由下往上刪除已完成的過期任務（避免列號位移）
    rowsToArchive.sort(function (a, b) { return b - a; });
    var idx = 0;
    while (idx < rowsToArchive.length) {
      var endRow = rowsToArchive[idx];
      var startRow = endRow;
      while (idx + 1 < rowsToArchive.length && rowsToArchive[idx + 1] === startRow - 1) {
        idx++;
        startRow--;
      }
      sheet.deleteRows(startRow, endRow - startRow + 1);
      idx++;
    }

    var summary = { dailyReset: rowsToReset.length, archived: rowsToArchive.length, archiveDays: archiveDays };
    console.log('resetDailyTasks: ' + JSON.stringify(summary));
    return { ok: true, data: summary };
  } catch (err) {
    console.error('resetDailyTasks failed: ' + (err && err.stack ? err.stack : err));
    return { ok: false, error: err && err.message ? err.message : String(err) };
  } finally {
    lock.releaseLock();
  }
}

/* =====================================================================
 * 內部輔助函式
 * ===================================================================== */

function setupEnsureSheet_(ss, name, headers) {
  var sheet = ss.getSheetByName(name);
  if (!sheet) {
    sheet = ss.insertSheet(name);
  }
  // 只校正標題列，不動既有資料列
  var headerRange = sheet.getRange(1, 1, 1, headers.length);
  headerRange.setNumberFormat('@'); // 先設純文字，避免標題被自動轉型
  headerRange.setValues([headers]);
  sheet.setFrozenRows(1);
  return sheet;
}

function setupTasksSheet_(sheet) {
  if (sheet.getMaxRows() < BOARD_TASKS_FORMAT_ROWS_) {
    sheet.insertRowsAfter(sheet.getMaxRows(), BOARD_TASKS_FORMAT_ROWS_ - sheet.getMaxRows());
  }

  // 欄寬
  for (var c = 0; c < BOARD_TASKS_WIDTHS_.length; c++) {
    sheet.setColumnWidth(c + 1, BOARD_TASKS_WIDTHS_[c]);
  }

  setupStyleHeader_(sheet, BOARD_TASKS_HEADERS_.length);

  // 清除舊的隔行變色，重新套用（重複執行不會累積）
  var oldBandings = sheet.getBandings();
  for (var b = 0; b < oldBandings.length; b++) {
    oldBandings[b].remove();
  }

  // 資料列樣式：Noto Sans TC 10pt
  var dataRange = sheet.getRange(2, 1, BOARD_TASKS_FORMAT_ROWS_ - 1, BOARD_TASKS_HEADERS_.length);
  dataRange
    .setFontFamily('Noto Sans TC')
    .setFontSize(10)
    .setVerticalAlignment('middle');
  dataRange.applyRowBanding(SpreadsheetApp.BandingTheme.LIGHT_GREY, false, false);

  // task（D 欄）與 note（E 欄）自動換行（規格要求 task；note 換行可讓手動輸入的長備註完整顯示）
  sheet.getRange(2, 4, BOARD_TASKS_FORMAT_ROWS_ - 1, 1).setWrap(true);
  sheet.getRange(2, 5, BOARD_TASKS_FORMAT_ROWS_ - 1, 1).setWrap(true);

  // date 欄強制純文字，避免 12/21 被自動轉成日期
  sheet.getRange('B2:B' + BOARD_TASKS_FORMAT_ROWS_).setNumberFormat('@');

  // 科目下拉選單 C2:C500
  var categoryRule = SpreadsheetApp.newDataValidation()
    .requireValueInList(BOARD_CATEGORIES_, true)
    .setAllowInvalid(false)
    .setHelpText('請選擇科目：' + BOARD_CATEGORIES_.join('、'))
    .build();
  sheet.getRange('C2:C' + BOARD_VALIDATION_LAST_ROW_).setDataValidation(categoryRule);

  // done 欄核取方塊 F2:F500
  sheet.getRange('F2:F' + BOARD_VALIDATION_LAST_ROW_).insertCheckboxes();

  // 條件式格式
  var doneRule = SpreadsheetApp.newConditionalFormatRule()
    .whenFormulaSatisfied('=$F2=TRUE')
    .setBackground('#EFEFEF')
    .setFontColor('#888888')
    .setStrikethrough(true)
    .setRanges([sheet.getRange('A2:F' + BOARD_VALIDATION_LAST_ROW_)])
    .build();
  var dailyRule = SpreadsheetApp.newConditionalFormatRule()
    .whenFormulaSatisfied('=$B2="DAILY"')
    .setBackground('#E3F2FD')
    .setRanges([sheet.getRange('B2:B' + BOARD_VALIDATION_LAST_ROW_)])
    .build();
  sheet.setConditionalFormatRules([doneRule, dailyRule]);
}

function setupScheduleSheet_(sheet) {
  if (sheet.getMaxRows() < BOARD_SCHEDULE_FORMAT_ROWS_) {
    sheet.insertRowsAfter(sheet.getMaxRows(), BOARD_SCHEDULE_FORMAT_ROWS_ - sheet.getMaxRows());
  }

  // 先補上缺少的 weekday 1~7 列（全新工作表會自動填入 1~7，週一～週日）
  setupEnsureWeekdays_(sheet);

  for (var c = 0; c < BOARD_SCHEDULE_WIDTHS_.length; c++) {
    sheet.setColumnWidth(c + 1, BOARD_SCHEDULE_WIDTHS_[c]);
  }

  setupStyleHeader_(sheet, BOARD_SCHEDULE_HEADERS_.length);

  var oldBandings = sheet.getBandings();
  for (var b = 0; b < oldBandings.length; b++) {
    oldBandings[b].remove();
  }

  var dataRange = sheet.getRange(2, 1, BOARD_SCHEDULE_FORMAT_ROWS_ - 1, BOARD_SCHEDULE_HEADERS_.length);
  dataRange
    .setFontFamily('Noto Sans TC')
    .setFontSize(10)
    .setVerticalAlignment('middle');
  dataRange.applyRowBanding(SpreadsheetApp.BandingTheme.LIGHT_GREY, false, false);

  // periods（B 欄，現作為每日行程：每行一項）自動換行；items（C 欄）也換行以完整顯示長清單
  sheet.getRange(2, 2, BOARD_SCHEDULE_FORMAT_ROWS_ - 1, 1).setWrap(true);
  sheet.getRange(2, 3, BOARD_SCHEDULE_FORMAT_ROWS_ - 1, 1).setWrap(true);

  // weekday 整數格式與 1~7 驗證
  var weekdayRange = sheet.getRange(2, 1, BOARD_SCHEDULE_FORMAT_ROWS_ - 1, 1);
  weekdayRange.setNumberFormat('0').setHorizontalAlignment('center');
  var weekdayRule = SpreadsheetApp.newDataValidation()
    .requireNumberBetween(1, 7)
    .setAllowInvalid(false)
    .setHelpText('weekday 必須是 1~7 的整數（1=週一 … 7=週日）')
    .build();
  weekdayRange.setDataValidation(weekdayRule);
}

function setupStyleHeader_(sheet, numCols) {
  sheet.getRange(1, 1, 1, numCols)
    .setBackground('#2C3E50')
    .setFontColor('#FFFFFF')
    .setFontWeight('bold')
    .setFontSize(11)
    .setFontFamily('Noto Sans TC')
    .setHorizontalAlignment('center')
    .setVerticalAlignment('middle');
  sheet.setFrozenRows(1);
  sheet.setRowHeight(1, 32);
}

function setupEnsureWeekdays_(sheet) {
  var lastRow = sheet.getLastRow();
  var existing = {};
  if (lastRow >= 2) {
    var values = sheet.getRange(2, 1, lastRow - 1, 1).getValues();
    for (var i = 0; i < values.length; i++) {
      var wd = Number(values[i][0]);
      if (wd >= 1 && wd <= 7 && Math.floor(wd) === wd) existing[wd] = true;
    }
  }
  var missing = [];
  for (var d = 1; d <= 7; d++) {
    if (!existing[d]) missing.push([d]);
  }
  if (missing.length) {
    sheet.getRange(lastRow + 1, 1, missing.length, 1).setValues(missing);
  }
}

function setupHeaderMap_(headerRow) {
  var map = {};
  for (var i = 0; i < headerRow.length; i++) {
    var key = String(headerRow[i] === null || headerRow[i] === undefined ? '' : headerRow[i])
      .trim()
      .toLowerCase();
    if (key && map[key] === undefined) map[key] = i;
  }
  return map;
}

function setupIsTrue_(value) {
  if (value === true) return true;
  if (typeof value === 'string') {
    var s = value.trim().toLowerCase();
    return s === 'true' || s === 'yes';
  }
  return false;
}

function setupDateKeyFromValue_(value) {
  var s = String(value === null || value === undefined ? '' : value).trim();
  var m = s.match(/^(\d{4})[-\/](\d{1,2})[-\/](\d{1,2})$/);
  if (!m) return null;
  var y = Number(m[1]);
  var mo = Number(m[2]);
  var d = Number(m[3]);
  var dt = new Date(Date.UTC(y, mo - 1, d));
  if (dt.getUTCFullYear() !== y || dt.getUTCMonth() !== mo - 1 || dt.getUTCDate() !== d) return null;
  return y * 10000 + mo * 100 + d;
}

function setupDateKeyFromDate_(dt, tz) {
  var parts = Utilities.formatDate(dt, tz || BOARD_TZ_, 'yyyy-MM-dd').split('-');
  return Number(parts[0]) * 10000 + Number(parts[1]) * 100 + Number(parts[2]);
}

function setupArchiveDays_() {
  var raw = PropertiesService.getScriptProperties().getProperty('ARCHIVE_AFTER_DAYS');
  if (raw === null || raw === undefined || String(raw).trim() === '') return BOARD_ARCHIVE_DEFAULT_DAYS_;
  var s = String(raw).trim().toLowerCase();
  if (s === 'off' || s === 'false' || s === 'no') return 0;
  var n = Number(s);
  if (!isFinite(n) || n < 0) return BOARD_ARCHIVE_DEFAULT_DAYS_;
  return Math.floor(n);
}
