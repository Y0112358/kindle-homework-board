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
 */

var CODE_TZ_ = 'Asia/Taipei';
var CODE_KINDLE_LOG_LIMIT_ = 20;
var CODE_BOARD_PREVIEW_CACHE_KEY_ = 'CODE_BOARD_PREVIEW_V1';
var CODE_BOARD_PREVIEW_CACHE_TTL_ = 300;
var CODE_BOARD_PREVIEW_CACHE_MAX_CHARS_ = 90000;
var CODE_TASKS_SHEET_ = 'Tasks';
var CODE_SCHEDULE_SHEET_ = 'Schedule';
var CODE_DAY_PILOT_TODO_ID_PREFIX_ = 'dp_todo_';
var CODE_CATEGORIES_ = ['國語', '數學', '英語', '自然', '社會', '例行', '其他'];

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

    // 容錯：若有人在 Google Sheets 手動新增列而沒有 id，自動補上 UUID（僅供列識別；非 dp_todo_ 不會顯示）。
    codeBackfillMissingIds_(all);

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
 * 新增一筆任務：payload = { date, category, task, note }
 * 後端自動生成 id 並寫入 done = FALSE。date 可為 YYYY-MM-DD、YYYY/MM/DD 或 DAILY。
 */
function addTask(pin, payload) {
  try {
    assertPin_(pin);
    if (!payload || typeof payload !== 'object') throw new Error('參數錯誤');

    var tz = SpreadsheetApp.getActiveSpreadsheet().getSpreadsheetTimeZone() || CODE_TZ_;
    var rawDate = payload.date === null || payload.date === undefined ? '' : String(payload.date).trim();
    if (!rawDate) rawDate = Utilities.formatDate(new Date(), CODE_TZ_, 'yyyy-MM-dd');
    var date = codeNormalizeDate_(rawDate, tz);
    if (date !== 'DAILY' && codeParseDateKey_(date) === null) {
      throw new Error('日期格式須為 YYYY-MM-DD 或 DAILY');
    }

    var category = String(payload.category === null || payload.category === undefined ? '' : payload.category).trim();
    if (!category) category = '其他';
    if (CODE_CATEGORIES_.indexOf(category) === -1) {
      throw new Error('科目不合法，請選擇：' + CODE_CATEGORIES_.join('、'));
    }

    var task = String(payload.task === null || payload.task === undefined ? '' : payload.task)
      .replace(/\r\n?/g, '\n')
      .trim();
    if (!task) throw new Error('請輸入任務內容');
    if (task.length > 500) throw new Error('任務內容過長（最多 500 字）');

    var note = String(payload.note === null || payload.note === undefined ? '' : payload.note)
      .replace(/\s+/g, ' ')
      .trim();
    if (note.length > 200) note = note.slice(0, 200);

    var created = withScriptLock_(function () {
      var sheet = getTasksSheet_();
      var lastCol = Math.max(sheet.getLastColumn(), 1);
      var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
      var col = codeHeaderMap_(header);
      var required = ['id', 'date', 'category', 'task', 'note', 'done'];
      for (var r = 0; r < required.length; r++) {
        if (col[required[r]] === undefined) {
          throw new Error('Tasks 標題列缺少 ' + required[r] + ' 欄位，請重新執行 setupSheets()');
        }
      }

      var id = Utilities.getUuid();
      var row = [];
      for (var c = 0; c < lastCol; c++) row.push('');
      row[col.id] = id;
      row[col.date] = date;
      row[col.category] = category;
      row[col.task] = codePlainText_(task);
      row[col.note] = codePlainText_(note);
      row[col.done] = false;

      // 優先寫入第一個空白列（核取方塊預設的 FALSE 不算資料），讓 setupSheets() 預先插入的
      // F2:F500 核取方塊可直接沿用，資料也會從第 2 列開始累積，而不是被擠到第 501 列之後。
      var nextRow = codeFindFreeTaskRow_(sheet, col, lastCol);

      // 先設純文字格式再寫入，避免 = 開頭的文字被當成公式
      sheet.getRange(nextRow, col.date + 1).setNumberFormat('@');
      sheet.getRange(nextRow, col.task + 1).setNumberFormat('@');
      sheet.getRange(nextRow, col.note + 1).setNumberFormat('@');
      sheet.getRange(nextRow, 1, 1, lastCol).setValues([row]);
      sheet.getRange(nextRow, col.done + 1).insertCheckboxes();

      return { id: id, date: date, category: category, task: task, note: note, done: false };
    });

    return ok_(created);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 依 id 更新既有任務的 date / category / task / note（done 狀態不變）。
 * payload 格式與 addTask 相同：{ date, category, task, note }。
 */
function updateTask(pin, id, payload) {
  try {
    assertPin_(pin);
    id = String(id === null || id === undefined ? '' : id).trim();
    if (!id) throw new Error('缺少任務 id');
    if (!payload || typeof payload !== 'object') throw new Error('參數錯誤');

    var tz = SpreadsheetApp.getActiveSpreadsheet().getSpreadsheetTimeZone() || CODE_TZ_;
    var rawDate = payload.date === null || payload.date === undefined ? '' : String(payload.date).trim();
    if (!rawDate) throw new Error('請選擇日期');
    var date = codeNormalizeDate_(rawDate, tz);
    if (date !== 'DAILY' && codeParseDateKey_(date) === null) {
      throw new Error('日期格式須為 YYYY-MM-DD 或 DAILY');
    }

    var category = String(payload.category === null || payload.category === undefined ? '' : payload.category).trim();
    if (!category) category = '其他';
    if (CODE_CATEGORIES_.indexOf(category) === -1) {
      throw new Error('科目不合法，請選擇：' + CODE_CATEGORIES_.join('、'));
    }

    var task = String(payload.task === null || payload.task === undefined ? '' : payload.task)
      .replace(/\r\n?/g, '\n')
      .trim();
    if (!task) throw new Error('請輸入任務內容');
    if (task.length > 500) throw new Error('任務內容過長（最多 500 字）');

    var note = String(payload.note === null || payload.note === undefined ? '' : payload.note)
      .replace(/\s+/g, ' ')
      .trim();
    if (note.length > 200) note = note.slice(0, 200);

    var updated = withScriptLock_(function () {
      var sheet = getTasksSheet_();
      var col = codeTasksHeaderColumns_(sheet);
      var lastRow = sheet.getLastRow();
      if (lastRow < 2) throw new Error('找不到任務');
      var ids = sheet.getRange(2, col.id + 1, lastRow - 1, 1).getValues();
      for (var i = 0; i < ids.length; i++) {
        var rowId = String(ids[i][0] === null || ids[i][0] === undefined ? '' : ids[i][0]).trim();
        if (rowId === id) {
          var row = i + 2;
          sheet.getRange(row, col.date + 1).setNumberFormat('@').setValue(date);
          if (col.category !== undefined) sheet.getRange(row, col.category + 1).setValue(category);
          sheet.getRange(row, col.task + 1).setNumberFormat('@').setValue(codePlainText_(task));
          if (col.note !== undefined) {
            sheet.getRange(row, col.note + 1).setNumberFormat('@').setValue(codePlainText_(note));
          }
          return { id: id, date: date, category: category, task: task, note: note };
        }
      }
      throw new Error('找不到任務（可能已被刪除）');
    });

    return ok_(updated);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 只更新任務文字（Keep 式清單行內改名），保留 date / category / note / done 不變。
 */
function renameTask(pin, id, task) {
  try {
    assertPin_(pin);
    id = String(id === null || id === undefined ? '' : id).trim();
    if (!id) throw new Error('缺少任務 id');
    var text = String(task === null || task === undefined ? '' : task)
      .replace(/\r\n?/g, '\n')
      .trim();
    if (!text) throw new Error('請輸入任務內容');
    if (text.length > 500) throw new Error('任務內容過長（最多 500 字）');

    var updated = withScriptLock_(function () {
      var sheet = getTasksSheet_();
      var col = codeTasksHeaderColumns_(sheet);
      var lastRow = sheet.getLastRow();
      if (lastRow < 2) throw new Error('找不到任務');
      var ids = sheet.getRange(2, col.id + 1, lastRow - 1, 1).getValues();
      for (var i = 0; i < ids.length; i++) {
        var rowId = String(ids[i][0] === null || ids[i][0] === undefined ? '' : ids[i][0]).trim();
        if (rowId === id) {
          var row = i + 2;
          sheet.getRange(row, col.task + 1).setNumberFormat('@').setValue(codePlainText_(text));
          return { id: id, task: text };
        }
      }
      throw new Error('找不到任務（可能已被刪除）');
    });

    return ok_(updated);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 依 id 切換（或設定）該列的 done 狀態。
 * done 省略時改為反轉目前狀態；有給值時以 boolean 寫入。
 */
function toggleTask(pin, id, done) {
  try {
    assertPin_(pin);
    id = String(id === null || id === undefined ? '' : id).trim();
    if (!id) throw new Error('缺少任務 id');

    var result = withScriptLock_(function () {
      var sheet = getTasksSheet_();
      var col = codeTasksHeaderColumns_(sheet);
      var lastRow = sheet.getLastRow();
      if (lastRow < 2) throw new Error('找不到任務');

      var ids = sheet.getRange(2, col.id + 1, lastRow - 1, 1).getValues();
      for (var i = 0; i < ids.length; i++) {
        if (String(ids[i][0]).trim() === id) {
          var row = i + 2;
          var cell = sheet.getRange(row, col.done + 1);
          var newDone;
          if (done === undefined || done === null) {
            newDone = !codeIsTrue_(cell.getValue());
          } else {
            newDone = codeIsTrue_(done);
          }
          cell.setValue(newDone);
          return { id: id, done: newDone };
        }
      }
      throw new Error('找不到任務（可能已被刪除）');
    });

    return ok_(result);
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
 * 依 id 刪除該列。
 */
function deleteTask(pin, id) {
  try {
    assertPin_(pin);
    id = String(id === null || id === undefined ? '' : id).trim();
    if (!id) throw new Error('缺少任務 id');

    var result = withScriptLock_(function () {
      var sheet = getTasksSheet_();
      var col = codeTasksHeaderColumns_(sheet);
      var lastRow = sheet.getLastRow();
      if (lastRow < 2) throw new Error('找不到任務');

      var ids = sheet.getRange(2, col.id + 1, lastRow - 1, 1).getValues();
      for (var i = 0; i < ids.length; i++) {
        if (String(ids[i][0]).trim() === id) {
          sheet.deleteRow(i + 2);
          return { id: id, deleted: true };
        }
      }
      throw new Error('找不到任務（可能已被刪除）');
    });

    return ok_(result);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 更新指定星期幾（1~7，週一～週日）的當日行程（periods 欄，每行一項）與攜帶物品；找不到該 weekday 列時自動新增。
 */
function updateSchedule(pin, weekday, periods, items) {
  try {
    assertPin_(pin);
    var wd = Number(weekday);
    if (!(wd >= 1 && wd <= 7) || Math.floor(wd) !== wd) {
      throw new Error('weekday 必須是 1～7 的整數');
    }

    var p = codePlainText_(
      String(periods === null || periods === undefined ? '' : periods).replace(/\r\n?/g, '\n').trim()
    );
    var it = codePlainText_(
      String(items === null || items === undefined ? '' : items).replace(/\r\n?/g, '\n').trim()
    );
    if (p.length > 300) throw new Error('行程內容過長（最多 300 字）');
    if (it.length > 300) throw new Error('攜帶物品過長（最多 300 字）');

    var saved = withScriptLock_(function () {
      var sheet = getScheduleSheet_();
      var lastRow = sheet.getLastRow();
      var lastCol = Math.max(sheet.getLastColumn(), 3);
      var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
      var col = codeHeaderMap_(header);
      if (col.weekday === undefined || col.periods === undefined || col.items === undefined) {
        throw new Error('Schedule 標題列格式錯誤，請重新執行 setupSheets()');
      }

      var targetRow = -1;
      if (lastRow >= 2) {
        var wdVals = sheet.getRange(2, col.weekday + 1, lastRow - 1, 1).getValues();
        for (var i = 0; i < wdVals.length; i++) {
          if (Number(wdVals[i][0]) === wd) {
            targetRow = i + 2;
            break;
          }
        }
      }
      if (targetRow === -1) {
        targetRow = Math.max(lastRow + 1, 2);
        sheet.getRange(targetRow, col.weekday + 1).setValue(wd);
        sheet.getRange(targetRow, col.weekday + 1).setNumberFormat('0');
      }
      sheet.getRange(targetRow, col.periods + 1).setNumberFormat('@').setValue(p);
      sheet.getRange(targetRow, col.items + 1).setNumberFormat('@').setValue(it);

      return { weekday: wd, periods: p, items: it };
    });

    return ok_(saved);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 一次更新整週（weekday 1~7，週一～週日）的行程：rows = [{ weekday, periods, items }, ...]。
 * periods 為當日行程文字（每行一項，沿用既有 Sheet 欄位名稱）。
 * 只更新傳入的 weekday；找不到該 weekday 列時自動新增。回傳已儲存的 rows。
 */
function updateScheduleWeek(pin, rows) {
  try {
    assertPin_(pin);
    if (!Array.isArray(rows) || !rows.length) throw new Error('參數錯誤');

    var clean = {};
    for (var i = 0; i < rows.length; i++) {
      var item = rows[i] || {};
      var wd = Number(item.weekday);
      if (!(wd >= 1 && wd <= 7) || Math.floor(wd) !== wd) {
        throw new Error('weekday 必須是 1～7 的整數');
      }
      var p = codePlainText_(
        String(item.periods === null || item.periods === undefined ? '' : item.periods)
          .replace(/\r\n?/g, '\n').trim()
      );
      var it = codePlainText_(
        String(item.items === null || item.items === undefined ? '' : item.items)
          .replace(/\r\n?/g, '\n').trim()
      );
      if (p.length > 300) throw new Error('第 ' + wd + ' 天的行程內容過長（最多 300 字）');
      if (it.length > 300) throw new Error('第 ' + wd + ' 天的攜帶物品過長（最多 300 字）');
      clean[wd] = { weekday: wd, periods: p, items: it };
    }

    var saved = withScriptLock_(function () {
      var sheet = getScheduleSheet_();
      var lastRow = sheet.getLastRow();
      var lastCol = Math.max(sheet.getLastColumn(), 3);
      var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
      var col = codeHeaderMap_(header);
      if (col.weekday === undefined || col.periods === undefined || col.items === undefined) {
        throw new Error('Schedule 標題列格式錯誤，請重新執行 setupSheets()');
      }

      var rowByWd = {};
      if (lastRow >= 2) {
        var wdVals = sheet.getRange(2, col.weekday + 1, lastRow - 1, 1).getValues();
        for (var r = 0; r < wdVals.length; r++) {
          var w = Number(wdVals[r][0]);
          if (w >= 1 && w <= 7 && rowByWd[w] === undefined) rowByWd[w] = r + 2;
        }
      }
      var nextRow = Math.max(lastRow + 1, 2);
      var out = [];
      for (var day = 1; day <= 7; day++) {
        if (!clean[day]) continue;
        var targetRow = rowByWd[day];
        if (targetRow === undefined) {
          targetRow = nextRow++;
          sheet.getRange(targetRow, col.weekday + 1).setValue(day);
          sheet.getRange(targetRow, col.weekday + 1).setNumberFormat('0');
          rowByWd[day] = targetRow;
        }
        sheet.getRange(targetRow, col.periods + 1).setNumberFormat('@').setValue(clean[day].periods);
        sheet.getRange(targetRow, col.items + 1).setNumberFormat('@').setValue(clean[day].items);
        out.push({ weekday: day, periods: clean[day].periods, items: clean[day].items });
      }
      return out;
    });

    return ok_(saved);
  } catch (err) {
    return fail_(errMessage_(err));
  }
}

/**
 * 一次更新整週（weekday 1~7）的「必帶物品」（items）欄，不改動 DayPilot 同步的 periods（行程）。
 * rows = [{ weekday, items }, ...]；缺少的 weekday 列且 items 非空時自動新增。
 */
function updateScheduleItemsWeek(pin, rows) {
  try {
    assertPin_(pin);
    if (!Array.isArray(rows) || !rows.length) throw new Error('參數錯誤');

    var clean = {};
    for (var i = 0; i < rows.length; i++) {
      var item = rows[i] || {};
      var wd = Number(item.weekday);
      if (!(wd >= 1 && wd <= 7) || Math.floor(wd) !== wd) {
        throw new Error('weekday 必須是 1～7 的整數');
      }
      var it = codePlainText_(
        String(item.items === null || item.items === undefined ? '' : item.items)
          .replace(/\s+/g, ' ').trim()
      );
      if (it.length > 300) throw new Error('第 ' + wd + ' 天的攜帶物品過長（最多 300 字）');
      clean[wd] = it;
    }

    var saved = withScriptLock_(function () {
      var sheet = getScheduleSheet_();
      var lastRow = sheet.getLastRow();
      var lastCol = Math.max(sheet.getLastColumn(), 3);
      var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
      var col = codeHeaderMap_(header);
      if (col.weekday === undefined || col.items === undefined) {
        throw new Error('Schedule 標題列格式錯誤，請重新執行 setupSheets()');
      }

      var rowByWd = {};
      var existingItems = {};
      if (lastRow >= 2) {
        var values = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();
        for (var r = 0; r < values.length; r++) {
          var w = Number(values[r][col.weekday]);
          if (w >= 1 && w <= 7 && rowByWd[w] === undefined) {
            rowByWd[w] = r + 2;
            existingItems[w] = String(values[r][col.items] === null || values[r][col.items] === undefined ? '' : values[r][col.items]).trim();
          }
        }
      }

      var nextRow = Math.max(lastRow + 1, 2);
      var out = [];
      for (var day = 1; day <= 7; day++) {
        if (!Object.prototype.hasOwnProperty.call(clean, String(day))) continue;
        var items = clean[day];
        var targetRow = rowByWd[day];
        if (targetRow === undefined) {
          if (!items) {
            out.push({ weekday: day, items: '' });
            continue;
          }
          targetRow = nextRow++;
          sheet.getRange(targetRow, col.weekday + 1).setNumberFormat('0').setValue(day);
          if (col.periods !== undefined) {
            sheet.getRange(targetRow, col.periods + 1).setNumberFormat('@').setValue('');
          }
          rowByWd[day] = targetRow;
          existingItems[day] = '';
        }
        if (existingItems[day] !== items) {
          sheet.getRange(targetRow, col.items + 1).setNumberFormat('@').setValue(items);
          existingItems[day] = items;
        }
        out.push({ weekday: day, items: items });
      }
      return out;
    });

    return ok_(saved);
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
      return ok_({ triggered: true, status: code, workflow: workflow, ref: ref });
    }
    var body = '';
    try {
      body = res.getContentText() || '';
    } catch (e) {
      body = '';
    }
    if (body.length > 200) body = body.slice(0, 200) + '…';
    throw new Error('GitHub API 回應 ' + code + (body ? '：' + body : ''));
  } catch (err) {
    return fail_(errMessage_(err));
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

function codeTaskRank_(task, todayKey) {
  if (task.date === 'DAILY') return 2;
  var key = codeParseDateKey_(task.date);
  if (key === null) return 3;
  if (key < todayKey) return 0;
  if (key === todayKey) return 1;
  return 3;
}

/**
 * 防止文字被 Google Sheets 當成公式（開頭為 = 時加上單引號前綴）。
 * 呼叫端已將目標儲存格設為純文字格式 '@'。
 */
function codePlainText_(s) {
  if (!s) return '';
  return /^=/.test(s) ? "'" + s : s;
}

/**
 * 找出 Tasks 第一個可寫入的空白列：id 與 task 欄皆為空（核取方塊的 FALSE 不算資料）。
 * 找不到時回傳最後一列 + 1。
 */
function codeFindFreeTaskRow_(sheet, col, lastCol) {
  var lastRow = sheet.getLastRow();
  if (lastRow < 2) return 2;
  var values = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();
  for (var i = 0; i < values.length; i++) {
    var idVal = String(values[i][col.id] === null || values[i][col.id] === undefined ? '' : values[i][col.id]).trim();
    var taskVal = String(values[i][col.task] === null || values[i][col.task] === undefined ? '' : values[i][col.task]).trim();
    if (!idVal && !taskVal) return i + 2;
  }
  return lastRow + 1;
}

/* =====================================================================
 * 唯讀 CSV 端點（doGet?action=csv，供 GitHub Actions 產圖引擎使用）
 * ===================================================================== */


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
      last_weather_warn: props.getProperty('DAY_PILOT_LAST_WEATHER_WARN') || ''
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

/**
 * 為缺少 id 的任務列補上 UUID（例如使用者直接在 Google Sheets 手動新增）。
 * 取不到鎖時放棄，下次讀取再補。
 */
function codeBackfillMissingIds_(tasks) {
  var missing = [];
  for (var i = 0; i < tasks.length; i++) {
    if (!tasks[i].id && tasks[i].task) missing.push(tasks[i]);
  }
  if (!missing.length) return;

  var lock = LockService.getScriptLock();
  if (!lock.tryLock(5000)) return;
  try {
    var sheet = getTasksSheet_();
    var lastCol = Math.max(sheet.getLastColumn(), 1);
    var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
    var col = codeHeaderMap_(header);
    if (col.id === undefined) return;
    for (var m = 0; m < missing.length; m++) {
      var newId = Utilities.getUuid();
      var cell = sheet.getRange(missing[m].row, col.id + 1);
      cell.setNumberFormat('@').setValue(newId);
      missing[m].id = newId;
    }
  } finally {
    lock.releaseLock();
  }
}
