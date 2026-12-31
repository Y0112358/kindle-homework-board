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

// 天氣 stub：以 NOW_FRI（2026-12-25 週五）為今天，預報 7 天
// 下週一 12/28 = 40（會加雨傘）、週二 12/29 = 39（不加）、週三 12/30 = null（不加）
const DEFAULT_WEATHER = {
  daily: {
    time: ['2026-12-25', '2026-12-26', '2026-12-27', '2026-12-28', '2026-12-29', '2026-12-30', '2026-12-31'],
    precipitation_probability_max: [10, 20, 30, 40, 39, null, 0]
  }
};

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
      warn: (m) => logs.push('WARN ' + String(m)),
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
    ContentService: {
      MimeType: { TEXT: 'text/plain', JSON: 'application/json' },
      createTextOutput: (text) => {
        const out = {
          text: String(text),
          mime: 'text/plain',
          setMimeType(m) { this.mime = m; return this; },
          getContent() { return this.text; },
          getMimeType() { return this.mime; }
        };
        return out;
      }
    },
    PropertiesService: {
      getScriptProperties: () => ({
        getProperty: (k) => (Object.prototype.hasOwnProperty.call(props, k) ? props[k] : null),
        setProperty: (k, v) => { props[k] = String(v); },
        deleteProperty: (k) => { delete props[k]; }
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
        if (url.indexOf('api.open-meteo.com') !== -1) {
          if (opts.weatherHandler) return opts.weatherHandler(url, options);
          const w = (opts.weather && typeof opts.weather === 'object') ? opts.weather : DEFAULT_WEATHER;
          return {
            getResponseCode: () => w.__status || 200,
            getContentText: () => w.__body !== undefined ? String(w.__body) : JSON.stringify(w)
          };
        }
        if (url.indexOf('api.github.com') !== -1 && /\/actions\/workflows\/[^/]+\/dispatches$/.test(url)) {
          if (opts.dispatchHandler) return opts.dispatchHandler(url, options);
          return { getResponseCode: () => 204, getContentText: () => '' };
        }
        throw new Error('測試沒有預期的 fetch：' + url);
      }
    }
  };

  let fixedMs = opts.now ? opts.now.getTime() : 0;
  if (opts.now) {
    const RealDate = Date;
    function FakeDate(...args) {
      if (args.length === 0) return new RealDate(fixedMs);
      return new RealDate(...args);
    }
    FakeDate.now = () => fixedMs;
    FakeDate.parse = RealDate.parse;
    FakeDate.UTC = RealDate.UTC;
    FakeDate.prototype = RealDate.prototype;
    context.Date = FakeDate;
  }

  vm.createContext(context);
  for (const file of ['Code.gs', 'Setup.gs', 'DayPilotSync.gs']) {
    const code = fs.readFileSync(path.join(GAS_DIR, file), 'utf8');
    vm.runInContext(code, context, { filename: file });
  }
  context.__fake = {
    props, sheets, alerts, logs, fetchCalls, triggers,
    setNow: opts.now ? (d) => { fixedMs = d.getTime(); } : null
  };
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
        mission('m1', '整理書桌', { fromPresetId: 'm1', isRecurring: true, repeatDays: [1], scheduledTime: '2026-12-21T18:00:00.000', prepareItems: ['不該出現'] }),
        // 週期＋有時間 → 任務列 + 行程列
        mission('g_piano_d1', '練鋼琴', { dimension: 'techArt', subTag: '音樂', isRecurring: true, repeatDays: [1], scheduledTime: '2026-12-21T19:00:00.000', prepareItems: ['調音器', '琴譜'] }),
        // 上週以前就完成的單次任務 → 不上板
        mission('s_old_done', '舊單次作業', { isCompleted: true, subTag: '數學', scheduledTime: '2026-12-21T17:00:00.000', prepareItems: ['舊物'] }),
        // 本週完成的單次任務 → 上板且 done=true
        mission('s_this_done', '本週單次任務', { isCompleted: true, subTag: '英文', prepareItems: ['鉛筆盒'] }),
        // 單次未完成
        mission('s_undone', '未完成單次任務', { isCompleted: false, subTag: '國語文', prepareItems: ['課本', '鉛筆盒'] }),
        // 週期任務：isUnable 是上週殘留（不在本週 unableLog）→ 視為本週仍要顯示
        mission('g_unable_stale', '上週殘留無法完成', { isRecurring: true, repeatDays: [1], isUnable: true, subTag: '自然', prepareItems: ['跳繩'] }),
        // 週期任務：本週 unableLog 有紀錄 → 排除
        mission('g_unable_now', '本週已判無法完成', { isRecurring: true, repeatDays: [1], isUnable: true, prepareItems: ['不該出現'] }),
        // 週期任務：上週的 isCompleted 殘留（本週 completedLog 沒有）→ 視為本週未完成
        mission('g_stale_done', '上週完成但未開啟', { isRecurring: true, repeatDays: [1], isCompleted: true, subTag: '社會', prepareItems: ['橡皮擦'] })
      ],
      '2': [
        // 專案實例
        mission('p_555_d2', '讀一章', { isRecurring: true, repeatDays: [2], projectId: 'p_555', subTag: '國語文', groupId: 'p_555', prepareItems: ['專案本'] }),
        // 已完成專案的殘留 → 排除
        mission('p_done_d2', '已完成專案殘留', { isRecurring: true, repeatDays: [2], projectId: 'p_done', subTag: '數學', groupId: 'p_done', prepareItems: ['不該出現'] }),
        // 週數已滿但 isCompleted 還沒標的專案殘留（ProjectTask.isFinished 語意）→ 排除
        mission('p_full_d2', '週數已滿專案殘留', { isRecurring: true, repeatDays: [2], projectId: 'p_full', subTag: '數學', groupId: 'p_full', prepareItems: ['不該出現'] }),
        // 還沒到開始日 → 排除
        mission('g_future_d2', '下週才開始', { isRecurring: true, repeatDays: [2], startDate: '2026-12-29', prepareItems: ['不該出現'] })
      ],
      '3': [
        mission('g_done_d3', '已完成的週期', { isRecurring: true, repeatDays: [3], isCompleted: true, scheduledTime: '2026-12-23T07:30:00.000', subTag: '英文', prepareItems: ['鉛筆盒', '字典'] }),
        mission('g_read_d3', '早讀英文', { isRecurring: true, repeatDays: [3], scheduledTime: '2026-12-23T07:30:00.000', subTag: '英文', prepareItems: ['字典', '水壺'] })
      ],
      '4': [
        // 週數耗盡（12-07 起 2 週 → 12-21 已是第 3 週）→ 排除
        mission('g_expired_d4', '已耗盡週期', { isRecurring: true, repeatDays: [4], weekCount: 2, weekStart: '2026-12-07', prepareItems: ['不該出現'] }),
        mission('g_room_d4', '收房間', { isRecurring: true, repeatDays: [4], dimension: 'routine', subTag: '整理房間', prepareItems: ['室內拖鞋'] }),
        mission('g_class_d4', '晚課', { isRecurring: true, repeatDays: [4], scheduledTime: '2026-12-24T20:00:00.000', subTag: '數學', prepareItems: ['課本', '計算機'] }),
        mission('g_dinner_d4', '晚飯', { isRecurring: true, repeatDays: [4], scheduledTime: '2026-12-24T18:00:00.000', subTag: '其他學科', prepareItems: ['餐具', '水壺'] })
      ],
      '5': [
        // UTC 時間 → 台北 +8 = 19:00；body 向度 → 其他
        mission('g_run_d5', '慢跑', { isRecurring: true, repeatDays: [5], scheduledTime: '2026-12-25T11:00:00.000Z', dimension: 'body', subTag: '日常運動', prepareItems: ['運動鞋'] })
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
    },
    todos: [
      { id: 'todo_1', text: '買文具', isDone: false, rewarded: false, createdAt: '2026-12-27' },
      { id: 'todo_2', text: '整理書包', isDone: true, rewarded: true, createdAt: '2026-12-26' },
      { id: 'todo_3', text: '  打掃庭院  ', isDone: false, rewarded: false, createdAt: '2026-12-27' },
      null,
      { id: '', text: '缺 id' },
      { id: 'todo_empty', text: '   ', isDone: false },
      { id: 'todo_1', text: '重複 id 應略過', isDone: true }
    ],
    todoRewardsToday: 0,
    todoRewardDate: '2026-12-27'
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
  // Tasks（待辦事項）只來自 DayPilot ToDo 的 todos；所有 mission（含未計時）都不進 Tasks
  assert.deepStrictEqual(ids, [
    'dp_todo_todo_1', 'dp_todo_todo_2', 'dp_todo_todo_3'
  ]);
  assert.strictEqual(desired.tasks.length, 3);
  assert.ok(desired.tasks.every((t) => t.id.indexOf('dp_todo_') === 0));
  assert.ok(!Object.keys(byId).some((id) => id === 'dp_g_room_d4' || id === 'dp_s_undone' || id === 'dp_p_555_d2'));

  // ToDo 對應：date=DAILY、category=其他、note=''、done=isDone；保留陣列順序、重複 id 取第一筆、trim 文字
  assert.strictEqual(JSON.stringify(desired.tasks.map((t) => t.task)), JSON.stringify(['買文具', '整理書包', '打掃庭院']));
  for (const t of desired.tasks) {
    assert.strictEqual(t.date, 'DAILY');
    assert.strictEqual(t.category, '其他');
    assert.strictEqual(t.note, '');
  }
  assert.strictEqual(byId['dp_todo_todo_1'].done, false);
  assert.strictEqual(byId['dp_todo_todo_2'].done, true);
  assert.strictEqual(byId['dp_todo_todo_3'].done, false);

  // 行程（只含有 scheduledTime 的、依時間排序、每行 HH:mm 名稱；已完成項目前加「✓ 」）
  assert.strictEqual(desired.schedule[1], '19:00 練鋼琴');
  assert.strictEqual(desired.schedule[2], '');
  assert.strictEqual(desired.schedule[3], '✓ 07:30 已完成的週期\n07:30 早讀英文');
  assert.strictEqual(desired.schedule[4], '18:00 晚飯\n20:00 晚課');
  assert.strictEqual(desired.schedule[5], '19:00 慢跑');
  assert.strictEqual(desired.schedule[6], '');
  assert.strictEqual(desired.schedule[7], '');

  // 必帶物品：依行程順序（有時間按時間、無時間接在後維持原順序）彙整 prepareItems，
  // 去重保留第一次，以「、」串接；下週一 12/28 降雨 40% → 末尾加「雨傘」。
  assert.strictEqual(desired.items[1], '調音器、琴譜、鉛筆盒、課本、跳繩、橡皮擦、雨傘');
  assert.strictEqual(desired.items[2], '專案本'); // 12/29 降雨 39% → 不加雨傘
  assert.strictEqual(desired.items[3], '鉛筆盒、字典、水壺'); // 12/30 null → 不加
  assert.strictEqual(desired.items[4], '餐具、水壺、課本、計算機、室內拖鞋'); // 時間排序後接無時間
  assert.strictEqual(desired.items[5], '運動鞋');
  assert.strictEqual(desired.items[6], '');
  assert.strictEqual(desired.items[7], '');
  // 排除的任務不得出現在物品清單
  const allItemsText = Object.keys(desired.items).map((k) => desired.items[k]).join('、');
  assert.ok(allItemsText.indexOf('不該出現') === -1);
  assert.ok(allItemsText.indexOf('舊物') === -1);
}

function testHelpers() {
  const ctx = makeContext({});
  assert.strictEqual(ctx.dpTimeHm_('2026-12-21T19:00:00.000'), '19:00');
  assert.strictEqual(ctx.dpTimeHm_('2026-12-25T11:00:00.000Z'), '19:00');
  assert.strictEqual(ctx.dpTimeHm_(''), '');
  assert.strictEqual(ctx.dpTimeHm_(null), '');
  assert.strictEqual(ctx.dpTimeHm_('not a time'), '');

  // prepareItems 正規化與去重（去重發生在彙整時）
  assert.strictEqual(JSON.stringify(ctx.dpNormalizePrepareItems_([' 吉他 ', '', '無人機'])), JSON.stringify(['吉他', '無人機']));
  assert.strictEqual(JSON.stringify(ctx.dpNormalizePrepareItems_(undefined)), '[]');
  assert.strictEqual(JSON.stringify(ctx.dpNormalizePrepareItems_('吉他')), '[]');
  assert.strictEqual(JSON.stringify(ctx.dpNormalizePrepareItems_([123, '吉他'])), '[]');

  // 下一次出現日（今天含在內，Asia/Taipei）
  const week = ctx.dpWeekInfo_(NOW_FRI);
  assert.strictEqual(ctx.dpNextOccurrenceDate_(week, 1), '2026-12-28'); // 週五看下週一
  assert.strictEqual(ctx.dpNextOccurrenceDate_(week, 5), '2026-12-25'); // 今天
  assert.strictEqual(ctx.dpNextOccurrenceDate_(week, 6), '2026-12-26');
  assert.strictEqual(ctx.dpNextOccurrenceDate_(week, 7), '2026-12-27');
}

/* ---------- 2. 寫入工作表 ---------- */

function makeWorkbook() {
  const tasksSheet = new FakeSheet('Tasks', [
    ['id', 'date', 'category', 'task', 'note', 'done'],
    ['manual-1', '2026-12-25', '國語', '手寫任務', '', false],
    ['dp_g_piano_d1', '2026-12-14', '數學', '舊名稱', '', false], // 有 scheduledTime 的舊 dp 列 → 清空（行程不進 Tasks）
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

  // 原本 Tasks 裡的計時 dp 列（練鋼琴）不再屬於待辦事項 → 清空
  assert.strictEqual(ts.rows[2][0] !== 'dp_g_piano_d1', true);
  assert.strictEqual(stats.updated, 0);

  // 已不在清單的 dp 列被清空（列位可被新任務重用，但舊內容不能留著）
  assert.strictEqual(stats.cleared, 2); // dp_g_piano_d1（行程）＋ dp_old_removed
  const allIds = ts.rows.map((r) => String(r[0] || ''));
  assert.ok(!allIds.includes('dp_old_removed'));
  assert.ok(!allIds.includes('dp_g_piano_d1'));
  assert.ok(!allIds.includes('dp_g_done_d3'));
  assert.ok(!ts.rows.some((r) => r.includes('已刪除的任務')));
  assert.ok(!ts.rows.some((r) => r.includes('練鋼琴'))); // 行程名稱不進 Tasks
  assert.ok(!ts.rows.some((r) => r.includes('晚課') || r.includes('晚飯') || r.includes('慢跑')));

  // 3 筆 DayPilot ToDo 都在表上（id → row）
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
  assert.strictEqual(rowById['dp_todo_todo_1'][5], false);
  assert.strictEqual(rowById['dp_todo_todo_2'][5], true);
  assert.strictEqual(rowById['dp_todo_todo_3'][1], 'DAILY');
  assert.strictEqual(rowById['dp_todo_todo_3'][2], '其他');
  assert.strictEqual(rowById['dp_todo_todo_3'][4], '');
  assert.strictEqual(stats.inserted, desired.tasks.length); // 3 筆皆新插入空列

  // 新列有補核取方塊
  assert.ok(ts.checkboxCalls.length >= stats.inserted);

  // Schedule：periods 與 items 都由 DayPilot 同步寫入；沒有內容的星期不新增列
  assert.strictEqual(ss.rows[1][1], '19:00 練鋼琴');
  assert.strictEqual(ss.rows[1][2], '調音器、琴譜、鉛筆盒、課本、跳繩、橡皮擦、雨傘');
  assert.strictEqual(ss.rows[2][1], '');
  assert.strictEqual(ss.rows[2][2], '專案本');
  assert.strictEqual(ss.rows[3][1], '✓ 07:30 已完成的週期\n07:30 早讀英文');
  assert.strictEqual(ss.rows[3][2], '鉛筆盒、字典、水壺');
  assert.strictEqual(ss.rows[4][1], '18:00 晚飯\n20:00 晚課');
  assert.strictEqual(ss.rows[4][2], '餐具、水壺、課本、計算機、室內拖鞋');
  assert.strictEqual(ss.rows[5][1], '19:00 慢跑');
  assert.strictEqual(ss.rows[5][2], '運動鞋');
  assert.strictEqual(ss.rows[6][1], '');
  assert.strictEqual(ss.rows[7][1], '');
  assert.strictEqual(ss.rows[7][2], ''); // 舊手動「教會」被 DayPilot 空值覆寫
  // 1,3,4,5 的 periods 有變 → 4 天（2 的 periods 原本就空）
  assert.strictEqual(stats.scheduleUpdated, 4);
  // items：1,2,3,4,5,7 有變（7 被清空；6 本來就空）→ 6 天
  assert.strictEqual(stats.itemsUpdated, 6);

  // 冪等：再跑一次不應有任何寫入
  const stats2 = ctx.dpApplyDesired_(desired);
  assert.strictEqual(
    JSON.stringify(stats2),
    JSON.stringify({ inserted: 0, updated: 0, cleared: 0, scheduleUpdated: 0, itemsUpdated: 0 })
  );
  assert.deepStrictEqual(ss.rows[7], [7, '', '']);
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
  assert.strictEqual(byWd[3][2], '鉛筆盒、字典、水壺');
  // weekday 2 只有 items（periods 空）也要新增列
  assert.ok(byWd[2], '缺少但 items 非空的 weekday 2 應新增');
  assert.strictEqual(byWd[2][1] || '', '');
  assert.strictEqual(byWd[2][2], '專案本');
  assert.ok(!byWd[6], '沒有內容的 weekday 6 不應新增空列');
  assert.ok(!byWd[7], '沒有內容的 weekday 7 不應新增空列');
  assert.strictEqual(stats.scheduleUpdated, 4); // 1,3,4,5 有 periods 內容
  assert.strictEqual(stats.itemsUpdated, 5);     // 1–5 有 items 內容
}

/* ---------- 3. 同步入口 ---------- */

function testEntrySkipsAndConfig() {
  // 未設定屬性：觸發器入口靜默跳過、不丟錯
  const ctx1 = makeContext({ now: NOW_FRI });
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
  assert.strictEqual(res.tasks, 3); // Tasks 只同步 DayPilot ToDo（todos）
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
  assert.strictEqual(ctx.__fake.triggers[0].spec.everyMinutes, 1);
  // 重複安裝只留一個
  ctx.installDayPilotSyncTrigger();
  assert.strictEqual(ctx.__fake.triggers.length, 1);
  const rem = ctx.removeDayPilotSyncTrigger();
  assert.strictEqual(rem.removed, 1);
  assert.strictEqual(ctx.__fake.triggers.length, 0);
}


/* ---------- 6. 必帶物品 prepareItems 與天氣雨傘規則 ---------- */

function testPrepareItemsAndWeatherRules() {
  const ctx = makeContext({});
  const rain = ctx.dpFetchRainProbabilities_(NOW_FRI);
  assert.strictEqual(rain['2026-12-25'], 10);
  assert.strictEqual(rain['2026-12-28'], 40);
  assert.strictEqual(rain['2026-12-29'], 39);
  assert.ok(!('2026-12-30' in rain)); // null 不放進 map
  const weatherCall = ctx.__fake.fetchCalls.find((c) => c.url.indexOf('api.open-meteo.com') !== -1);
  assert.ok(weatherCall, '應呼叫 Open-Meteo');
  assert.ok(weatherCall.url.indexOf('daily=precipitation_probability_max') !== -1);
  assert.ok(weatherCall.url.indexOf('timezone=Asia%2FTaipei') !== -1);
  assert.ok(weatherCall.url.indexOf('forecast_days=7') !== -1);
  assert.ok(weatherCall.url.indexOf('latitude=25.036') !== -1);
  assert.ok(weatherCall.url.indexOf('longitude=121.446') !== -1);

  const save = buildSave();
  const d40 = ctx.dpBuildDesired_(save, NOW_FRI, { '2026-12-28': 40 });
  assert.ok(d40.items[1].endsWith('、雨傘'));
  const d39 = ctx.dpBuildDesired_(save, NOW_FRI, { '2026-12-28': 39 });
  assert.strictEqual(d39.items[1], '調音器、琴譜、鉛筆盒、課本、跳繩、橡皮擦');
  const dNoValue = ctx.dpBuildDesired_(save, NOW_FRI, {});
  assert.strictEqual(dNoValue.items[1], '調音器、琴譜、鉛筆盒、課本、跳繩、橡皮擦');

  // 清單已有「雨傘」→ 不重複加（位置保留）
  const save2 = buildSave();
  save2.weeklyMissions['5'][0].prepareItems = ['雨傘', '運動鞋', '雨傘'];
  const dHas = ctx.dpBuildDesired_(save2, NOW_FRI, { '2026-12-25': 40 });
  assert.strictEqual(dHas.items[5], '雨傘、運動鞋');

  // WEATHER_LAT / WEATHER_LON 可覆寫
  const ctx2 = makeContext({ props: { WEATHER_LAT: '24.5', WEATHER_LON: '120.9' } });
  ctx2.dpFetchRainProbabilities_(NOW_FRI);
  const call2 = ctx2.__fake.fetchCalls.find((c) => c.url.indexOf('api.open-meteo.com') !== -1);
  assert.ok(call2.url.indexOf('latitude=24.5') !== -1);
  assert.ok(call2.url.indexOf('longitude=120.9') !== -1);

  // 舊存檔沒有 prepareItems、格式壞掉 → 當 []，不報錯
  const oldSave = {
    weeklyMissions: {
      '1': [mission('g_old', '舊任務', { isRecurring: true, repeatDays: [1], scheduledTime: '2026-12-21T09:00:00.000' })]
    }
  };
  assert.strictEqual(ctx.dpBuildDesired_(oldSave, NOW_FRI, {}).items[1], '');
  const badSave = {
    weeklyMissions: {
      '1': [mission('g_bad', '壞格式', { isRecurring: true, repeatDays: [1], prepareItems: '吉他' })],
      '2': [mission('g_bad2', '壞格式2', { isRecurring: true, repeatDays: [2], prepareItems: [123, '吉他'] })]
    }
  };
  const dBad = ctx.dpBuildDesired_(badSave, NOW_FRI, {});
  assert.strictEqual(dBad.items[1], '');
  assert.strictEqual(dBad.items[2], '');
}

function testScheduleItemsOnlyWritesAndEscape() {
  const scheduleSheet = new FakeSheet('Schedule', [
    ['weekday', 'periods', 'items'],
    [1, '09:00 舊行程', '舊物品'],
    [2, '', '']
  ]);
  const tasksSheet = new FakeSheet('Tasks', [['id', 'date', 'category', 'task', 'note', 'done']]);
  const ctx = makeContext({ sheets: { Tasks: tasksSheet, Schedule: scheduleSheet } });
  const stats = { scheduleUpdated: 0, itemsUpdated: 0 };
  ctx.dpApplySchedule_(
    scheduleSheet,
    { 1: '09:00 舊行程', 3: '10:00 新行程' },
    { 1: '=SUM(1)、吉他', 2: '雨傘', 3: '' },
    stats
  );
  assert.strictEqual(scheduleSheet.rows[1][1], '09:00 舊行程'); // periods 不變就不重寫
  assert.strictEqual(scheduleSheet.rows[1][2], "'=SUM(1)、吉他"); // = 開頭加單引號
  const byWd = {};
  for (let i = 1; i < scheduleSheet.rows.length; i++) byWd[Number(scheduleSheet.rows[i][0])] = scheduleSheet.rows[i];
  assert.strictEqual(JSON.stringify(byWd[2]), JSON.stringify([2, '', '雨傘'])); // 只有 items 也建立列
  assert.strictEqual(byWd[3][1], '10:00 新行程');
  assert.strictEqual(byWd[3][2] || '', '');
  assert.strictEqual(stats.scheduleUpdated, 1); // 只有 row3 的 periods 新寫
  assert.strictEqual(stats.itemsUpdated, 2);     // row1 + row2 的 items

  // 清空既有 items（DayPilot 已無物品）
  const stats2 = { scheduleUpdated: 0, itemsUpdated: 0 };
  ctx.dpApplySchedule_(scheduleSheet, { 1: '09:00 舊行程', 3: '10:00 新行程' }, { 1: '', 2: '', 3: '' }, stats2);
  assert.strictEqual(byWd[1][2], '');
  assert.strictEqual(byWd[2][2], '');
  assert.strictEqual(stats2.itemsUpdated, 2);
  assert.strictEqual(stats2.scheduleUpdated, 0);
}

function testWeatherFailureDoesNotFailSync() {
  const wb = makeWorkbook();
  const ctx = makeContext({
    sheets: wb.sheets,
    save: buildSave(),
    props: {
      DAY_PILOT_SA_KEY: '{"client_email":"x@y","private_key":"-----BEGIN PRIVATE KEY-----\\nk\\n-----END PRIVATE KEY-----\\n"}',
      DAY_PILOT_UID: 'uid-1'
    },
    weatherHandler: () => { throw new Error('network down'); },
    now: NOW_FRI
  });
  const res = ctx.syncDayPilotNow();
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.ok(ctx.__fake.logs.some((m) => m.indexOf('WARN') === 0 && m.indexOf('天氣') !== -1));
  // 天氣失敗 → 週一 items 仍寫入，但沒有雨傘
  const row1 = wb.scheduleSheet.rows.find((r) => Number(r[0]) === 1);
  assert.strictEqual(row1[2], '調音器、琴譜、鉛筆盒、課本、跳繩、橡皮擦');
  assert.strictEqual(typeof res.itemsUpdated, 'number');
  assert.ok(res.itemsUpdated > 0);

  // HTTP 503 / 非 JSON 也只回空 map + warning
  const ctx503 = makeContext({ weather: { __status: 503, __body: 'service unavailable' } });
  assert.strictEqual(JSON.stringify(ctx503.dpFetchRainProbabilities_(NOW_FRI)), '{}');
  assert.ok(ctx503.__fake.logs.some((m) => m.indexOf('WARN') === 0 && m.indexOf('天氣') !== -1));
  const ctxBad = makeContext({ weather: { __body: 'not json' } });
  assert.strictEqual(JSON.stringify(ctxBad.dpFetchRainProbabilities_(NOW_FRI)), '{}');
  assert.ok(ctxBad.__fake.logs.some((m) => m.indexOf('WARN') === 0 && m.indexOf('天氣') !== -1));
}

/* ---------- 7. Kindle 回報紀錄（GAS 最近 20 筆） ---------- */

function testKindleReportLogRingBuffer() {
  const ctx = makeContext({ props: { CSV_TOKEN: 'tok' } });
  for (let i = 0; i < 25; i++) {
    const res = ctx.codeHandleBatteryReport_({ key: 'tok', bat: String(50 + i) });
    assert.strictEqual(res.getContent(), 'OK');
  }
  const logRes = ctx.codeServeKindleLog_({ key: 'tok' });
  const data = JSON.parse(logRes.getContent());
  assert.strictEqual(data.ok, true);
  assert.strictEqual(data.log.length, 20);
  assert.strictEqual(data.log[0].battery, 74); // 最新：50+24
  assert.strictEqual(data.log[19].battery, 55); // 最舊保留：50+5
  assert.ok(data.log[0].atMs >= data.log[1].atMs);
  assert.ok(/^\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}$/.test(data.log[0].at));
  assert.strictEqual(ctx.__fake.props.KINDLE_BATTERY, '74');
  assert.ok(ctx.__fake.props.KINDLE_REPORT_LOG.indexOf('"battery":74') !== -1);

  const bad = JSON.parse(ctx.codeServeKindleLog_({ key: 'wrong' }).getContent());
  assert.strictEqual(bad.ok, false);
  assert.strictEqual(bad.error, 'Unauthorized');
}

/* ---------- 8. Keep 清單拖曳排序（reorderTasks） ---------- */

function testReorderTasks() {
  const tasksSheet = new FakeSheet('Tasks', [
    ['id', 'date', 'category', 'task', 'note', 'done'],
    ['dp_a', '2026-12-27', '國語', 'A', 'note A', false],
    ['dp_b', '2026-12-28', '數學', 'B', '', true],
    ['', '', '', '', '', false],
    ['dp_c', 'DAILY', '例行', 'C', '', false],
    ['dp_d', '2026-12-29', '其他', 'D', '', false]
  ]);
  const ctx = makeContext({ sheets: { Tasks: tasksSheet }, props: { APP_PIN: '2224' } });

  const badPin = JSON.parse(JSON.stringify(ctx.reorderTasks('0000', ['dp_a', 'dp_b'])));
  assert.strictEqual(badPin.ok, false);
  assert.strictEqual(badPin.error, 'Unauthorized');
  const badArg = JSON.parse(JSON.stringify(ctx.reorderTasks('2224', 'dp_a')));
  assert.strictEqual(badArg.ok, false);

  const res = JSON.parse(JSON.stringify(ctx.reorderTasks('2224', ['dp_d', 'dp_a', 'dp_c'])));
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(res.data.reordered, 3);
  // 只搬指定列：A/C/D 依 d→a→c 排在原本 A/C/D 的位置，B 與空白列不動
  assert.strictEqual(JSON.stringify(tasksSheet.rows[1]), JSON.stringify(['dp_d', '2026-12-29', '其他', 'D', '', false]));
  assert.strictEqual(JSON.stringify(tasksSheet.rows[2]), JSON.stringify(['dp_b', '2026-12-28', '數學', 'B', '', true]));
  assert.strictEqual(JSON.stringify(tasksSheet.rows[3]), JSON.stringify(['', '', '', '', '', false]));
  assert.strictEqual(JSON.stringify(tasksSheet.rows[4]), JSON.stringify(['dp_a', '2026-12-27', '國語', 'A', 'note A', false]));
  assert.strictEqual(JSON.stringify(tasksSheet.rows[5]), JSON.stringify(['dp_c', 'DAILY', '例行', 'C', '', false]));

  // 相同順序不重寫（reordered 0）
  const resSame = JSON.parse(JSON.stringify(ctx.reorderTasks('2224', ['dp_d', 'dp_a', 'dp_c'])));
  assert.strictEqual(resSame.ok, true);
  assert.strictEqual(resSame.data.reordered, 0);

  // 忽略不存在的 id，重複 id 去重，done 狀態隨列搬動
  const res2 = JSON.parse(JSON.stringify(ctx.reorderTasks('2224', ['dp_a', 'missing', 'dp_b', 'dp_a'])));
  assert.strictEqual(res2.ok, true);
  assert.strictEqual(res2.data.reordered, 2);
  assert.strictEqual(tasksSheet.rows[1][0], 'dp_d');
  assert.strictEqual(tasksSheet.rows[2][0], 'dp_a');
  assert.strictEqual(tasksSheet.rows[2][5], false);
  assert.strictEqual(tasksSheet.rows[4][0], 'dp_b');
  assert.strictEqual(tasksSheet.rows[4][5], true);
  assert.strictEqual(tasksSheet.rows[5][0], 'dp_c');
}

/* ---------- 9. LOG 頁看板預覽（getBoardPreview） ---------- */

function testBoardPreview() {
  const pngB64 = Buffer.from('fake-png-bytes').toString('base64');
  const listUrl = 'https://api.github.com/repos/owner/repo/contents/kindle?ref=board-assets';
  const fileUrl = 'https://api.github.com/repos/owner/repo/contents/kindle/1234567890abcdef/board.png?ref=board-assets';
  const handler = (url) => {
    if (url === listUrl) {
      return {
        getResponseCode: () => 200,
        getContentText: () => JSON.stringify([
          { name: 'README.md', type: 'file' },
          { name: '1234567890abcdef', type: 'dir' }
        ])
      };
    }
    if (url === fileUrl) {
      return {
        getResponseCode: () => 200,
        getContentText: () => JSON.stringify({
          encoding: 'base64',
          size: 14,
          sha: 'abc123',
          content: pngB64.slice(0, 4) + '\n' + pngB64.slice(4, 8) + '\r\n' + pngB64.slice(8)
        })
      };
    }
    throw new Error('unexpected ' + url);
  };

  const ctx = makeContext({ props: { APP_PIN: '2224', GH_REPO: 'owner/repo', GH_TOKEN: 'gh-token' }, fetch: handler });
  const res = JSON.parse(JSON.stringify(ctx.getBoardPreview('2224', false)));
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(res.data.imageBase64, pngB64);
  assert.strictEqual(res.data.contentType, 'image/png');
  assert.strictEqual(res.data.size, 14);
  assert.strictEqual(res.data.sha, 'abc123');
  assert.ok(res.data.fetchedAtMs > 0);
  assert.strictEqual(ctx.__fake.fetchCalls[0].options.headers.Authorization, 'Bearer gh-token');

  const badPin = JSON.parse(JSON.stringify(ctx.getBoardPreview('0000', false)));
  assert.strictEqual(badPin.ok, false);
  assert.strictEqual(badPin.error, 'Unauthorized');

  const noRepo = makeContext({ props: { APP_PIN: '2224' } });
  const noRepoRes = JSON.parse(JSON.stringify(noRepo.getBoardPreview('2224', false)));
  assert.strictEqual(noRepoRes.ok, false);
  assert.ok(/GH_REPO/.test(noRepoRes.error));

  // GH_TOKEN 無 Contents 權限 → 自動改用匿名讀取公開儲存庫
  let calls = 0;
  const anonCtx = makeContext({
    props: { APP_PIN: '2224', GH_REPO: 'owner/repo', GH_TOKEN: 'actions-only' },
    fetch: (url, options) => {
      calls++;
      if (options.headers.Authorization) {
        return { getResponseCode: () => 403, getContentText: () => '{"message":"Resource not accessible"}' };
      }
      return handler(url);
    }
  });
  const anonRes = JSON.parse(JSON.stringify(anonCtx.getBoardPreview('2224', false)));
  assert.strictEqual(anonRes.ok, true, JSON.stringify(anonRes));
  assert.strictEqual(anonRes.data.imageBase64, pngB64);
  assert.strictEqual(calls, 4);
}

/* ---------- 11. DayPilot ToDo 清單（todos） ---------- */

function testDayPilotTodos() {
  const ctx = makeContext({});

  // 舊存檔沒有 todos key、或格式壞掉 → 空清單
  assert.strictEqual(JSON.stringify(ctx.dpBuildDesired_({ weeklyMissions: {} }, NOW_FRI, {}).tasks), '[]');
  assert.strictEqual(JSON.stringify(ctx.dpBuildDesired_({ todos: 'bad' }, NOW_FRI, {}).tasks), '[]');
  assert.strictEqual(JSON.stringify(ctx.dpBuildDesired_(null, NOW_FRI, {}).tasks), '[]');

  const desired = ctx.dpBuildDesired_({
    todos: [
      { id: 'a', text: '  A  ', isDone: false, rewarded: false, createdAt: '2026-12-27' },
      { id: 'b', text: 'B', isDone: true, rewarded: true, createdAt: '2026-12-26' },
      { id: 'a', text: '重複 id', isDone: true },
      { text: '缺 id' },
      { id: 'c', text: '   ' },
      null,
      'not-object',
      { id: 'd', text: '字串 true 不算完成', isDone: 'true' }
    ]
  }, NOW_FRI, {});
  assert.strictEqual(JSON.stringify(desired.tasks), JSON.stringify([
    { id: 'dp_todo_a', date: 'DAILY', category: '其他', task: 'A', note: '', done: false },
    { id: 'dp_todo_b', date: 'DAILY', category: '其他', task: 'B', note: '', done: true },
    { id: 'dp_todo_d', date: 'DAILY', category: '其他', task: '字串 true 不算完成', note: '', done: false }
  ]));
}

function testTasksOnlyDayPilotTodos() {
  const tasksSheet = new FakeSheet('Tasks', [
    ['id', 'date', 'category', 'task', 'note', 'done'],
    ['manual-1', '2026-12-27', '其他', '手動任務', '', false],
    ['dp_old_mission', '2026-12-27', '國語', '舊 mission', '', false],
    ['dp_todo_todo_b', 'DAILY', '其他', '已完成的 ToDo', '', true],
    ['dp_todo_todo_a', 'DAILY', '其他', '未完成的 ToDo', '', false],
    ['', '', '', '', '', false]
  ]);
  const scheduleSheet = new FakeSheet('Schedule', [
    ['weekday', 'periods', 'items'],
    [1, '', ''], [2, '', ''], [3, '', ''], [4, '', ''],
    [5, '', ''], [6, '', ''], [7, '', '']
  ]);
  const ctx = makeContext({
    sheets: { Tasks: tasksSheet, Schedule: scheduleSheet },
    props: { APP_PIN: '2224', CSV_TOKEN: 'tok' }
  });

  const res = JSON.parse(JSON.stringify(ctx.getBoardData('2224')));
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  // 未完成在前、已完成在後（同組維持工作表列順序）
  assert.deepStrictEqual(res.data.tasks.map((t) => t.task), ['未完成的 ToDo', '已完成的 ToDo']);
  assert.deepStrictEqual(res.data.tasks.map((t) => t.id), ['dp_todo_todo_a', 'dp_todo_todo_b']);
  assert.strictEqual(res.data.tasks[0].done, false);
  assert.strictEqual(res.data.tasks[1].done, true);
  assert.ok(!res.data.tasks.some((t) => t.task === '手動任務' || t.task === '舊 mission'));

  const csvRes = ctx.codeServeCsv_({ key: 'tok', sheet: 'tasks' });
  const lines = csvRes.getContent().trim().split(/\r?\n/);
  assert.strictEqual(lines.length, 3); // 表頭 + 2 筆 dp_todo
  assert.ok(lines[1].indexOf('dp_todo_todo_b') === 0);
  assert.ok(lines[2].indexOf('dp_todo_todo_a') === 0);
  assert.ok(csvRes.getContent().indexOf('手動任務') === -1);
  assert.ok(csvRes.getContent().indexOf('舊 mission') === -1);
}

function testDailyResetSkipsTodos() {
  const tasksSheet = new FakeSheet('Tasks', [
    ['id', 'date', 'category', 'task', 'note', 'done'],
    ['dp_todo_todo_a', 'DAILY', '其他', '已完成 ToDo', '', true],
    ['dp_todo_todo_b', 'DAILY', '其他', '未完成 ToDo', '', false],
    ['manual-daily', 'DAILY', '例行', '每日例行', '', true]
  ]);
  const ctx = makeContext({
    sheets: { Tasks: tasksSheet },
    props: { ARCHIVE_AFTER_DAYS: '0' }
  });
  const res = ctx.resetDailyTasks();
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(res.data.dailyReset, 1);
  assert.strictEqual(res.data.archived, 0);
  assert.strictEqual(tasksSheet.rows[1][5], true);  // DayPilot ToDo 完成狀態不重置
  assert.strictEqual(tasksSheet.rows[2][5], false);
  assert.strictEqual(tasksSheet.rows[3][5], false); // 一般 DAILY 例行仍重置
}

/* ---------- 12. 網頁重新整理（refreshDayPilot） ---------- */

function testRefreshDayPilot() {
  const wb = makeWorkbook();
  const ctx = makeContext({
    sheets: wb.sheets,
    save: buildSave(),
    props: {
      APP_PIN: '2224',
      DAY_PILOT_SA_KEY: '{"client_email":"x@y","private_key":"-----BEGIN PRIVATE KEY-----\\nk\\n-----END PRIVATE KEY-----\\n"}',
      DAY_PILOT_UID: 'uid-1'
    }
  });
  const res = JSON.parse(JSON.stringify(ctx.refreshDayPilot('2224')));
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(res.data.tasks, 3);
  assert.strictEqual(res.data.inserted, 3);
  assert.ok(res.data.scheduleUpdated > 0);
  assert.ok(res.data.itemsUpdated > 0);
  assert.ok(wb.tasksSheet.rows.some((r) => r[0] === 'dp_todo_todo_1'));
  assert.ok(wb.tasksSheet.rows.some((r) => r[0] === 'dp_todo_todo_2' && r[5] === true));
  assert.strictEqual(ctx.__fake.fetchCalls.some((c) => /users\/uid-1\/save\/main$/.test(c.url)), true);

  const badPin = JSON.parse(JSON.stringify(ctx.refreshDayPilot('0000')));
  assert.strictEqual(badPin.ok, false);
  assert.strictEqual(badPin.error, 'Unauthorized');

  const ctxNo = makeContext({ props: { APP_PIN: '2224' } });
  const noConfig = JSON.parse(JSON.stringify(ctxNo.refreshDayPilot('2224')));
  assert.strictEqual(noConfig.ok, false);
  assert.ok(/DAY_PILOT_SA_KEY/.test(noConfig.error));
}

/* ---------- 13. GAS 自動觸發看板產圖（workflow_dispatch） ---------- */

function testBoardAutoRenderDispatch() {
  // 未設定 GH_TOKEN／GH_REPO：靜默跳過、不呼叫 API
  const ctx0 = makeContext({ props: {} });
  const r0 = ctx0.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T04:11:00Z'));
  assert.strictEqual(r0.ok, true);
  assert.strictEqual(r0.skipped, 'not-configured');
  assert.strictEqual(ctx0.__fake.fetchCalls.length, 0);

  const props = { GH_TOKEN: 'gh-token', GH_REPO: 'owner/repo' };
  const ctx = makeContext({ props });
  const ctxProps = ctx.__fake.props;
  // 台北 2026-12-28（週一）12:11 → 時段 20261228-12-0
  const r1 = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T04:11:30Z'));
  assert.strictEqual(r1.ok, true, JSON.stringify(r1));
  assert.strictEqual(r1.triggered, true);
  assert.strictEqual(r1.slot, '20261228-12-0');
  assert.strictEqual(r1.status, 204);
  assert.strictEqual(ctx.__fake.fetchCalls.length, 1);
  const call = ctx.__fake.fetchCalls[0];
  assert.strictEqual(call.url, 'https://api.github.com/repos/owner/repo/actions/workflows/kindle-board.yml/dispatches');
  assert.strictEqual(call.options.method, 'post');
  assert.strictEqual(call.options.headers.Authorization, 'Bearer gh-token');
  assert.strictEqual(call.options.payload, JSON.stringify({ ref: 'main' }));
  assert.strictEqual(ctxProps.BOARD_AUTO_RENDER_LAST_SLOT, '20261228-12-0');
  assert.strictEqual(ctxProps.BOARD_AUTO_RENDER_LAST_AT, '2026-12-28T12:11:30');
  assert.strictEqual(ctxProps.BOARD_AUTO_RENDER_LAST_ERROR, '');

  // 同時段重複觸發（例如手動／重送）不重複 dispatch
  const r2 = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T04:14:00Z'));
  assert.strictEqual(r2.ok, true);
  assert.strictEqual(r2.skipped, 'already-dispatched');
  assert.strictEqual(ctx.__fake.fetchCalls.length, 1);

  // 下一個 15 分鐘時段（12:26）會再 dispatch
  const r3 = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T04:26:00Z'));
  assert.strictEqual(r3.triggered, true);
  assert.strictEqual(r3.slot, '20261228-12-1');
  assert.strictEqual(ctx.__fake.fetchCalls.length, 2);

  // 自訂 GH_WORKFLOW_ID / GH_REF
  ctxProps.GH_WORKFLOW_ID = 'custom-board.yml';
  ctxProps.GH_REF = 'dev';
  const r4 = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T04:41:00Z'));
  assert.strictEqual(r4.triggered, true);
  assert.strictEqual(r4.workflow, 'custom-board.yml');
  assert.strictEqual(r4.ref, 'dev');
  assert.ok(/workflows\/custom-board\.yml\/dispatches$/.test(ctx.__fake.fetchCalls[2].url));
  assert.strictEqual(ctx.__fake.fetchCalls[2].options.payload, JSON.stringify({ ref: 'dev' }));

  // 時段邊界：05:00 與 22:59 可觸發；04:59 與 23:00 不觸發
  const prevCalls = ctx.__fake.fetchCalls.length;
  const at0459 = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T20:59:00Z')); // 隔日 04:59
  assert.strictEqual(at0459.skipped, 'outside-window');
  const at2300 = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T15:00:00Z')); // 23:00
  assert.strictEqual(at2300.skipped, 'outside-window');
  assert.strictEqual(ctx.__fake.fetchCalls.length, prevCalls);
  const at0500 = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-27T21:00:00Z')); // 12/28 05:00
  assert.strictEqual(at0500.triggered, true);
  assert.strictEqual(at0500.slot, '20261228-05-0');
  const at2259 = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T14:59:00Z')); // 22:59
  assert.strictEqual(at2259.triggered, true);
  assert.strictEqual(at2259.slot, '20261228-22-3');

  // 失敗：回應非 204/200 → 回報錯誤、寫入 LAST_ERROR、不更新 LAST_SLOT，之後可於同時段重試成功
  const fprops = { GH_TOKEN: 'gh-token', GH_REPO: 'owner/repo' };
  let failFirst = true;
  const ctxFail = makeContext({
    props: fprops,
    fetch: (url) => {
      if (url.indexOf('api.github.com') !== -1) {
        if (failFirst) {
          failFirst = false;
          return { getResponseCode: () => 500, getContentText: () => '{"message":"boom"}' };
        }
        return { getResponseCode: () => 204, getContentText: () => '' };
      }
      throw new Error('unexpected ' + url);
    }
  });
  const bad = ctxFail.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T04:11:00Z'));
  assert.strictEqual(bad.ok, false);
  assert.ok(/500/.test(bad.error));
  assert.strictEqual(ctxFail.__fake.props.BOARD_AUTO_RENDER_LAST_SLOT, undefined);
  assert.ok(/boom/.test(ctxFail.__fake.props.BOARD_AUTO_RENDER_LAST_ERROR));
  const retry = ctxFail.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T04:12:00Z'));
  assert.strictEqual(retry.triggered, true);
  assert.strictEqual(ctxFail.__fake.props.BOARD_AUTO_RENDER_LAST_SLOT, '20261228-12-0');
  assert.strictEqual(ctxFail.__fake.props.BOARD_AUTO_RENDER_LAST_ERROR, '');

  // force=true（手動同步）：不受時段與同 slot 去重限制、不覆寫 LAST_SLOT，但仍更新 LAST_AT
  const beforeForceCalls = ctx.__fake.fetchCalls.length;
  const forced = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T15:30:00Z'), true); // 台北 23:30
  assert.strictEqual(forced.ok, true, JSON.stringify(forced));
  assert.strictEqual(forced.triggered, true);
  assert.strictEqual(forced.forced, true);
  assert.strictEqual(forced.slot, '20261228-23-2');
  assert.strictEqual(ctx.__fake.fetchCalls.length, beforeForceCalls + 1);
  assert.strictEqual(ctx.__fake.props.BOARD_AUTO_RENDER_LAST_AT, '2026-12-28T23:30:00');
  assert.strictEqual(ctx.__fake.props.BOARD_AUTO_RENDER_LAST_SLOT, '20261228-22-3'); // 維持前一次定時 slot 不覆寫
  // 即使同一個 15 分鐘 slot 已定時 dispatch 過，force=true 仍會再次 dispatch
  const forcedSameSlot = ctx.codeMaybeDispatchScheduledBoard_(new Date('2026-12-28T04:12:00Z'), true);
  assert.strictEqual(forcedSameSlot.triggered, true);
  assert.strictEqual(ctx.__fake.fetchCalls.length, beforeForceCalls + 2);

  // 手動 triggerBoardRender 仍可使用且共用同一個 dispatch 實作
  const mctx = makeContext({ props: { APP_PIN: '2224', GH_TOKEN: 'gh-token', GH_REPO: 'owner/repo' } });
  const manual = JSON.parse(JSON.stringify(mctx.triggerBoardRender('2224')));
  assert.strictEqual(manual.ok, true, JSON.stringify(manual));
  assert.strictEqual(manual.data.triggered, true);
  assert.strictEqual(manual.data.workflow, 'kindle-board.yml');
  const unauth = JSON.parse(JSON.stringify(mctx.triggerBoardRender('0000')));
  assert.strictEqual(unauth.ok, false);
  assert.strictEqual(unauth.error, 'Unauthorized');
  const noCfg = makeContext({ props: { APP_PIN: '2224' } });
  const noCfgRes = JSON.parse(JSON.stringify(noCfg.triggerBoardRender('2224')));
  assert.strictEqual(noCfgRes.ok, false);
  assert.ok(/GH_TOKEN/.test(noCfgRes.error));
}

function testSyncTriggerAutoDispatchesBoard() {
  const wb = makeWorkbook();
  const props = {
    DAY_PILOT_SA_KEY: JSON.stringify({
      client_email: 'sync@daypilot-608e2.iam.gserviceaccount.com',
      private_key: '-----BEGIN PRIVATE KEY-----\nfake\n-----END PRIVATE KEY-----\n'
    }),
    DAY_PILOT_UID: 'uid-1',
    GH_TOKEN: 'gh-token',
    GH_REPO: 'owner/repo',
    CSV_TOKEN: 'tok'
  };
  // 固定台北 2026-12-25（週五）12:00（整點）：分鐘閘門與 15 分鐘時段對齊
  const ctx = makeContext({
    sheets: wb.sheets,
    save: buildSave(),
    props,
    now: new Date('2026-12-25T04:00:00Z')
  });
  const res = ctx.syncDayPilot();
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(res.tasks, 3);
  assert.strictEqual(ctx.__fake.props.DAY_PILOT_LAST_TRIGGER_SLOT, '20261225-12-0');
  assert.strictEqual(ctx.__fake.props.BOARD_AUTO_RENDER_LAST_SLOT, '20261225-12-0');
  assert.strictEqual(ctx.__fake.props.BOARD_AUTO_RENDER_LAST_AT, '2026-12-25T12:00:00');
  const dispatchCalls = ctx.__fake.fetchCalls.filter((c) => /actions\/workflows\/kindle-board\.yml\/dispatches$/.test(c.url));
  assert.strictEqual(dispatchCalls.length, 1);

  // 同一 15 分鐘時段的其他分鐘（每分鐘觸發器）直接跳過，不重複同步／dispatch
  const callsAfterFirst = ctx.__fake.fetchCalls.length;
  ctx.__fake.setNow(new Date('2026-12-25T04:14:00Z')); // 12:14
  const skipSameSlot = ctx.syncDayPilot();
  assert.strictEqual(skipSameSlot.ok, true);
  assert.strictEqual(skipSameSlot.skipped, 'slot-done');
  assert.strictEqual(ctx.__fake.fetchCalls.length, callsAfterFirst);

  // 下一個 15 分鐘時段（12:15）再次同步並 dispatch
  ctx.__fake.setNow(new Date('2026-12-25T04:15:00Z'));
  const resNext = ctx.syncDayPilot();
  assert.strictEqual(resNext.ok, true, JSON.stringify(resNext));
  assert.strictEqual(ctx.__fake.props.DAY_PILOT_LAST_TRIGGER_SLOT, '20261225-12-1');
  assert.strictEqual(ctx.__fake.props.BOARD_AUTO_RENDER_LAST_SLOT, '20261225-12-1');
  assert.strictEqual(ctx.__fake.props.BOARD_AUTO_RENDER_LAST_AT, '2026-12-25T12:15:00');
  assert.strictEqual(
    ctx.__fake.fetchCalls.filter((c) => /actions\/workflows\/kindle-board\.yml\/dispatches$/.test(c.url)).length,
    2
  );

  // daypilot_status 端點包含自動產圖診斷欄位（不暴露 token）
  const statusRes = ctx.codeServeDayPilotStatus_({ key: 'tok' });
  const status = JSON.parse(statusRes.getContent());
  assert.strictEqual(status.ok, true);
  assert.strictEqual(status.board_auto_render_last_slot, '20261225-12-1');
  assert.strictEqual(status.board_auto_render_last_at, '2026-12-25T12:15:00');
  assert.strictEqual(status.board_auto_render_last_error, '');
  assert.strictEqual(statusRes.getContent().indexOf('gh-token'), -1);

  // 同步失敗（沒有更新 DayPilot 資料）時不 dispatch 產圖
  const propsFail = Object.assign({}, props);
  const ctxFail = makeContext({
    props: propsFail,
    now: new Date('2026-12-25T04:30:00Z'),
    fetch: (url) => {
      if (url === 'https://oauth2.googleapis.com/token') {
        return { getResponseCode: () => 200, getContentText: () => JSON.stringify({ access_token: 't' }) };
      }
      if (url.indexOf('api.github.com') !== -1) {
        return { getResponseCode: () => 204, getContentText: () => '' };
      }
      return { getResponseCode: () => 404, getContentText: () => '{}' };
    }
  });
  const bad = ctxFail.syncDayPilot();
  assert.strictEqual(bad.ok, false);
  assert.strictEqual(ctxFail.__fake.props.DAY_PILOT_LAST_TRIGGER_SLOT, '20261225-12-2');
  assert.strictEqual(ctxFail.__fake.props.BOARD_AUTO_RENDER_LAST_SLOT, undefined);
  assert.strictEqual(
    ctxFail.__fake.fetchCalls.filter((c) => /actions\/workflows\/kindle-board\.yml\/dispatches$/.test(c.url)).length,
    0
  );

  // 夜間（台北 23:00）觸發器：dpSyncEntry_ 直接 skipped、不呼叫 API、也不 dispatch
  const propsNight = Object.assign({}, ctx.__fake.props);
  const ctxNight = makeContext({ props: propsNight, now: new Date('2026-12-25T15:00:00Z') });
  const night = ctxNight.syncDayPilot();
  assert.strictEqual(night.skipped, 'outside-window');
  assert.strictEqual(ctxNight.__fake.fetchCalls.length, 0);
  assert.strictEqual(ctxNight.__fake.props.BOARD_AUTO_RENDER_LAST_SLOT, '20261225-12-1');
}

function testScheduledSyncClockQuarterGate() {
  const ctx = makeContext({ props: {}, now: NOW_FRI });
  const at = (iso) => new Date(iso);
  // 台北 04:59 → 窗外不執行、不標記
  let g = ctx.dpScheduledSyncGate_(at('2026-12-24T20:59:00Z'));
  assert.strictEqual(g.run, false);
  assert.strictEqual(g.skipped, 'outside-window');
  assert.strictEqual(ctx.__fake.props.DAY_PILOT_LAST_TRIGGER_SLOT, undefined);
  // 05:00 整點 → 第一個進來的分鐘執行 slot 0
  g = ctx.dpScheduledSyncGate_(at('2026-12-24T21:00:00Z'));
  assert.strictEqual(g.run, true);
  assert.strictEqual(g.slot, '20261225-05-0');
  // 05:01–05:14 同 slot 其他分鐘 → 跳過（每分鐘觸發器只放行一次）
  for (const mm of ['01', '07', '14']) {
    g = ctx.dpScheduledSyncGate_(at(`2026-12-24T21:${mm}:00Z`));
    assert.strictEqual(g.run, false);
    assert.strictEqual(g.skipped, 'slot-done');
  }
  // 05:15、05:30、05:45 各新 slot 執行
  for (const [iso, slot] of [
    ['2026-12-24T21:15:00Z', '20261225-05-1'],
    ['2026-12-24T21:30:00Z', '20261225-05-2'],
    ['2026-12-24T21:45:00Z', '20261225-05-3']
  ]) {
    g = ctx.dpScheduledSyncGate_(at(iso));
    assert.strictEqual(g.run, true, iso);
    assert.strictEqual(g.slot, slot);
  }
  // 22:30 與 22:45 仍可執行（23:00 才停）
  g = ctx.dpScheduledSyncGate_(at('2026-12-25T14:30:00Z'));
  assert.strictEqual(g.run, true);
  assert.strictEqual(g.slot, '20261225-22-2');
  g = ctx.dpScheduledSyncGate_(at('2026-12-25T14:45:00Z'));
  assert.strictEqual(g.run, true);
  assert.strictEqual(g.slot, '20261225-22-3');
  // 22:59 同 slot 跳過；23:00 窗外
  g = ctx.dpScheduledSyncGate_(at('2026-12-25T14:59:00Z'));
  assert.strictEqual(g.run, false);
  assert.strictEqual(g.skipped, 'slot-done');
  g = ctx.dpScheduledSyncGate_(at('2026-12-25T15:00:00Z'));
  assert.strictEqual(g.run, false);
  assert.strictEqual(g.skipped, 'outside-window');
}

function testManualSyncDispatchBoardRender() {
  const wb = makeWorkbook();
  const ctx = makeContext({
    sheets: wb.sheets,
    save: buildSave(),
    now: new Date('2026-12-25T15:30:00Z'), // 台北 23:30（定時同步窗外）
    props: {
      APP_PIN: '2224',
      DAY_PILOT_SA_KEY: '{"client_email":"x@y","private_key":"-----BEGIN PRIVATE KEY-----\\nk\\n-----END PRIVATE KEY-----\\n"}',
      DAY_PILOT_UID: 'uid-1',
      GH_TOKEN: 'gh-token',
      GH_REPO: 'owner/repo'
    }
  });
  const countDispatch = () => ctx.__fake.fetchCalls.filter(
    (c) => /actions\/workflows\/kindle-board\.yml\/dispatches$/.test(c.url)
  ).length;

  // 網頁「重新整理」：force 立即同步 → 即使 23:30 仍立即 dispatch 更新圖片
  const res = JSON.parse(JSON.stringify(ctx.refreshDayPilot('2224')));
  assert.strictEqual(res.ok, true, JSON.stringify(res));
  assert.strictEqual(res.data.tasks, 3);
  assert.strictEqual(countDispatch(), 1);
  assert.strictEqual(ctx.__fake.props.BOARD_AUTO_RENDER_LAST_AT, '2026-12-25T23:30:00');
  assert.strictEqual(ctx.__fake.props.BOARD_AUTO_RENDER_LAST_SLOT, undefined); // 手動不佔用定時 slot

  // 選單／action=daypilot_sync 手動同步也一樣每次 dispatch（force 不受同 slot 去重）
  const res2 = ctx.syncDayPilotNow();
  assert.strictEqual(res2.ok, true, JSON.stringify(res2));
  assert.strictEqual(countDispatch(), 2);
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
  testPrepareItemsAndWeatherRules,
  testScheduleItemsOnlyWritesAndEscape,
  testWeatherFailureDoesNotFailSync,
  testKindleReportLogRingBuffer,
  testReorderTasks,
  testBoardPreview,
  testDayPilotTodos,
  testTasksOnlyDayPilotTodos,
  testDailyResetSkipsTodos,
  testRefreshDayPilot,
  testBoardAutoRenderDispatch,
  testSyncTriggerAutoDispatchesBoard,
  testScheduledSyncClockQuarterGate,
  testManualSyncDispatchBoardRender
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
