/**
 * DayPilotSync.gs 的本機測試（Node.js，不需要 Apps Script 環境）
 *
 * 執行：node tests/daypilot_sync_test.js
 *
 * 用假的 Utilities / PropertiesService / SpreadsheetApp / UrlFetchApp 載入
 * gas/Code.gs、gas/Setup.gs、gas/DayPilotSync.gs，驗證：
 *   1. DayPilot 存檔 → 看板 desired 的轉換規則（排除預設、無法完成、跨週髒資料、
 *      完成判定走 completedLog、分類對應、行程時間排序）
 *   2. dpApplyDesired_ 寫入 Tasks / Schedule 的列操作（更新、清除、新增、保留手動列、
 *      items 不覆寫）與冪等性
 *   3. 同步入口在未設定屬性 / 非同步時段的行為
 */
'use strict';

const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('assert');

const GAS_DIR = path.join(__dirname, '..', 'gas');

/* ---------- 假的 Apps Script 環境 ---------- */

function pad2(n) { return (n < 10 ? '0' : '') + n; }

function formatDateTw(date, tz, format) {
  if (tz !== 'Asia/Taipei') throw new Error('測試只支援 Asia/Taipei');
  const d = new Date(date.getTime() + 8 * 3600 * 1000);
  const map = {
    yyyy: String(d.getUTCFullYear()),
    MM: pad2(d.getUTCMonth() + 1),
    dd: pad2(d.getUTCDate()),
    HH: pad2(d.getUTCHours()),
    H: String(d.getUTCHours()),
    mm: pad2(d.getUTCMinutes()),
    ss: pad2(d.getUTCSeconds())
  };
  return format.replace(/'[^']*'|yyyy|MM|dd|HH|H|mm|ss/g, (tok) => {
    if (tok[0] === "'") return tok.slice(1, -1);
    return map[tok];
  });
}

class FakeRange {
  constructor(sheet, row, col, numRows, numCols) {
    this.sheet = sheet;
    this.row = row;
    this.col = col;
    this.numRows = numRows;
    this.numCols = numCols;
  }
  getValues() {
    const out = [];
    for (let r = 0; r < this.numRows; r++) {
      const line = [];
      for (let c = 0; c < this.numCols; c++) {
        const v = this.sheet.getCell(this.row + r, this.col + c);
        line.push(v === undefined ? '' : v);
      }
      out.push(line);
    }
    return out;
  }
  setValues(rows) {
    assert.strictEqual(rows.length, this.numRows, 'setValues 列數不符');
    for (let r = 0; r < this.numRows; r++) {
      assert.strictEqual(rows[r].length, this.numCols, 'setValues 欄數不符');
      for (let c = 0; c < this.numCols; c++) this.sheet.setCell(this.row + r, this.col + c, rows[r][c]);
    }
    return this;
  }
  setValue(v) { return this.setValues([[v]]); }
  setNumberFormat() { return this; }
  insertCheckboxes() { this.sheet.checkboxCalls.push([this.row, this.col]); return this; }
}

class FakeSheet {
  constructor(name, rows) {
    this.name = name;
    this.rows = rows.map((r) => r.slice());
    this.checkboxCalls = [];
  }
  getName() { return this.name; }
  getCell(row, col) {
    const r = this.rows[row - 1];
    return r ? r[col - 1] : '';
  }
  setCell(row, col, v) {
    while (this.rows.length < row) this.rows.push([]);
    const r = this.rows[row - 1];
    while (r.length < col) r.push('');
    r[col - 1] = v;
  }
  getLastRow() {
    let last = 0;
    for (let i = 0; i < this.rows.length; i++) {
      const r = this.rows[i];
      if (r && r.some((v) => v !== '' && v !== null && v !== undefined)) last = i + 1;
    }
    return last;
  }
  getLastColumn() {
    let last = 0;
    for (const r of this.rows) {
      if (!r) continue;
      for (let c = 0; c < r.length; c++) {
        const v = r[c];
        if (v !== '' && v !== null && v !== undefined) last = Math.max(last, c + 1);
      }
    }
    return last;
  }
  getRange(row, col, numRows, numCols) {
    return new FakeRange(this, row, col, numRows || 1, numCols || 1);
  }
  getDataRange() { return this.getRange(1, 1, Math.max(this.getLastRow(), 1), Math.max(this.getLastColumn(), 1)); }
}

function makeContext(opts) {
  opts = opts || {};
  const props = Object.assign({}, opts.props || {});
  const sheets = opts.sheets || {};
  const alerts = [];
  const logs = [];
  const fetchCalls = [];
  const triggers = [];

  const context = {
    console: {
      log: (m) => logs.push(String(m)),
      error: (m) => logs.push('ERR ' + String(m))
    },
    Utilities: {
      formatDate: formatDateTw,
      base64EncodeWebSafe: (value) => {
        let buf;
        if (typeof value === 'string') buf = Buffer.from(value, 'utf8');
        else if (Array.isArray(value)) buf = Buffer.from(value.map((b) => (b < 0 ? b + 256 : b)));
        else buf = Buffer.from(String(value), 'utf8');
        return buf.toString('base64url');
      },
      computeRsaSha256Signature: (value, key) => {
        if (!key) throw new Error('bad key');
        return 'fake-signature';
      }
    },
    PropertiesService: {
      getScriptProperties: () => ({
        getProperty: (k) => (Object.prototype.hasOwnProperty.call(props, k) ? props[k] : null),
        setProperty: (k, v) => { props[k] = String(v); }
      })
    },
    LockService: {
      getScriptLock: () => ({ tryLock: () => true, releaseLock: () => {} })
    },
    SpreadsheetApp: {
      getActiveSpreadsheet: () => ({
        getSpreadsheetTimeZone: () => 'Asia/Taipei',
        getSheetByName: (name) => sheets[name] || null,
        getUi: () => ({ alert: (msg) => alerts.push(String(msg)) })
      }),
      getUi: () => ({ alert: (msg) => alerts.push(String(msg)) })
    },
    ScriptApp: {
      getProjectTriggers: () => triggers.slice(),
      deleteTrigger: (t) => { const i = triggers.indexOf(t); if (i >= 0) triggers.splice(i, 1); },
      newTrigger: (fn) => {
        const spec = { fn };
        const builder = {
          timeBased: () => builder,
          everyMinutes: (n) => { spec.everyMinutes = n; return builder; },
          create: () => {
            const t = { getHandlerFunction: () => fn, getUniqueId: () => 'trig-' + triggers.length, spec };
            triggers.push(t);
            return t;
          }
        };
        return builder;
      }
    },
    UrlFetchApp: {
      fetch: (url, options) => {
        fetchCalls.push({ url, options });
        if (opts.fetch) return opts.fetch(url, options);
        if (url === 'https://oauth2.googleapis.com/token') {
          return { getResponseCode: () => 200, getContentText: () => JSON.stringify({ access_token: 'test-token', expires_in: 3599 }) };
        }
        if (url.indexOf('identitytoolkit.googleapis.com') !== -1 && url.indexOf('accounts:lookup') !== -1) {
          return { getResponseCode: () => 200, getContentText: () => JSON.stringify({ users: [{ localId: 'uid-from-email' }] }) };
        }
        if (url.indexOf('firestore.googleapis.com') !== -1) {
          return {
            getResponseCode: () => 200,
            getContentText: () => JSON.stringify({ fields: { data: { stringValue: JSON.stringify(opts.save || {}) } } })
          };
        }
        throw new Error('測試沒有預期的 fetch：' + url);
      }
    }
  };

  vm.createContext(context);
  for (const file of ['Code.gs', 'Setup.gs', 'DayPilotSync.gs']) {
    const code = fs.readFileSync(path.join(GAS_DIR, file), 'utf8');
    vm.runInContext(code, context, { filename: file });
  }
  context.__fake = { props, sheets, alerts, logs, fetchCalls, triggers };
  return context;
}

/* ---------- 測試資料 ---------- */

const NOW_FRI = new Date('2026-12-25T04:00:00Z'); // 台北 2026-12-25（週五）12:00
// 本週：週一 12-21 … 週日 12-27

function mission(id, name, extra) {
  return Object.assign({
    id,
    name,
    points: 10,
    goldReward: 50,
    category: 'study',
    dimension: 'intellect',
    subTag: '數學',
    durationMinutes: 20,
    isCompleted: false,
    isPinned: false,
    isUnable: false,
    lastHandledAt: null,
    scheduledTime: null,
    isCustom: true,
    customEmoji: '📝',
    isRecurring: false,
    repeatDays: [],
    weekCount: null,
    weekStart: '2026-12-21',
    startDate: '',
    groupId: null,
    fromPresetId: null,
    projectId: null
  }, extra || {});
}

function buildSave() {
  return {
    weeklyMissions: {
      '1': [
        // 系統預設 → 排除
        mission('m1', '整理書桌', { fromPresetId: 'm1', isRecurring: true, repeatDays: [1], scheduledTime: '2026-12-21T18:00:00.000' }),
        // 週期＋有時間 → 任務列 + 行程列
        mission('g_piano_d1', '練鋼琴', { dimension: 'techArt', subTag: '音樂', isRecurring: true, repeatDays: [1], scheduledTime: '2026-12-21T19:00:00.000' }),
        // 上週以前就完成的單次任務 → 不上板
        mission('s_old_done', '舊單次作業', { isCompleted: true, subTag: '數學', scheduledTime: '2026-12-21T17:00:00.000' }),
        // 本週完成的單次任務 → 上板且 done=true
        mission('s_this_done', '本週單次任務', { isCompleted: true, subTag: '英文' }),
        // 單次未完成
        mission('s_undone', '未完成單次任務', { isCompleted: false, subTag: '國語文' }),
        // 週期任務：isUnable 是上週殘留（不在本週 unableLog）→ 視為本週仍要顯示
        mission('g_unable_stale', '上週殘留無法完成', { isRecurring: true, repeatDays: [1], isUnable: true, subTag: '自然' }),
        // 週期任務：本週 unableLog 有紀錄 → 排除
        mission('g_unable_now', '本週已判無法完成', { isRecurring: true, repeatDays: [1], isUnable: true }),
        // 週期任務：上週的 isCompleted 殘留（本週 completedLog 沒有）→ 視為本週未完成
        mission('g_stale_done', '上週完成但未開啟', { isRecurring: true, repeatDays: [1], isCompleted: true, subTag: '社會' })
      ],
      '2': [
        // 專案實例
        mission('p_555_d2', '讀一章', { isRecurring: true, repeatDays: [2], projectId: 'p_555', subTag: '國語文', groupId: 'p_555' }),
        // 已完成專案的殘留 → 排除
        mission('p_done_d2', '已完成專案殘留', { isRecurring: true, repeatDays: [2], projectId: 'p_done', subTag: '數學', groupId: 'p_done' }),
        // 週數已滿但 isCompleted 還沒標的專案殘留（ProjectTask.isFinished 語意）→ 排除
        mission('p_full_d2', '週數已滿專案殘留', { isRecurring: true, repeatDays: [2], projectId: 'p_full', subTag: '數學', groupId: 'p_full' }),
        // 還沒到開始日 → 排除
        mission('g_future_d2', '下週才開始', { isRecurring: true, repeatDays: [2], startDate: '2026-12-29' })
      ],
      '3': [
        mission('g_done_d3', '已完成的週期', { isRecurring: true, repeatDays: [3], isCompleted: true, scheduledTime: '2026-12-23T07:30:00.000', subTag: '英文' }),
        mission('g_read_d3', '早讀英文', { isRecurring: true, repeatDays: [3], scheduledTime: '2026-12-23T07:30:00.000', subTag: '英文' })
      ],
      '4': [
        // 週數耗盡（12-07 起 2 週 → 12-21 已是第 3 週）→ 排除
        mission('g_expired_d4', '已耗盡週期', { isRecurring: true, repeatDays: [4], weekCount: 2, weekStart: '2026-12-07' }),
        mission('g_room_d4', '收房間', { isRecurring: true, repeatDays: [4], dimension: 'routine', subTag: '整理房間' }),
        mission('g_class_d4', '晚課', { isRecurring: true, repeatDays: [4], scheduledTime: '2026-12-24T20:00:00.000', subTag: '數學' }),
        mission('g_dinner_d4', '晚飯', { isRecurring: true, repeatDays: [4], scheduledTime: '2026-12-24T18:00:00.000', subTag: '其他學科' })
      ],
      '5': [
        // UTC 時間 → 台北 +8 = 19:00；body 向度 → 其他
        mission('g_run_d5', '慢跑', { isRecurring: true, repeatDays: [5], scheduledTime: '2026-12-25T11:00:00.000Z', dimension: 'body', subTag: '日常運動' })
      ],
      '6': [],
      '7': []
    },
    projects: [
      { id: 'p_555', isCompleted: false, totalWeeks: 6, weeksDone: 1 },
      { id: 'p_done', isCompleted: true, totalWeeks: 4, weeksDone: 4 },
      { id: 'p_full', isCompleted: false, totalWeeks: 4, weeksDone: 4 }
    ],
    completedLog: {
      '2026-12-15': [{ id: 's_old_done', name: '舊單次作業', emoji: '📝' }],
      '2026-12-16': [{ id: 'g_stale_done', name: '上週完成但未開啟', emoji: '📝' }],
      '2026-12-22': [{ id: 's_this_done', name: '本週單次任務', emoji: '📝' }],
      '2026-12-23': [{ id: 'g_done_d3', name: '已完成的週期', emoji: '📝' }]
    },
    unableLog: {
      '2026-12-17': [{ id: 'g_unable_stale', name: '上週殘留無法完成', emoji: '📝' }],
      '2026-12-25': [{ id: 'g_unable_now', name: '本週已判無法完成', emoji: '📝' }]
    }
  };
}

/* ---------- 1. 純轉換 ---------- */

function testBuildDesired() {
  const ctx = makeContext({});
  const save = buildSave();
  const desired = ctx.dpBuildDesired_(save, NOW_FRI);

  assert.strictEqual(desired.today, '2026-12-25');
  assert.strictEqual(desired.weekday, 5);
  assert.strictEqual(JSON.stringify(desired.weekDates), JSON.stringify({
    1: '2026-12-21', 2: '2026-12-22', 3: '2026-12-23', 4: '2026-12-24',
    5: '2026-12-25', 6: '2026-12-26', 7: '2026-12-27'
  }));

  const byId = {};
  for (const t of desired.tasks) byId[t.id] = t;
  const ids = Object.keys(byId).sort();
  assert.deepStrictEqual(ids, [
    'dp_g_class_d4', 'dp_g_dinner_d4', 'dp_g_done_d3', 'dp_g_piano_d1',
    'dp_g_read_d3', 'dp_g_room_d4', 'dp_g_run_d5', 'dp_g_stale_done',
    'dp_g_unable_stale', 'dp_p_555_d2', 'dp_s_this_done', 'dp_s_undone'
  ]);

  // 排除的：預設任務、已完成專案、未到開始日、週數耗盡、本週 unable、上週以前完成的單次
  for (const bad of ['m1', 'p_done_d2', 'p_full_d2', 'g_future_d2', 'g_expired_d4', 'g_unable_now', 's_old_done']) {
    assert.ok(!byId['dp_' + bad], '不應出現：' + bad);
  }

  // 分類對應
  assert.strictEqual(byId['dp_g_piano_d1'].category, '其他'); // 音樂
  assert.strictEqual(byId['dp_p_555_d2'].category, '國語'); // 國語文
  assert.strictEqual(byId['dp_s_undone'].category, '國語'); // 國語文
  assert.strictEqual(byId['dp_g_stale_done'].category, '社會');
  assert.strictEqual(byId['dp_g_unable_stale'].category, '自然');
  assert.strictEqual(byId['dp_s_this_done'].category, '英語'); // 英文
  assert.strictEqual(byId['dp_g_room_d4'].category, '例行'); // routine 向度
  assert.strictEqual(byId['dp_g_dinner_d4'].category, '其他'); // 其他學科
  assert.strictEqual(byId['dp_g_run_d5'].category, '其他'); // 日常運動

  // 日期＝本週該星期幾
  assert.strictEqual(byId['dp_g_piano_d1'].date, '2026-12-21');
  assert.strictEqual(byId['dp_p_555_d2'].date, '2026-12-22');
  assert.strictEqual(byId['dp_g_run_d5'].date, '2026-12-25');

  // note＝提醒時間
  assert.strictEqual(byId['dp_g_piano_d1'].note, '19:00');
  assert.strictEqual(byId['dp_g_done_d3'].note, '07:30');
  assert.strictEqual(byId['dp_g_run_d5'].note, '19:00'); // UTC 11:00 → 台北 19:00
  assert.strictEqual(byId['dp_s_undone'].note, '');

  // 完成判定
  assert.strictEqual(byId['dp_s_this_done'].done, true); // 本週單次完成
  assert.strictEqual(byId['dp_s_undone'].done, false);
  assert.strictEqual(byId['dp_g_done_d3'].done, true); // completedLog 本週有
  assert.strictEqual(byId['dp_g_stale_done'].done, false); // 上週的 isCompleted 不可信
  assert.strictEqual(byId['dp_g_unable_stale'].done, false); // 上週殘留的 unable 不算

  // 行程（只含有 scheduledTime 的、依時間排序、每行 HH:mm 名稱；已完成項目前加「✓ 」）
  assert.strictEqual(desired.schedule[1], '19:00 練鋼琴');
  assert.strictEqual(desired.schedule[2], '');
  assert.strictEqual(desired.schedule[3], '✓ 07:30 已完成的週期\n07:30 早讀英文');
  assert.strictEqual(desired.schedule[4], '18:00 晚飯\n20:00 晚課');
  assert.strictEqual(desired.schedule[5], '19:00 慢跑');
  assert.strictEqual(desired.schedule[6], '');
  assert.strictEqual(desired.schedule[7], '');
}

function testHelpers() {
  const ctx = makeContext({});
  assert.strictEqual(ctx.dpTimeHm_('2026-12-21T19:00:00.000'), '19:00');
  assert.strictEqual(ctx.dpTimeHm_('2026-12-25T11:00:00.000Z'), '19:00');
  assert.strictEqual(ctx.dpTimeHm_(''), '');
  assert.strictEqual(ctx.dpTimeHm_(null), '');
  assert.strictEqual(ctx.dpTimeHm_('not a time'), '');

  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '英文', dimension: 'intellect' }), '英語');
  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '第二外語', dimension: 'intellect' }), '英語');
  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '數學', dimension: 'intellect' }), '數學');
  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '其他學科', dimension: 'intellect' }), '其他');
  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '早睡早起', dimension: 'routine' }), '例行');
  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '其他生活', dimension: 'routine' }), '例行');
  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '視覺藝術', dimension: 'techArt' }), '其他');
  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '', dimension: 'routine' }), '例行');
  assert.strictEqual(ctx.dpCategoryFor_({ subTag: '', dimension: 'body' }), '其他');
}

/* ---------- 2. 寫入工作表 ---------- */

function makeWorkbook() {
  const tasksSheet = new FakeSheet('Tasks', [
    ['id', 'date', 'category', 'task', 'note', 'done'],
    ['manual-1', '2026-12-25', '國語', '手寫任務', '', false],
    ['dp_g_piano_d1', '2026-12-14', '數學', '舊名稱', '', false], // 既有 dp 列 → 更新
    ['dp_old_removed', '2026-12-14', '其他', '已刪除的任務', '', false], // 已不在清單 → 清空
    ['', '', '', '', '', false], // 空白列（核取方塊 FALSE）
    ['manual-2', '2026-12-24', '例行', '另一個手寫任務', '備註', true]
  ]);
  const scheduleSheet = new FakeSheet('Schedule', [
    ['weekday', 'periods', 'items'],
    [1, '舊的手動行程', '運動服、水壺'],
    [2, '', '直笛'],
    [3, '舊行程', '美勞用具'],
    [4, '', ''],
    [5, '', '跳繩'],
    [6, '', ''],
    [7, '', '教會']
  ]);
  return { sheets: { Tasks: tasksSheet, Schedule: scheduleSheet }, tasksSheet, scheduleSheet };
}

function testApplyDesired() {
  const wb = makeWorkbook();
  const ctx = makeContext({ sheets: wb.sheets });
  const desired = ctx.dpBuildDesired_(buildSave(), NOW_FRI);
  const stats = ctx.dpApplyDesired_(desired);
  const ts = wb.tasksSheet;
  const ss = wb.scheduleSheet;

  // 手動列不動
  assert.deepStrictEqual(ts.rows[1], ['manual-1', '2026-12-25', '國語', '手寫任務', '', false]);
  assert.deepStrictEqual(ts.rows[5], ['manual-2', '2026-12-24', '例行', '另一個手寫任務', '備註', true]);

  // 既有 dp 列原地更新
  assert.strictEqual(ts.rows[2][0], 'dp_g_piano_d1');
  assert.strictEqual(ts.rows[2][1], '2026-12-21');
  assert.strictEqual(ts.rows[2][3], '練鋼琴');
  assert.strictEqual(ts.rows[2][4], '19:00');
  assert.strictEqual(ts.rows[2][5], false);
  assert.strictEqual(stats.updated, 1);

  // 已不在清單的 dp 列被清空（列位可被新任務重用，但舊內容不能留著）
  assert.strictEqual(stats.cleared, 1);
  const allIds = ts.rows.map((r) => String(r[0] || ''));
  assert.ok(!allIds.includes('dp_old_removed'));
  assert.ok(!ts.rows.some((r) => r.includes('已刪除的任務')));

  // 全部 12 筆都在表上（id → row）
  const rowById = {};
  for (let i = 1; i < ts.rows.length; i++) {
    const id = String(ts.rows[i][0] || '');
    if (id) rowById[id] = ts.rows[i];
  }
  for (const t of desired.tasks) {
    assert.ok(rowById[t.id], '缺少任務列：' + t.id);
    const row = rowById[t.id];
    assert.strictEqual(row[1], t.date);
    assert.strictEqual(row[2], t.category);
    assert.strictEqual(row[3], t.task);
    assert.strictEqual(row[4], t.note);
    assert.strictEqual(row[5], t.done);
  }
  assert.strictEqual(rowById['dp_g_piano_d1'][1], '2026-12-21');
  assert.strictEqual(rowById['dp_g_done_d3'][5], true);
  assert.strictEqual(rowById['dp_g_stale_done'][5], false);
  assert.strictEqual(stats.inserted, desired.tasks.length - 1); // 1 筆是更新

  // 新列有補核取方塊
  assert.ok(ts.checkboxCalls.length >= stats.inserted);

  // Schedule：periods 更新、items 保留、沒有內容的星期不新增列
  assert.strictEqual(ss.rows[1][1], '19:00 練鋼琴');
  assert.strictEqual(ss.rows[1][2], '運動服、水壺');
  assert.strictEqual(ss.rows[2][1], '');
  assert.strictEqual(ss.rows[2][2], '直笛');
  assert.strictEqual(ss.rows[3][1], '✓ 07:30 已完成的週期\n07:30 早讀英文');
  assert.strictEqual(ss.rows[3][2], '美勞用具');
  assert.strictEqual(ss.rows[4][1], '18:00 晚飯\n20:00 晚課');
  assert.strictEqual(ss.rows[5][1], '19:00 慢跑');
  assert.strictEqual(ss.rows[5][2], '跳繩');
  assert.strictEqual(ss.rows[6][1], '');
  assert.strictEqual(ss.rows[7][1], '');
  assert.strictEqual(ss.rows[7][2], '教會');
  // 1,3,4,5 有變（2,6,7 本來就是空的）→ 4 天
  assert.strictEqual(stats.scheduleUpdated, 4);

  // 冪等：再跑一次不應有任何寫入
  const stats2 = ctx.dpApplyDesired_(desired);
  assert.strictEqual(JSON.stringify(stats2), JSON.stringify({ inserted: 0, updated: 0, cleared: 0, scheduleUpdated: 0 }));
  assert.deepStrictEqual(ss.rows[7], [7, '', '教會']);
}

function testApplyScheduleCreatesMissingWeekday() {
  const scheduleSheet = new FakeSheet('Schedule', [
    ['weekday', 'periods', 'items'],
    [1, '', '']
  ]);
  const tasksSheet = new FakeSheet('Tasks', [
    ['id', 'date', 'category', 'task', 'note', 'done']
  ]);
  const ctx = makeContext({ sheets: { Tasks: tasksSheet, Schedule: scheduleSheet } });
  const desired = ctx.dpBuildDesired_(buildSave(), NOW_FRI);
  // 移除星期 3 的資料（只剩星期 1）→ 星期 3 應自動新增列
  const stats = ctx.dpApplyDesired_(desired);
  const byWd = {};
  for (let i = 1; i < scheduleSheet.rows.length; i++) {
    byWd[scheduleSheet.rows[i][0]] = scheduleSheet.rows[i];
  }
  assert.ok(byWd[1]);
  assert.ok(byWd[3], '缺少的 weekday 3 應新增');
  assert.strictEqual(byWd[3][1], '✓ 07:30 已完成的週期\n07:30 早讀英文');
  assert.strictEqual((byWd[3][2] || ''), '');
  assert.ok(!byWd[6], '沒有內容的 weekday 6 不應新增空列');
  assert.strictEqual(stats.scheduleUpdated, 4); // 1,3,4,5 有內容；2,6,7 無內容不建列
}

/* ---------- 3. 同步入口 ---------- */

function testEntrySkipsAndConfig() {
  // 未設定屬性：觸發器入口靜默跳過、不丟錯
  const ctx1 = makeContext({});
  const r1 = ctx1.syncDayPilot();
  assert.strictEqual(r1.ok, true);
  assert.strictEqual(r1.skipped, 'not-configured');

  // 手動入口在未設定屬性時要丟出清楚的錯誤（syncDayPilotNow 會接住並回 ok:false）
  const r1b = ctx1.syncDayPilotNow();
  assert.strictEqual(r1b.ok, false);
  assert.ok(/DAY_PILOT_SA_KEY/.test(r1b.error));
  assert.ok(ctx1.__fake.alerts.length === 1);

  // 非同步時段（台北 03:00）→ 觸發器入口跳過，且不呼叫任何 API
  const ctx2 = makeContext({
    props: { DAY_PILOT_SA_KEY: '{"client_email":"x@y","private_key":"-----BEGIN PRIVATE KEY-----\\nk\\n-----END PRIVATE KEY-----\\n"}', DAY_PILOT_UID: 'uid-1' }
  });
  // 直接測 dpInSyncWindow_
  assert.strictEqual(ctx2.dpInSyncWindow_(new Date('2026-12-24T19:00:00Z')), false); // 台北 03:00
  assert.strictEqual(ctx2.dpInSyncWindow_(new Date('2026-12-24T21:00:00Z')), true); // 台北 05:00
  assert.strictEqual(ctx2.dpInSyncWindow_(new Date('2026-12-25T14:59:00Z')), true); // 台北 22:59
  assert.strictEqual(ctx2.dpInSyncWindow_(new Date('2026-12-25T15:00:00Z')), false); // 台北 23:00
}

function testEntryFetchesAndWrites() {
  const wb = makeWorkbook();
  const save = buildSave();
  const ctx = makeContext({
    sheets: wb.sheets,
    save,
    props: {
      DAY_PILOT_SA_KEY: JSON.stringify({
        client_email: 'sync@daypilot-608e2.iam.gserviceaccount.com',
        private_key: '-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----\n'
      })
    }
  });
  // 用 Email 查 UID 並快取
  ctx.__fake.props.DAY_PILOT_EMAIL = 'student@example.com';
  const res = ctx.syncDayPilotNow();
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(ctx.__fake.props.DAY_PILOT_UID, 'uid-from-email');
  assert.strictEqual(res.tasks, 12);
  assert.ok(ctx.__fake.fetchCalls.some((c) => /users\/uid-from-email\/save\/main$/.test(c.url)));
  assert.strictEqual(ctx.__fake.props.DAY_PILOT_LAST_ERROR, '');
  assert.ok(ctx.__fake.props.DAY_PILOT_LAST_SYNC_AT);

  // 讀取失敗（404）→ 回 ok:false、不寫任何列
  const wb2 = makeWorkbook();
  const before = JSON.stringify(wb2.tasksSheet.rows);
  const ctx2 = makeContext({
    sheets: wb2.sheets,
    props: {
      DAY_PILOT_SA_KEY: JSON.stringify({
        client_email: 'sync@daypilot-608e2.iam.gserviceaccount.com',
        private_key: '-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----\n'
      }),
      DAY_PILOT_UID: 'uid-x'
    },
    fetch: (url) => {
      if (url === 'https://oauth2.googleapis.com/token') {
        return { getResponseCode: () => 200, getContentText: () => JSON.stringify({ access_token: 't' }) };
      }
      return { getResponseCode: () => 404, getContentText: () => '{}' };
    }
  });
  const res2 = ctx2.syncDayPilotNow();
  assert.strictEqual(res2.ok, false);
  assert.ok(/找不到雲端存檔/.test(res2.error));
  assert.strictEqual(JSON.stringify(wb2.tasksSheet.rows), before);
  assert.ok(ctx2.__fake.props.DAY_PILOT_LAST_ERROR.indexOf('找不到雲端存檔') !== -1);

  // 壞掉的 SA key JSON → 清楚的錯誤
  const ctx3 = makeContext({
    props: { DAY_PILOT_SA_KEY: 'not-json', DAY_PILOT_UID: 'uid-1' },
    sheets: wb2.sheets
  });
  const res3 = ctx3.syncDayPilotNow();
  assert.strictEqual(res3.ok, false);
  assert.ok(/不是有效的 JSON/.test(res3.error));
}

/* ---------- 4. 觸發器安裝 ---------- */

function testTriggerInstallRemove() {
  const ctx = makeContext({});
  const r = ctx.installDayPilotSyncTrigger();
  assert.strictEqual(r.ok, true);
  assert.strictEqual(ctx.__fake.triggers.length, 1);
  assert.strictEqual(ctx.__fake.triggers[0].getHandlerFunction(), 'syncDayPilot');
  assert.strictEqual(ctx.__fake.triggers[0].spec.everyMinutes, 15);
  // 重複安裝只留一個
  ctx.installDayPilotSyncTrigger();
  assert.strictEqual(ctx.__fake.triggers.length, 1);
  const rem = ctx.removeDayPilotSyncTrigger();
  assert.strictEqual(rem.removed, 1);
  assert.strictEqual(ctx.__fake.triggers.length, 0);
}


/* ---------- 5. updateScheduleItemsWeek（只改必帶物品、不動行程） ---------- */

function testUpdateScheduleItemsWeek() {
  const wb = makeWorkbook();
  const ctx = makeContext({ sheets: wb.sheets, props: { APP_PIN: '2224' } });
  const ss = wb.scheduleSheet;
  const beforePeriods = ss.rows.map((r) => r[1]);

  const res = ctx.updateScheduleItemsWeek('2224', [
    { weekday: 1, items: '新水壺、課本' },
    { weekday: 2, items: '' },
    { weekday: 3, items: '美勞用具' },
    { weekday: 4, items: '' },
    { weekday: 5, items: '吉他、鉛筆盒' },
    { weekday: 6, items: '家族活動野餐墊' },
    { weekday: 7, items: '教會' }
  ]);
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(ss.rows[1][2], '新水壺、課本');
  assert.strictEqual(ss.rows[2][2], '');
  assert.strictEqual(ss.rows[5][2], '吉他、鉛筆盒');
  // periods（DayPilot 行程）完全不變
  assert.strictEqual(ss.rows[1][1], beforePeriods[1]);
  assert.strictEqual(ss.rows[2][1], beforePeriods[2]);
  assert.strictEqual(ss.rows[4][1], beforePeriods[4]);

  // 缺少的 weekday 6 列且 items 非空 → 自動新增，periods 留空
  const byWd = {};
  for (let i = 1; i < ss.rows.length; i++) byWd[Number(ss.rows[i][0])] = ss.rows[i];
  assert.ok(byWd[6], 'weekday 6 應自動新增');
  assert.strictEqual(byWd[6][2], '家族活動野餐墊');
  assert.strictEqual(byWd[6][1] || '', '');

  // 不合法的 weekday / PIN → 回 ok:false
  const bad = ctx.updateScheduleItemsWeek('2224', [{ weekday: 8, items: 'x' }]);
  assert.strictEqual(bad.ok, false);
  const badPin = ctx.updateScheduleItemsWeek('0000', [{ weekday: 1, items: 'x' }]);
  assert.strictEqual(badPin.ok, false);
}

/* ---------- 執行 ---------- */

const tests = [
  testBuildDesired,
  testHelpers,
  testApplyDesired,
  testApplyScheduleCreatesMissingWeekday,
  testEntrySkipsAndConfig,
  testEntryFetchesAndWrites,
  testTriggerInstallRemove,
  testUpdateScheduleItemsWeek
];

let failed = 0;
for (const fn of tests) {
  try {
    fn();
    console.log('PASS ' + fn.name);
  } catch (err) {
    failed++;
    console.error('FAIL ' + fn.name);
    console.error(err && err.stack ? err.stack : err);
  }
}
if (failed) {
  console.error(failed + ' test(s) failed');
  process.exit(1);
}
console.log('All ' + tests.length + ' tests passed');
