/**
 * DayPilotSync.gs — 從 DayPilot 雲端存檔同步每日行程到「作業看板」的 Tasks / Schedule 工作表
 *
 * 資料流：
 *   DayPilot（Firestore users/{uid}/save/main 的 data 字串）
 *     ──服務帳戶 JWT → Firestore REST──▶ dpBuildDesired_()（純轉換）
 *     ──寫入──▶ Tasks 工作表（只動 id 前綴 dp_ 的列）＋ Schedule 工作表（只寫 periods 欄）
 *     ──既有──▶ GitHub Actions 產圖 → Kindle
 *
 * 指令碼屬性（專案設定 → 指令碼屬性）：
 *   DAY_PILOT_SA_KEY   必填。Firebase 專案 daypilot-608e2 的服務帳戶金鑰 JSON
 *                      （建議角色：Cloud Datastore 檢視者，唯讀）
 *   DAY_PILOT_UID      必填（或先填 DAY_PILOT_EMAIL 讓第一次同步自動查詢並快取）
 *                      Firebase Console → Authentication → 使用者 → 該帳號的 UID
 *   DAY_PILOT_EMAIL    選配。DAY_PILOT_UID 沒設時用來查 UID；查詢需要服務帳戶
 *                      對 Firebase Authentication 的讀取權限，沒有權限就改填 UID
 *   DAY_PILOT_LAST_SYNC_AT / DAY_PILOT_LAST_ERROR  由同步自動寫入，僅供除錯
 *   DAY_PILOT_LAST_TRIGGER_SLOT  由每分鐘觸發器自動寫入目前執行過的 15 分鐘時段（去重用）
 *
 * 轉換規則（2026-12-25 定案）：
 *   - 排除系統預設任務（fromPresetId 有值）、上週以前已完成的單次任務、
 *     已完成的專案殘留、週數耗盡的週期任務
 *   - 排除 isUnable：週期任務只認「本週」unableLog 的紀錄（跨週殘留的 isUnable
 *     不算——DayPilot 要等下次開啟才會 rollover）；單次任務的 isUnable 是永久的
 *   - Schedule.periods：每個星期幾「有 scheduledTime」的任務，依時間排序，
 *     每行「HH:mm 任務名稱」，已完成項目前加「✓ 」（行程只進 Schedule，不進 Tasks／待辦事項）
 *   - Schedule.items（必帶物品）：由 DayPilot 任務的 prepareItems 彙整（行程順序：
 *     有時間依時間升冪，無時間接在後面維持原順序；去重保留第一次），以「、」串接；
 *     再依 Open-Meteo 當日 precipitation_probability_max >= 40 於末尾加「雨傘」
 *     （天氣抓取失敗或無預報值則不加，不影響同步）。items 只由同步寫入，保留 periods。
 *   - Tasks（待辦事項）：改為讀取 DayPilot 存檔的 `todos` 陣列（ToDo 功能），不再把任務／行程寫進 Tasks。
 *     每筆 todo → id = 'dp_todo_' + todo.id、date = 'DAILY'、category = '其他'、task = text、
 *     note = ''、done = (isDone === true)；全部 todos（含已完成）都會同步，由網頁／看板以刪除線顯示，
 *     直到使用者在 DayPilot 刪除。舊存檔沒有 todos key → 視為空清單（會清空所有舊 dp_ 列）。
 *     空白／缺 id／缺 text 的項目略過，重複 id 只取第一筆；只更新／清除 dp_ 列，手動列不動。
 *     （沒有 scheduledTime 的 mission 只貢獻 prepareItems 到 Schedule.items，不再加入 Tasks。）
 *
 * 執行方式：
 *   - syncDayPilot()    時間驅動觸發器（每分鐘執行，但以 15 分鐘時段閘門去重：台灣 05:00–22:59
 *                       的整點 :00／:15／:30／:45 所在時段第一次執行時才同步，讓 GAS 在整點與
 *                       接續每 15 分鐘更新資料並重繪看板；其餘分鐘直接返回）
 *                       同步成功寫入 Sheets 後由 dpSyncEntry_() 呼叫 codeMaybeDispatchScheduledBoard_()
 *                       dispatch GitHub Actions 看板產圖
 *   - syncDayPilotNow() 選單「⟳ 立即同步 DayPilot 行程」手動執行（略過時段限制、跳結果對話框；
 *                       同步成功後 force 立即 dispatch 產圖）
 *   - installDayPilotSyncTrigger() / removeDayPilotSyncTrigger() 管理觸發器
 * 注意：Apps Script 的 everyMinutes(15) 不會對齊 :00/:15/:30/:45（執行分鐘由 Google 浮動決定），
 * 所以觸發器改為 everyMinutes(1)，由 dpScheduledSyncGate_ 在每個 15 分鐘時段的首分鐘執行一次。
 */

var DP_PROJECT_ID_ = 'daypilot-608e2';
var DP_TZ_ = 'Asia/Taipei';
var DP_SCOPE_ = 'https://www.googleapis.com/auth/datastore https://www.googleapis.com/auth/identitytoolkit';
var DP_TASK_ID_PREFIX_ = 'dp_';
var DP_TODO_ID_PREFIX_ = 'dp_todo_';
var DP_DONE_PREFIX_ = '✓ ';
var DP_RAIN_UMBRELLA_POP_ = 40;  // 與 renderer/weather.py RAIN_UMBRELLA_POP 一致
var DP_UMBRELLA_ITEM_ = '雨傘';
var DP_DEFAULT_WEATHER_LAT_ = '25.036';
var DP_DEFAULT_WEATHER_LON_ = '121.446';
var DP_SYNC_HOUR_START_ = 5;   // 台灣時間 05:00 起同步
var DP_SYNC_HOUR_END_ = 23;    // 到 22:59 為止（06:00 第一次產圖前已有當天資料）

/* =====================================================================
 * 觸發器管理（Setup.gs 的選單與 setupAll 會呼叫）
 * ===================================================================== */

/**
 * 安裝 syncDayPilot 觸發器（先移除舊的，避免重複）。
 * 每分鐘執行一次，但 syncDayPilot() 內的 dpScheduledSyncGate_ 以 15 分鐘時段去重，
 * 因此實際只在台灣時間 05:00–22:59 的 :00／:15／:30／:45 所在時段執行同步與產圖（夜間直接返回）。
 * 註：不用 everyMinutes(15) 是因為 Apps Script 無法保證對齊整點，會偏移到任意分鐘（例如 :11/:26/:41/:56）。
 */
function installDayPilotSyncTrigger() {
  removeDayPilotSyncTrigger();
  var trigger = ScriptApp.newTrigger('syncDayPilot')
    .timeBased()
    .everyMinutes(1)
    .create();
  return { ok: true, triggerId: trigger.getUniqueId() };
}

/**
 * 移除所有 syncDayPilot 觸發器。
 */
function removeDayPilotSyncTrigger() {
  var removed = 0;
  var triggers = ScriptApp.getProjectTriggers();
  for (var i = 0; i < triggers.length; i++) {
    if (triggers[i].getHandlerFunction() === 'syncDayPilot') {
      ScriptApp.deleteTrigger(triggers[i]);
      removed++;
    }
  }
  return { ok: true, removed: removed };
}

/* =====================================================================
 * 入口
 * ===================================================================== */

/**
 * 時間驅動觸發器入口。同步失敗只記錄（DAY_PILOT_LAST_ERROR）並回傳失敗結果，
 * 不會改動任何工作表（讀不到就是不寫，絕不清空看板）。
 * 同步成功寫入後會由 dpSyncEntry_ 順便 dispatch 看板產圖。
 */
function syncDayPilot() {
  var gate = dpScheduledSyncGate_(new Date());
  if (!gate.run) return { ok: true, skipped: gate.skipped, slot: gate.slot || '' };
  try {
    var res = dpSyncEntry_(false);
    if (res && res.skipped) return res;
    console.log('DayPilot sync: ' + JSON.stringify(res));
    return res;
  } catch (err) {
    var msg = errMessage_(err);
    console.error('DayPilot sync failed: ' + msg + (err && err.stack ? '\n' + err.stack : ''));
    dpSetLastRun_(false, msg);
    return { ok: false, error: msg };
  }
}

/**
 * 選單「⟳ 立即同步 DayPilot 行程」：略過時段限制，並以對話框回報結果。
 */
function syncDayPilotNow() {
  var res;
  try {
    res = dpSyncEntry_(true);
    if (res && !res.skipped) console.log('DayPilot sync (manual): ' + JSON.stringify(res));
  } catch (err) {
    var msg = errMessage_(err);
    console.error('DayPilot sync (manual) failed: ' + msg + (err && err.stack ? '\n' + err.stack : ''));
    dpSetLastRun_(false, msg);
    res = { ok: false, error: msg };
  }
  var text = res.ok
    ? 'DayPilot 同步完成\n' + dpSummaryText_(res)
    : 'DayPilot 同步失敗：' + (res.error || '未知錯誤');
  try {
    SpreadsheetApp.getUi().alert(text);
  } catch (e) {
    // 從編輯器執行沒有 UI，忽略
  }
  return res;
}

/* =====================================================================
 * 同步主流程
 * ===================================================================== */

function dpSyncEntry_(force) {
  var props = getScriptProps_();
  var saKey = props.getProperty('DAY_PILOT_SA_KEY');
  var uid = String(props.getProperty('DAY_PILOT_UID') || '').trim();
  var email = String(props.getProperty('DAY_PILOT_EMAIL') || '').trim();

  if (!saKey || (!uid && !email)) {
    if (!force) return { ok: true, skipped: 'not-configured' };
    throw new Error('尚未設定 DayPilot 同步的指令碼屬性：DAY_PILOT_SA_KEY、DAY_PILOT_UID（或 DAY_PILOT_EMAIL）');
  }

  var now = new Date();
  if (!force && !dpInSyncWindow_(now)) return { ok: true, skipped: 'outside-window' };

  var token = dpAccessToken_(saKey);

  if (!uid) {
    uid = dpLookupUidByEmail_(token, email);
    if (!uid) {
      throw new Error('找不到 ' + email + ' 對應的 Firebase 使用者。請到 Firebase Console → Authentication → 使用者複製 UID，填入指令碼屬性 DAY_PILOT_UID');
    }
    props.setProperty('DAY_PILOT_UID', uid);
  }

  var save = dpFetchSave_(token, uid);
  var desired = dpBuildDesired_(save, now);
  var stats = withScriptLock_(function () {
    return dpApplyDesired_(desired);
  });

  dpSetLastRun_(true, '');
  // 更新完 DayPilot 資料後順便觸發看板產圖（定時同步走 15 分鐘 slot 去重；手動同步 force 立即 dispatch）
  try {
    codeMaybeDispatchScheduledBoard_(now, !!force);
  } catch (dispatchErr) {
    dpWarn_('看板自動產圖觸發失敗：' + errMessage_(dispatchErr));
  }
  return {
    ok: true,
    today: desired.today,
    weekday: desired.weekday,
    tasks: desired.tasks.length,
    inserted: stats.inserted,
    updated: stats.updated,
    cleared: stats.cleared,
    scheduleUpdated: stats.scheduleUpdated,
    itemsUpdated: stats.itemsUpdated
  };
}

function dpInSyncWindow_(now) {
  var hour = Number(Utilities.formatDate(now, DP_TZ_, 'H'));
  return hour >= DP_SYNC_HOUR_START_ && hour < DP_SYNC_HOUR_END_;
}

/**
 * 定時觸發器的 15 分鐘時段閘門（每分鐘觸發器每個 slot 只放行一次）。
 * 每個 slot 第一次被呼叫時（正常為 :00／:15／:30／:45 的那一分鐘）標記並放行；
 * 同一 slot 的其他分鐘直接跳過，因此實際同步與產圖會在每個整點與接續的每 15 分鐘發生。
 * 窗外（台北 23:00–04:59）直接跳過、不標記。
 */
function dpScheduledSyncGate_(now) {
  if (!dpInSyncWindow_(now)) return { run: false, skipped: 'outside-window' };
  var minute = Number(Utilities.formatDate(now, DP_TZ_, 'mm'));
  var slot = Utilities.formatDate(now, DP_TZ_, 'yyyyMMdd-HH') + '-' + Math.floor(minute / 15);
  var props = getScriptProps_();
  if (props.getProperty('DAY_PILOT_LAST_TRIGGER_SLOT') === slot) {
    return { run: false, skipped: 'slot-done', slot: slot };
  }
  props.setProperty('DAY_PILOT_LAST_TRIGGER_SLOT', slot);
  return { run: true, slot: slot };
}

function dpSetLastRun_(ok, msg) {
  try {
    var props = getScriptProps_();
    props.setProperty('DAY_PILOT_LAST_SYNC_AT', Utilities.formatDate(new Date(), DP_TZ_, "yyyy-MM-dd'T'HH:mm:ss"));
    props.setProperty('DAY_PILOT_LAST_ERROR', ok ? '' : String(msg || '').slice(0, 500));
  } catch (e) {
    // 狀態紀錄失敗不影響同步
  }
}

function dpSummaryText_(res) {
  var weekdays = ['一', '二', '三', '四', '五', '六', '日'];
  return '今日 ' + res.today + '（週' + (weekdays[res.weekday - 1] || '') + '）\n' +
    '任務 ' + res.tasks + ' 筆（新增 ' + res.inserted + '、更新 ' + res.updated + '、清除 ' + res.cleared + '）\n' +
    '每週行程更新 ' + res.scheduleUpdated + ' 天、必帶物品更新 ' + (res.itemsUpdated || 0) + ' 天';
}

/** 一行 warning（相容沒有 console.warn 的執行環境／測試 stub）。 */
function dpWarn_(msg) {
  try {
    if (console && typeof console.warn === 'function') console.warn(msg);
    else console.log('WARN ' + msg);
  } catch (e) {
    // 忽略 logging 錯誤
  }
}

/**
 * 讀取 Open-Meteo 7 天降雨機率（precipitation_probability_max），回傳 { 'yyyy-MM-dd': number }。
 * 使用與 renderer/weather.py 相同的預設座標，可用指令碼屬性 WEATHER_LAT／WEATHER_LON 覆寫。
 * 任何錯誤（網路、HTTP 非 200、JSON 格式）都只記一行 warning 並回空 map，不讓同步失敗。
 */
function dpFetchRainProbabilities_(now) {
  var map = {};
  var lastErr = null;
  for (var attempt = 1; attempt <= 2; attempt++) {
    try {
      var props = getScriptProps_();
      var lat = String(props.getProperty('WEATHER_LAT') || '').trim() || DP_DEFAULT_WEATHER_LAT_;
      var lon = String(props.getProperty('WEATHER_LON') || '').trim() || DP_DEFAULT_WEATHER_LON_;
      var url = 'https://api.open-meteo.com/v1/forecast?latitude=' + encodeURIComponent(lat) +
        '&longitude=' + encodeURIComponent(lon) +
        '&daily=precipitation_probability_max&timezone=Asia%2FTaipei&forecast_days=7';
      var res = UrlFetchApp.fetch(url, { muteHttpExceptions: true });
      var code = res && typeof res.getResponseCode === 'function' ? res.getResponseCode() : 200;
      if (code !== 200) throw new Error('HTTP ' + code);
      var json = JSON.parse(res.getContentText());
      var daily = json && json.daily;
      var times = daily && daily.time;
      var pops = daily && daily.precipitation_probability_max;
      if (!Array.isArray(times) || !Array.isArray(pops)) throw new Error('回應缺少 daily 預報陣列');
      for (var i = 0; i < times.length; i++) {
        var dateStr = String(times[i] === null || times[i] === undefined ? '' : times[i]).trim();
        var pop = pops[i];
        if (dateStr && typeof pop === 'number' && isFinite(pop)) map[dateStr] = pop;
      }
      try {
        if (props.getProperty('DAY_PILOT_LAST_WEATHER_WARN')) props.deleteProperty('DAY_PILOT_LAST_WEATHER_WARN');
      } catch (e) {
        // 狀態紀錄失敗不影響同步
      }
      return map;
    } catch (err) {
      lastErr = err;
      if (attempt < 2) {
        try {
          if (Utilities && typeof Utilities.sleep === 'function') Utilities.sleep(400);
        } catch (e) {
          // 測試環境沒有 Utilities.sleep 時直接重試
        }
      }
    }
  }
  try {
    getScriptProps_().setProperty(
      'DAY_PILOT_LAST_WEATHER_WARN',
      Utilities.formatDate(new Date(), DP_TZ_, "yyyy-MM-dd'T'HH:mm:ss") + ' ' + errMessage_(lastErr)
    );
  } catch (e) {
    // 狀態紀錄失敗不影響同步
  }
  dpWarn_('DayPilot 同步：Open-Meteo 天氣預報抓取失敗，本次略過雨傘規則（' + errMessage_(lastErr) + '）');
  return map;
}

/* =====================================================================
 * Google API：服務帳戶 token、查 UID、讀 Firestore
 * ===================================================================== */

function dpB64Url_(value) {
  return Utilities.base64EncodeWebSafe(value).replace(/=+$/g, '');
}

/**
 * 用服務帳戶金鑰 JSON 換取 access token（JWT Bearer grant，RS256）。
 * 不需要任何外部程式庫。
 */
function dpAccessToken_(saKeyJson) {
  var sa;
  try {
    sa = JSON.parse(saKeyJson);
  } catch (e) {
    throw new Error('DAY_PILOT_SA_KEY 不是有效的 JSON（請貼上 Firebase 下載的服務帳戶金鑰檔內容）');
  }
  if (!sa || !sa.client_email || !sa.private_key) {
    throw new Error('DAY_PILOT_SA_KEY 缺少 client_email 或 private_key');
  }

  var nowSec = Math.floor(Date.now() / 1000);
  var header = dpB64Url_(JSON.stringify({ alg: 'RS256', typ: 'JWT' }));
  var claims = dpB64Url_(JSON.stringify({
    iss: sa.client_email,
    scope: DP_SCOPE_,
    aud: 'https://oauth2.googleapis.com/token',
    iat: nowSec,
    exp: nowSec + 3600
  }));
  var signingInput = header + '.' + claims;
  var signature = Utilities.computeRsaSha256Signature(signingInput, sa.private_key);
  var jwt = signingInput + '.' + dpB64Url_(signature);

  var res = UrlFetchApp.fetch('https://oauth2.googleapis.com/token', {
    method: 'post',
    payload: {
      grant_type: 'urn:ietf:params:oauth:grant-type:jwt-bearer',
      assertion: jwt
    },
    muteHttpExceptions: true
  });
  var body = res.getContentText();
  if (res.getResponseCode() !== 200) {
    throw new Error('取得 Google access token 失敗（HTTP ' + res.getResponseCode() + '）：' + dpShort_(body));
  }
  var json;
  try {
    json = JSON.parse(body);
  } catch (e) {
    throw new Error('取得 Google access token 的回應不是 JSON');
  }
  if (!json || !json.access_token) throw new Error('token 回應缺少 access_token');
  return json.access_token;
}

/**
 * 以 Email 查 Firebase Authentication 的 uid（Identity Toolkit accounts:lookup）。
 * 找不到回空字串；權限不足時丟出含提示的錯誤。
 */
function dpLookupUidByEmail_(token, email) {
  var url = 'https://identitytoolkit.googleapis.com/v1/projects/' + DP_PROJECT_ID_ + '/accounts:lookup';
  var res = UrlFetchApp.fetch(url, {
    method: 'post',
    contentType: 'application/json',
    headers: { Authorization: 'Bearer ' + token },
    payload: JSON.stringify({ email: [email] }),
    muteHttpExceptions: true
  });
  var body = res.getContentText();
  if (res.getResponseCode() === 404) return '';
  if (res.getResponseCode() !== 200) {
    throw new Error('用 DAY_PILOT_EMAIL 查詢 UID 失敗（HTTP ' + res.getResponseCode() + '）：' + dpShort_(body) +
      '。請改到 Firebase Console → Authentication → 使用者複製 UID，填入指令碼屬性 DAY_PILOT_UID');
  }
  var json;
  try {
    json = JSON.parse(body);
  } catch (e) {
    return '';
  }
  var users = (json && Array.isArray(json.users)) ? json.users : [];
  var localId = users.length && users[0] ? String(users[0].localId || '') : '';
  return localId;
}

/**
 * 讀取 Firestore users/{uid}/save/main 的 data 字串並解析成存檔物件。
 * 讀不到一律丟錯（不寫任何工作表）——「讀不到」不等於「沒有任務」。
 */
function dpFetchSave_(token, uid) {
  var url = 'https://firestore.googleapis.com/v1/projects/' + DP_PROJECT_ID_ +
    '/databases/(default)/documents/users/' + encodeURIComponent(uid) + '/save/main';
  var res = UrlFetchApp.fetch(url, {
    headers: { Authorization: 'Bearer ' + token },
    muteHttpExceptions: true
  });
  var body = res.getContentText();
  var code = res.getResponseCode();
  if (code === 404) {
    throw new Error('找不到雲端存檔（users/' + uid + '/save/main）：這個帳號尚未啟用 DayPilot 雲端同步，或 UID 不正確');
  }
  if (code !== 200) {
    throw new Error('讀取 Firestore 失敗（HTTP ' + code + '）：' + dpShort_(body));
  }
  var doc;
  try {
    doc = JSON.parse(body);
  } catch (e) {
    throw new Error('Firestore 回應不是 JSON');
  }
  var dataStr = doc && doc.fields && doc.fields.data && doc.fields.data.stringValue;
  if (!dataStr) throw new Error('雲端存檔文件缺少 data 欄位');
  var save;
  try {
    save = JSON.parse(dataStr);
  } catch (e) {
    throw new Error('雲端存檔 data 不是有效 JSON');
  }
  if (!save || typeof save !== 'object') throw new Error('雲端存檔格式不符');
  return save;
}

function dpShort_(text) {
  var s = String(text === null || text === undefined ? '' : text).replace(/\s+/g, ' ').trim();
  return s.length > 200 ? s.slice(0, 200) + '…' : s;
}

/* =====================================================================
 * 純轉換：DayPilot 存檔 → 看板 Tasks / Schedule
 * ===================================================================== */

/**
 * 將 DayPilot 存檔轉成看板要的內容：
 *   { today, weekday, weekDates, schedule: {1..7: 文字}, items: {1..7: 文字},
 *     tasks: [{id,date,category,task,note,done}] }
 * schedule／items 來自 weeklyMissions 的行程與 prepareItems；
 * tasks 只來自 DayPilot 的 todos（ToDo 功能），不包含任何 mission。
 */
function dpBuildDesired_(save, now, rainProbabilities) {
  var week = dpWeekInfo_(now);
  var monday = week.monday;
  var today = week.today;
  var sunday = week.sunday;
  var completed = dpCompletedMaps_(save, monday, today);
  var unableThisWeek = dpUnableThisWeekIds_(save, monday, sunday);
  var completedProjects = dpCompletedProjectIds_(save);
  var weekly = (save && save.weeklyMissions && typeof save.weeklyMissions === 'object') ? save.weeklyMissions : {};
  var rainByDate = rainProbabilities === undefined
    ? dpFetchRainProbabilities_(now)
    : (rainProbabilities || {});

  var schedule = {};
  var items = {};

  for (var w = 1; w <= 7; w++) {
    var dateStr = week.weekDates[w];
    var list = Array.isArray(weekly[String(w)]) ? weekly[String(w)] : [];
    var lines = [];
    var itemEntries = [];
    for (var i = 0; i < list.length; i++) {
      var m = list[i];
      if (!m || !m.id || !m.name) continue;
      var srcId = String(m.id);
      var name = String(m.name).trim();
      if (!name) continue;
      if (dpIsPresetMission_(m)) continue;
      if (m.projectId && completedProjects[String(m.projectId)]) continue;
      if (dpExpiredByWeekCount_(m, monday)) continue;
      if (!dpStartedBy_(m.startDate, dateStr)) continue;

      var recurring = m.isRecurring === true;
      // 週期任務的 isUnable 會跨週殘留（要等 DayPilot 下次開啟才 reset）→ 只認本週 unableLog 的紀錄
      var unable = m.isUnable === true && (recurring ? unableThisWeek[srcId] === true : true);
      if (unable) continue;

      var inWeekDone = completed.thisWeek[srcId] === true;
      var lastDone = completed.lastDate[srcId] || '';
      var done;
      if (recurring) {
        // 不能直接信 isCompleted：DayPilot 若還沒開啟本週，存檔停在上一週的 true
        done = inWeekDone;
      } else if (m.isCompleted === true) {
        // 上週以前就完成的單次任務不再每週出現在看板上
        if (!inWeekDone && !(lastDone && lastDone >= monday)) continue;
        done = true;
      } else {
        done = inWeekDone;
      }

      var time = dpTimeHm_(m.scheduledTime);
      if (time) lines.push({ time: time, text: (done ? DP_DONE_PREFIX_ : '') + time + ' ' + name, order: i });
      itemEntries.push({ time: time, order: i, items: dpNormalizePrepareItems_(m.prepareItems) });

      // 所有 mission（含沒有 scheduledTime 的）都不再寫入 Tasks；待辦事項只來自存檔的 todos
    }
    lines.sort(function (a, b) {
      if (a.time !== b.time) return a.time < b.time ? -1 : 1;
      return a.order - b.order;
    });
    schedule[w] = lines.map(function (x) { return x.text; }).join('\n');

    itemEntries.sort(dpPrepareEntryOrder_);
    var weekItems = [];
    var seenItem = {};
    for (var e = 0; e < itemEntries.length; e++) {
      var parts = itemEntries[e].items;
      for (var p = 0; p < parts.length; p++) {
        var item = parts[p];
        if (!seenItem[item]) {
          seenItem[item] = true;
          weekItems.push(item);
        }
      }
    }
    var weatherDate = dpNextOccurrenceDate_(week, w);
    var pop = weatherDate && rainByDate[weatherDate];
    if (typeof pop === 'number' && isFinite(pop) && pop >= DP_RAIN_UMBRELLA_POP_) {
      if (weekItems.indexOf(DP_UMBRELLA_ITEM_) === -1) weekItems.push(DP_UMBRELLA_ITEM_);
    }
    items[w] = weekItems.join('、');
  }

  return {
    today: today,
    weekday: week.todayWeekday,
    weekDates: week.weekDates,
    schedule: schedule,
    items: items,
    tasks: dpBuildTodoTasks_(save)
  };
}

/**
 * DayPilot ToDo 清單 → Tasks 列。
 *   id = dp_todo_<todo.id>、date = DAILY、category = 其他、task = text、note = ''、done = isDone
 * 保留 todos 陣列順序；略過非物件、缺 id、缺文字與重複 id 的項目。
 */
function dpBuildTodoTasks_(save) {
  var todos = save && Array.isArray(save.todos) ? save.todos : [];
  var tasks = [];
  var seen = {};
  for (var i = 0; i < todos.length; i++) {
    var td = todos[i];
    if (!td || typeof td !== 'object') continue;
    var srcId = String(td.id === null || td.id === undefined ? '' : td.id).trim();
    if (!srcId) continue;
    var text = String(td.text === null || td.text === undefined ? '' : td.text)
      .replace(/\r\n?/g, '\n')
      .trim();
    if (!text) continue;
    var taskId = DP_TODO_ID_PREFIX_ + srcId;
    if (seen[taskId]) continue;
    seen[taskId] = true;
    tasks.push({
      id: taskId,
      date: 'DAILY',
      category: '其他',
      task: text,
      note: '',
      done: td.isDone === true
    });
  }
  return tasks;
}

/** prepareItems 正規化：非字串陣列或含非字串元素 → []；字串 trim、略過空字串。 */
function dpNormalizePrepareItems_(raw) {
  if (!Array.isArray(raw)) return [];
  var out = [];
  for (var i = 0; i < raw.length; i++) {
    if (typeof raw[i] !== 'string') return [];
    var s = raw[i].trim();
    if (s) out.push(s);
  }
  return out;
}

/** 必帶物品收集順序：有時間者依時間升冪（同時間維持原順序），無時間者接在後面維持原順序。 */
function dpPrepareEntryOrder_(a, b) {
  var at = a.time || '';
  var bt = b.time || '';
  if (at && bt) {
    if (at !== bt) return at < bt ? -1 : 1;
    return a.order - b.order;
  }
  if (at && !bt) return -1;
  if (!at && bt) return 1;
  return a.order - b.order;
}

/** 該 weekday 從今天起算的下一次出現日（今天含在內，yyyy-MM-dd）。 */
function dpNextOccurrenceDate_(week, weekday) {
  var dateStr = week.weekDates[weekday];
  if (!dateStr) return '';
  if (dateStr >= week.today) return dateStr;
  var ms = dpParseUtcMs_(dateStr);
  if (ms === null) return dateStr;
  return dpFormatUtcDate_(ms + 7 * 86400000);
}

/**
 * 以 Asia/Taipei 算出今天、本週週一到週日日期（yyyy-MM-dd）。
 * 星期幾用 UTC 正規化計算，避開日光節約與本地時區細節。
 */
function dpWeekInfo_(now) {
  var today = Utilities.formatDate(now, DP_TZ_, 'yyyy-MM-dd');
  var parts = today.split('-');
  var utc = Date.UTC(Number(parts[0]), Number(parts[1]) - 1, Number(parts[2]));
  var dow = new Date(utc).getUTCDay(); // 0=週日
  var iso = dow === 0 ? 7 : dow;
  var mondayUtc = utc - (iso - 1) * 86400000;
  var weekDates = {};
  for (var w = 1; w <= 7; w++) {
    weekDates[w] = dpFormatUtcDate_(mondayUtc + (w - 1) * 86400000);
  }
  return {
    today: today,
    todayWeekday: iso,
    monday: weekDates[1],
    sunday: weekDates[7],
    weekDates: weekDates
  };
}

function dpFormatUtcDate_(ms) {
  var d = new Date(ms);
  return d.getUTCFullYear() + '-' + dpPad2_(d.getUTCMonth() + 1) + '-' + dpPad2_(d.getUTCDate());
}

function dpPad2_(n) {
  return (n < 10 ? '0' : '') + n;
}

function dpParseUtcMs_(dateStr) {
  var m = String(dateStr || '').trim().match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return null;
  var y = Number(m[1]);
  var mo = Number(m[2]);
  var d = Number(m[3]);
  var ms = Date.UTC(y, mo - 1, d);
  var chk = new Date(ms);
  if (chk.getUTCFullYear() !== y || chk.getUTCMonth() !== mo - 1 || chk.getUTCDate() !== d) return null;
  return ms;
}

/** 系統預設任務（fromPresetId 有值）不上看板 */
function dpIsPresetMission_(m) {
  var p = m.fromPresetId;
  return p !== null && p !== undefined && String(p).trim() !== '';
}

/** 與 DayPilot startedBy 同語意：startDate 空字串＝已開始 */
function dpStartedBy_(startDate, dateStr) {
  var s = String(startDate === null || startDate === undefined ? '' : startDate).trim();
  if (!s) return true;
  return dateStr >= s;
}

/** 週期任務的週數是否已耗盡（與 GameState._isRemovedByRollover 同語意） */
function dpExpiredByWeekCount_(m, mondayStr) {
  if (m.isRecurring !== true) return false;
  if (m.weekCount === null || m.weekCount === undefined) return false;
  var wc = Number(m.weekCount);
  if (!isFinite(wc)) return false;
  var ws = String(m.weekStart || '').trim();
  if (!ws) return false;
  if (ws > mondayStr) return false; // 尚未開始的群組不會耗盡
  var a = dpParseUtcMs_(ws);
  var b = dpParseUtcMs_(mondayStr);
  if (a === null || b === null) return false;
  return Math.floor((b - a) / 604800000) >= wc;
}

/**
 * completedLog 索引：
 *   lastDate: id → 最後一次完成的日期（yyyy-MM-dd）
 *   thisWeek: 本週（週一～今天）有完成紀錄的 id 集合
 */
function dpCompletedMaps_(save, monday, today) {
  var lastDate = {};
  var thisWeek = {};
  var log = save && save.completedLog;
  if (log && typeof log === 'object') {
    for (var key in log) {
      if (!Object.prototype.hasOwnProperty.call(log, key)) continue;
      var arr = log[key];
      if (!Array.isArray(arr)) continue;
      var inWeek = key >= monday && key <= today;
      for (var i = 0; i < arr.length; i++) {
        var e = arr[i];
        if (!e || !e.id) continue;
        var id = String(e.id);
        if (!lastDate[id] || key > lastDate[id]) lastDate[id] = key;
        if (inWeek) thisWeek[id] = true;
      }
    }
  }
  return { lastDate: lastDate, thisWeek: thisWeek };
}

/** 本週 unableLog 裡出現過的任務 id */
function dpUnableThisWeekIds_(save, monday, sunday) {
  var ids = {};
  var log = save && save.unableLog;
  if (log && typeof log === 'object') {
    for (var key in log) {
      if (!Object.prototype.hasOwnProperty.call(log, key)) continue;
      if (key < monday || key > sunday) continue;
      var arr = log[key];
      if (!Array.isArray(arr)) continue;
      for (var i = 0; i < arr.length; i++) {
        var e = arr[i];
        if (e && e.id) ids[String(e.id)] = true;
      }
    }
  }
  return ids;
}

/** 已完成的專案 id（rollover 會清掉殘留的實例，同步時也一併排除） */
function dpCompletedProjectIds_(save) {
  var ids = {};
  var projects = save && save.projects;
  if (Array.isArray(projects)) {
    for (var i = 0; i < projects.length; i++) {
      var p = projects[i];
      if (!p || !p.id) continue;
      // 與 ProjectTask.isFinished 同語意：isCompleted 或 weeksDone 已達 totalWeeks
      var total = Number(p.totalWeeks);
      var done = Number(p.weeksDone);
      if (p.isCompleted === true || (isFinite(total) && total > 0 && isFinite(done) && done >= total)) {
        ids[String(p.id)] = true;
      }
    }
  }
  return ids;
}

/**
 * scheduledTime（ISO 字串）→ 'HH:mm'。DayPilot 存的是本地時間（無時區後綴）；
 * 若帶 Z 或時區位移則換算成 Asia/Taipei。
 */
function dpTimeHm_(iso) {
  if (iso === null || iso === undefined || iso === '') return '';
  var s = String(iso).trim();
  var m = /^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2})/.exec(s);
  if (!m) return '';
  if (/(Z|[+-]\d{2}:?\d{2})$/i.test(s)) {
    var d = new Date(s);
    if (!isNaN(d.getTime())) return Utilities.formatDate(d, DP_TZ_, 'HH:mm');
    return '';
  }
  return m[4] + ':' + m[5];
}

/* =====================================================================
 * 寫入工作表
 * ===================================================================== */

function dpApplyDesired_(desired) {
  var ss = SpreadsheetApp.getActiveSpreadsheet();
  var tasksSheet = ss.getSheetByName(CODE_TASKS_SHEET_);
  if (!tasksSheet) throw new Error('找不到 Tasks 工作表，請先執行 setupSheets()');
  var scheduleSheet = ss.getSheetByName(CODE_SCHEDULE_SHEET_);
  if (!scheduleSheet) throw new Error('找不到 Schedule 工作表，請先執行 setupSheets()');
  var stats = { inserted: 0, updated: 0, cleared: 0, scheduleUpdated: 0, itemsUpdated: 0 };
  dpApplyTasks_(tasksSheet, desired.tasks, stats);
  dpApplySchedule_(scheduleSheet, desired.schedule, desired.items, stats);
  return stats;
}

/**
 * Tasks 工作表：只動 id 前綴 dp_ 的列。
 *   - DayPilot 清單裡還在的 → 原地更新（位置不變）
 *   - 已不在清單的（刪除／無法完成／預設任務／上週已完成）→ 清空該列
 *   - 新任務 → 寫進空白列（id 與 task 欄皆空的列）
 */
function dpApplyTasks_(sheet, desiredTasks, stats) {
  var lastCol = Math.max(sheet.getLastColumn(), 1);
  var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
  var col = codeHeaderMap_(header);
  var required = ['id', 'date', 'category', 'task', 'note', 'done'];
  for (var r = 0; r < required.length; r++) {
    if (col[required[r]] === undefined) {
      throw new Error('Tasks 標題列缺少 ' + required[r] + ' 欄位，請重新執行 setupSheets()');
    }
  }
  var tz = SpreadsheetApp.getActiveSpreadsheet().getSpreadsheetTimeZone() || CODE_TZ_;
  var lastRow = sheet.getLastRow();
  var values = lastRow >= 2 ? sheet.getRange(2, 1, lastRow - 1, lastCol).getValues() : [];

  var desiredById = {};
  for (var i = 0; i < desiredTasks.length; i++) desiredById[desiredTasks[i].id] = desiredTasks[i];

  var existingRowById = {};
  var freeRows = [];
  var rowsToWrite = []; // { rowNumber, row }

  for (var idx = 0; idx < values.length; idx++) {
    var rowNum = idx + 2;
    var row = values[idx];
    var idVal = String(row[col.id] === null || row[col.id] === undefined ? '' : row[col.id]).trim();
    var taskVal = String(row[col.task] === null || row[col.task] === undefined ? '' : row[col.task]).trim();

    if (idVal.indexOf(DP_TASK_ID_PREFIX_) === 0) {
      if (existingRowById[idVal] || !desiredById[idVal]) {
        // 重複的 dp_ 列或已不在 DayPilot 清單 → 清空（只清 dp_ 自己的列）
        if (idVal || taskVal) {
          var cleared = row.slice();
          dpClearTaskRow_(cleared, col);
          rowsToWrite.push({ rowNumber: rowNum, row: cleared });
          stats.cleared++;
          freeRows.push(rowNum);
        }
        continue;
      }
      existingRowById[idVal] = rowNum;
      var t = desiredById[idVal];
      if (dpTaskRowDiffers_(row, col, t, tz)) {
        var updated = row.slice();
        dpFillTaskRow_(updated, col, t);
        rowsToWrite.push({ rowNumber: rowNum, row: updated });
        stats.updated++;
      }
    } else if (!idVal && !taskVal) {
      freeRows.push(rowNum); // 空白列可重用（核取方塊的 FALSE 不算資料）
    }
    // 其餘列＝看板手動新增的任務，不動
  }

  var nextNewRow = Math.max(lastRow + 1, 2);
  var insertedRows = [];
  for (var d = 0; d < desiredTasks.length; d++) {
    var nt = desiredTasks[d];
    if (existingRowById[nt.id]) continue;
    var targetRow = freeRows.length ? freeRows.shift() : nextNewRow++;
    var fresh = [];
    for (var c = 0; c < lastCol; c++) fresh.push('');
    dpFillTaskRow_(fresh, col, nt);
    rowsToWrite.push({ rowNumber: targetRow, row: fresh });
    insertedRows.push(targetRow);
    stats.inserted++;
  }

  for (var w = 0; w < rowsToWrite.length; w++) {
    var item = rowsToWrite[w];
    // 先設 '@' 純文字格式，避免 = 開頭文字被當公式或日期被自動轉型
    sheet.getRange(item.rowNumber, col.id + 1).setNumberFormat('@');
    sheet.getRange(item.rowNumber, col.date + 1).setNumberFormat('@');
    sheet.getRange(item.rowNumber, col.task + 1).setNumberFormat('@');
    if (col.note !== undefined) sheet.getRange(item.rowNumber, col.note + 1).setNumberFormat('@');
    sheet.getRange(item.rowNumber, 1, 1, lastCol).setValues([item.row]);
  }
  for (var n = 0; n < insertedRows.length; n++) {
    sheet.getRange(insertedRows[n], col.done + 1).insertCheckboxes();
  }
}

function dpClearTaskRow_(row, col) {
  row[col.id] = '';
  row[col.date] = '';
  if (col.category !== undefined) row[col.category] = '';
  row[col.task] = '';
  if (col.note !== undefined) row[col.note] = '';
  row[col.done] = false;
}

function dpFillTaskRow_(row, col, t) {
  row[col.id] = t.id;
  row[col.date] = t.date;
  if (col.category !== undefined) row[col.category] = t.category;
  row[col.task] = codePlainText_(t.task);
  if (col.note !== undefined) row[col.note] = codePlainText_(t.note || '');
  row[col.done] = !!t.done;
}

function dpTaskRowDiffers_(row, col, t, tz) {
  var idVal = String(row[col.id] === null || row[col.id] === undefined ? '' : row[col.id]).trim();
  if (idVal !== t.id) return true;
  if (codeNormalizeDate_(row[col.date], tz) !== t.date) return true;
  if (col.category !== undefined) {
    var cat = String(row[col.category] === null || row[col.category] === undefined ? '' : row[col.category]).trim();
    if (cat !== t.category) return true;
  }
  var taskVal = String(row[col.task] === null || row[col.task] === undefined ? '' : row[col.task]).trim();
  if (taskVal !== codePlainText_(t.task)) return true;
  if (col.note !== undefined) {
    var noteVal = String(row[col.note] === null || row[col.note] === undefined ? '' : row[col.note]).trim();
    if (noteVal !== codePlainText_(t.note || '')) return true;
  }
  return codeIsTrue_(row[col.done]) !== !!t.done;
}

/**
 * Schedule 工作表：periods（每日行程）與 items（必帶物品）都由 DayPilot 同步寫入；
 * 只更新這兩個欄位，其他欄位與其他列不動。內容相同就跳過；設 '@' 純文字格式、= 開頭加單引號。
 */
function dpApplySchedule_(sheet, scheduleByDay, itemsByDay, stats) {
  var lastRow = sheet.getLastRow();
  var lastCol = Math.max(sheet.getLastColumn(), 3);
  var header = sheet.getRange(1, 1, 1, lastCol).getValues()[0];
  var col = codeHeaderMap_(header);
  if (col.weekday === undefined || col.periods === undefined || col.items === undefined) {
    throw new Error('Schedule 標題列格式錯誤，請重新執行 setupSheets()');
  }
  itemsByDay = itemsByDay || {};

  var rowByWd = {};
  var existingPeriods = {};
  var existingItems = {};
  if (lastRow >= 2) {
    var values = sheet.getRange(2, 1, lastRow - 1, lastCol).getValues();
    for (var i = 0; i < values.length; i++) {
      var wd = Number(values[i][col.weekday]);
      if (wd >= 1 && wd <= 7 && Math.floor(wd) === wd && rowByWd[wd] === undefined) {
        rowByWd[wd] = i + 2;
        existingPeriods[wd] = String(values[i][col.periods] === null || values[i][col.periods] === undefined ? '' : values[i][col.periods]).trim();
        existingItems[wd] = String(values[i][col.items] === null || values[i][col.items] === undefined ? '' : values[i][col.items]).trim();
      }
    }
  }

  var nextRow = Math.max(lastRow + 1, 2);
  for (var w = 1; w <= 7; w++) {
    var desiredPeriods = String(scheduleByDay[w] || '').trim();
    var desiredItems = String(itemsByDay[w] === null || itemsByDay[w] === undefined ? '' : itemsByDay[w]).trim();
    var rowNum = rowByWd[w];
    var periodsChanged;
    var itemsChanged;
    if (rowNum !== undefined) {
      periodsChanged = existingPeriods[w] !== desiredPeriods;
      itemsChanged = existingItems[w] !== desiredItems;
      if (!periodsChanged && !itemsChanged) continue;
    } else {
      if (!desiredPeriods && !desiredItems) continue; // 沒有內容又不需要清空 → 不新增空列
      rowNum = nextRow++;
      sheet.getRange(rowNum, col.weekday + 1).setNumberFormat('0').setValue(w);
      rowByWd[w] = rowNum;
      periodsChanged = !!desiredPeriods;
      itemsChanged = !!desiredItems;
    }
    if (periodsChanged) {
      sheet.getRange(rowNum, col.periods + 1).setNumberFormat('@').setValue(codePlainText_(desiredPeriods));
      stats.scheduleUpdated++;
    }
    if (itemsChanged) {
      sheet.getRange(rowNum, col.items + 1).setNumberFormat('@').setValue(codePlainText_(desiredItems));
      stats.itemsUpdated++;
    }
  }
}
