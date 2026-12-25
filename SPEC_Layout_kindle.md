# Kindle Paperwhite 1 (EY21) 橫式電子紙看板 — 版面配置與渲染規格書 (`SPEC_Layout.md`)

本規格書定義「每日作業與課表電子紙看板」的**橫式黃金比例視覺排版、像素座標、E-Ink 灰階渲染管線與參考 SVG 模板**，供自動化產圖引擎（SVG + `resvg` + `Pillow`）與終端顯示腳本實作使用。

---

## 1. 畫布規格與硬體適配準則

### 1.1 輸出影像硬體規格
* **設計畫布尺寸（橫式）：** `1024 x 758` px（Kindle Paperwhite 1 原生 212 PPI 解析度）。
* **終端輸出尺寸（直式 Framebuffer）：** KPW1 的 `eips -g` 僅接受原生直式 `758 x 1024` px 圖像。雲端渲染完成 `1024 x 758` 橫式影像後，**必須旋轉 $90^\circ$（預設逆時針 `ROTATE_90` 或順時針 `ROTATE_270`，需與支架擺放方向一致）** 再輸出為最終 PNG。
* **色彩模式（強制）：** 必須為 **8-bit 灰階無透明層 PNG**（Pillow `img.convert("L")`，禁止 RGBA 或 24-bit RGB），避免 KPW1 `eips` 出現條紋亂碼或報錯。

### 1.2 E-Ink 212 PPI 視覺與字型規範
* **統一字型家族：** 全畫面強制使用無襯線黑體 **`Noto Sans TC`**（`Bold` / `Medium` / `Regular`）。**禁止使用標楷體或明體**，避免細筆畫在 212 PPI 螢幕上產生鋸齒或斷裂。
* **高對比灰階色票：**
  * 主文字 / 強調框：`#000000`（純黑）
  * 高亮反白區塊底色：`#1A1A1A`（深黑）搭配 `#FFFFFF`（純白字）
  * 次要文字 / 分隔線：`#333333`、`#555555`
  * 已完成任務 / 輔助說明：`#777777`
  * 標籤淺底 / 序號底色：`#E8E8E8`、`#F4F4F4`
  * 主背景：`#FFFFFF`（純白）
* **線條寬度下限：** 主要分隔線與核取方塊框線 $\ge 2\text{px}$（建議 `2px`～`3px`），次要虛線 $\ge 1.5\text{px}$。

---

## 2. 黃金比例區塊劃分 ($1 : 1.618$)

### 2.1 邊界預留與可用畫布
* **最左側預留區（`LEFT_MARGIN`）：** 預設 `20px`（`x: 0 ~ 20`）作為安全邊距。
  * *實作設定參數化：* 請將 `LEFT_MARGIN` 設為可調常數（若終端未停用 Kindle 原生 `framework` 頂部狀態列，橫放時需將此值調為 `40px`）。
* **底部系統狀態列：** 高度 `46px`（`y: 712 ~ 758`）。
* **核心內容可用畫布：** 寬 `1004px`（`x: 20 ~ 1024`） $\times$ 高 `712px`（`y: 0 ~ 712`）。

### 2.2 黃金分割座標表

| 區域 | 座標範圍 (`x`, `y`) | 寬 $\times$ 高 (px) | 比例依據 | 內容定位 |
| :--- | :--- | :--- | :--- | :--- |
| **左側預留區** | `x: 0 ~ 20`, `y: 0 ~ 758` | `20 x 758` | 固定留白 | Kindle 原生狀態列 / 邊框安全距 |
| **左欄：氣象區** | `x: 20 ~ 404`, `y: 0 ~ 272` | `384 x 272` | 寬 $38.2\%$ / 高 $38.2\%$ | 地區、時段標籤、向量天氣圖示、高低溫、降雨機率與雨具提醒 |
| **左欄：課表區** | `x: 20 ~ 404`, `y: 272 ~ 712` | `384 x 440` | 寬 $38.2\%$ / 高 $61.8\%$ | 今日／明日課表（最多 7 節）＋ 底部黑底白字「必帶物品提醒」 |
| **右欄：待辦區** | `x: 404 ~ 1024`, `y: 0 ~ 712` | `620 x 712` | 寬 $61.8\%$ / 高 $100\%$ | 日期、完成進度條、固定行高待辦事項清單 |
| **底部狀態列** | `x: 20 ~ 1024`, `y: 712 ~ 758` | `1004 x 46` | 固定高度 | 資料來源、`Sync` 同步時間、電池圖示與電量百分比 |

* **主分隔虛線：** 垂直線位於 `x = 404`（`y: 20 ~ 712`），`stroke="#333333"`、`stroke-width="2"`、`stroke-dasharray="8 6"`。
* **左欄次分隔虛線：** 水平線位於 `y = 272`（`x: 44 ~ 380`），`stroke="#666666"`、`stroke-width="1.5"`、`stroke-dasharray="5 5"`。

---

## 3. 各區塊元件與資料綁定規範

### 3.1 左上：氣象資訊區 (`x: 20~404, y: 0~272`)
* **時段切換邏輯（`smart_day`）：**
  * 台灣時間 `< 16:00`：顯示「今日」預報，右上角標籤為**白底黑框 `[今日]`**。
  * 台灣時間 $\ge 16:00$：自動切換為「明日」預報，右上角標籤改為**黑底白字 `[明日]`**。
* **元件構成：**
  1. 地區名稱（預設 `新北市新莊區`，`16px Bold`）與時段標籤。
  2. 向量天氣圖示（`96 x 85` px，依據天氣代碼切換：晴、多雲、陰、雨、雷雨）。
  3. 天氣描述（`20px Bold`）、高低溫（`44px Bold`，例：`16°–24°C`）、體感溫度（`16px Medium`）。
  4. 最高降雨機率（水滴圖示 ＋ `24px Bold` 百分比）。
  5. **雨具提示膠囊（`204 x 40` px 圓角黑底白字）：** 降雨機率 $\ge 40\%$ 時顯示 `建議攜帶雨具`；低於 $40\%$ 時改為白底黑框顯示 `降雨機率低` 或氣溫提醒（如低溫 $< 16^\circ\text{C}$ 顯示 `注意保暖外套`）。

### 3.2 左下：課表與必帶物品區 (`x: 20~404, y: 272~712`)
* **標題與切換邏輯：**
  * 與氣象區同步：`< 16:00` 顯示 `今日課表` ＋ 星期標籤；$\ge 16:00$ 顯示 `明日課表`（週五晚間至週日顯示 `下週一課表`）。
* **課表排版：**
  * 支援 1～7 節課。每節左側為 `28 x 28` 淺灰圓角數字徽章，右側為科目名稱（`24px Medium`）。
  * 若節次 $\le 5$ 節，採用單欄寬鬆間距（行高 `42px`）；若為 `6~7` 節，自動縮減行高至 `34px` 或改為雙欄排列，避免擠壓下方「必帶物品提醒」區塊。
* **必帶物品高亮框（`y: 592 ~ 688`, `336 x 96` px）：**
  * 若當日 `items` 非空：純黑圓角底框（`#1A1A1A`），頂部小標 `必帶物品提醒`（`#CCCCCC`, `16px`），主內容白字粗體（`22px`），支援自動折行最多 2 行。
  * 若 `items` 為空：改為淺灰虛線框顯示 `無特別攜帶物品`。

### 3.3 右欄：日期與待辦事項區 (`x: 404~1024, y: 0~712`)
* **頂部 Header（`y: 0 ~ 104`）：**
  * 左側：日期 `YYYY/MM/DD`（`44px Bold`）＋ 星期 `(五)`（`30px Bold`）。
  * 右側：完成統計 `已完成 X / Y`（`18px Bold`）＋ 進度條（寬 `160px`、高 `12px`，黑框白底填黑進度）。
  * 底部 `3px` 純黑實線分隔（`y = 104`）。
* **待辦清單（`y: 168 ~ 700`）：**
  * **固定行高 `76px`**（單頁最多顯示 **7 筆**；若超過 7 筆，第 7 筆下方或底部顯示 `...尚有 N 項未顯示`）。固定行高同時保留未來擴充「觸控熱區（`hotspots.txt`）」的座標對齊能力。
  * **排序規則：** 未完成（逾期 $\rightarrow$ 今日 $\rightarrow$ `DAILY` 例行）優先於已完成。
  * **三種列視覺狀態：**
    1. **一般未完成：** `28x28` 空心粗黑框（`3px`）＋ 淺灰黑框科目膠囊（`64x32`）＋ 任務文字（`26px Bold`）＋ 右對齊備註（`18px Medium`, `#555555`）。
    2. **逾期未完成：** 科目膠囊改為**黑底白字 `[逾期]`**，任務文字前綴 `[科目]`。
    3. **已完成：** 實心灰底白色打勾方塊（`#555555`）＋ 淡灰科目膠囊 ＋ 任務文字改 `#777777` 並加上 `text-decoration="line-through"` 刪除線。

### 3.4 底部系統狀態列 (`x: 20~1024, y: 712~758`)
* 左側：資料來源小字（`CWA + Open-Meteo · Google Sheets`，`15px`, `#666666`）。
* 右側：`Sync: MM/DD HH:MM` ＋ 向量電池圖示 ＋ `XX%`。
* **Kindle 橫放疊印實作細節：**
  * 由於 KPW1 原生 `eips` 印字不支援旋轉 $90^\circ$，若要於終端即時覆寫 `Sync` 與電量：
    * **推薦方案：** 在 KPW1 安裝 `FBInk`（`armel` 版），由雲端將此區域留白，終端腳本呼叫 `fbink` 指定旋轉參數疊印即時時間與 `gasgauge-info -s` 電量。
    * **替代方案（純雲端）：** 若暫不裝 `FBInk`，`Sync` 時間可由雲端直接渲染於圖片上（注意：此舉會使每次產圖 SHA-256 不同，需改以比對資料 JSON 雜湊來決定是否推送 Git）。

---

## 4. 雲端渲染管線實作建議

建議採用 **Jinja2 / Python 字串模板 $\rightarrow$ SVG $\rightarrow$ `resvg-py` 光柵化 $\rightarrow$ `Pillow` 灰階與旋轉** 的管線：

```python
# 產圖核心管線示意 (renderer/render_board.py)
# 1. 讀取資料並套用 Jinja2 模板產出完整 SVG 字串 (1024x758)
# 2. 使用 resvg_py (或 resvg CLI) 載入本地 NotoSansTC 字型檔，將 SVG 轉為 PNG bytes
# 3. 使用 Pillow 開啟 PNG bytes：
#    img = Image.open(io.BytesIO(png_bytes))
#    img = img.convert("L")                    # 強制轉為 8-bit 灰階 (無 Alpha)
#    img = img.transpose(Image.ROTATE_90)      # 旋轉為 758x1024 供 KPW1 eips 顯示
#    img.save(output_path, format="PNG", optimize=True)
```

* **中文字型處理：** GitHub Actions 執行環境預設不含繁體中文字型，Workflow 必須將 `NotoSansTC-Bold.ttf`、`NotoSansTC-Medium.ttf`、`NotoSansTC-Regular.ttf` 置於 `renderer/fonts/` 或於 CI 步驟快取下載，並明確傳遞字型目錄給 `resvg`。
* **長字串防溢出：** SVG `<text>` 不支援自動換行，Python 端在填入任務文字前，需依字元寬度（全形約 `1.0`、半形約 `0.55`）計算長度，超過單行上限（約 `16` 個全形字）時自動截斷加上 `…`。

---

## 5. 參考 SVG 視覺範本 (`board_template.svg`)

以下為完整的 `1024 x 758` 橫式黃金比例基準範本，可直接以瀏覽器開啟核對視覺效果，並作為動態模板的切版基準：

```xml
<svg xmlns="http://www.w3.org/2000/svg" width="1024" height="758" viewBox="0 0 1024 758">
  <defs>
    <style>
      .font-sans {
        font-family: 'Noto Sans TC', 'PingFang TC', 'Microsoft JhengHei', sans-serif;
      }
      .bold { font-weight: 700; }
      .medium { font-weight: 500; }
      .regular { font-weight: 400; }
    </style>
  </defs>

  <!-- 純白背景（E-Ink 最高對比） -->
  <rect x="0" y="0" width="1024" height="758" fill="#FFFFFF" />

  <!-- 1. 最左側 20px 預留區（正式產圖可移除淡灰底與虛線） -->
  <rect x="0" y="0" width="20" height="758" fill="#F4F4F4" />
  <line x1="20" y1="0" x2="20" y2="758" stroke="#CCCCCC" stroke-width="1" stroke-dasharray="4 4" />

  <!-- 2. 左右黃金比例分隔虛線 (x = 404) -->
  <line x1="404" y1="20" x2="404" y2="712" stroke="#333333" stroke-width="2" stroke-dasharray="8 6" />

  <!-- 3. 左上區：氣象資訊 (x: 20~404, y: 0~272) -->
  <g class="font-sans">
    <text x="44" y="48" font-size="16" class="bold" fill="#333333">新北市新莊區</text>
    <rect x="316" y="30" width="64" height="24" rx="4" fill="#FFFFFF" stroke="#000000" stroke-width="1.5" />
    <text x="348" y="47" font-size="14" class="bold" fill="#000000" text-anchor="middle">今日</text>

    <!-- 向量天氣圖示（雨雲） -->
    <g transform="translate(44, 68)" stroke="#000000" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round" fill="none">
      <path d="M22,56 H76 C86,56 92,49 92,40 C92,32 86,25 78,24 C75,11 63,3 49,3 C36,3 25,11 22,23 C12,24 5,32 5,41 C5,50 12,56 22,56 Z" />
      <line x1="28" y1="68" x2="22" y2="82" />
      <line x1="48" y1="68" x2="42" y2="82" />
      <line x1="68" y1="68" x2="62" y2="82" />
    </g>

    <!-- 天氣描述與高低溫 -->
    <text x="150" y="92" font-size="20" class="bold" fill="#000000">降雨・晴時多雲</text>
    <text x="148" y="144" font-size="44" class="bold" fill="#000000" letter-spacing="-1">16°–24°C</text>
    <text x="150" y="172" font-size="16" class="medium" fill="#555555">體感 15°–23°C</text>

    <!-- 降雨機率 -->
    <g transform="translate(44, 206)">
      <path d="M10,2 C10,2 2,13 2,19 C2,24 5.5,27 10,27 C14.5,27 18,24 18,19 C18,13 10,2 10,2 Z" fill="#000000" />
      <text x="26" y="11" font-size="13" class="medium" fill="#444444">最高降雨機率</text>
      <text x="26" y="36" font-size="24" class="bold" fill="#000000">70%</text>
    </g>

    <!-- 攜帶雨具膠囊提示 -->
    <rect x="176" y="206" width="204" height="40" rx="20" fill="#000000" />
    <g transform="translate(194, 215)" stroke="#FFFFFF" stroke-width="2" fill="none" stroke-linecap="round">
      <path d="M2,12 C2,5 7,1 12,1 C17,1 22,5 22,12 Z" fill="#FFFFFF" />
      <path d="M12,12 V19 C12,21 10.5,22 9,22" />
    </g>
    <text x="226" y="233" font-size="18" class="bold" fill="#FFFFFF">建議攜帶雨具</text>
  </g>

  <!-- 左欄上下黃金比例分隔虛線 (y = 272) -->
  <line x1="44" y1="272" x2="380" y2="272" stroke="#666666" stroke-width="1.5" stroke-dasharray="5 5" />

  <!-- 4. 左下區：課表與必帶物品 (x: 20~404, y: 272~712) -->
  <g class="font-sans">
    <text x="44" y="316" font-size="26" class="bold" fill="#000000">今日課表</text>
    <rect x="160" y="294" width="56" height="28" rx="6" fill="#000000" />
    <text x="188" y="314" font-size="16" class="bold" fill="#FFFFFF" text-anchor="middle">週五</text>

    <g font-size="24" class="medium" fill="#000000">
      <rect x="44" y="340" width="28" height="28" rx="4" fill="#E8E8E8" />
      <text x="58" y="361" font-size="18" class="bold" fill="#000000" text-anchor="middle">1</text>
      <text x="86" y="362">數學</text>

      <rect x="44" y="382" width="28" height="28" rx="4" fill="#E8E8E8" />
      <text x="58" y="403" font-size="18" class="bold" fill="#000000" text-anchor="middle">2</text>
      <text x="86" y="404">國語</text>

      <rect x="44" y="424" width="28" height="28" rx="4" fill="#E8E8E8" />
      <text x="58" y="445" font-size="18" class="bold" fill="#000000" text-anchor="middle">3</text>
      <text x="86" y="446">體育</text>

      <rect x="44" y="466" width="28" height="28" rx="4" fill="#E8E8E8" />
      <text x="58" y="487" font-size="18" class="bold" fill="#000000" text-anchor="middle">4</text>
      <text x="86" y="488">社團課</text>

      <rect x="44" y="508" width="28" height="28" rx="4" fill="#E8E8E8" />
      <text x="58" y="529" font-size="18" class="bold" fill="#000000" text-anchor="middle">5</text>
      <text x="86" y="530">吉他課</text>
    </g>

    <!-- 必帶物品高亮區塊 -->
    <rect x="44" y="592" width="336" height="96" rx="10" fill="#1A1A1A" />
    <text x="62" y="622" font-size="16" class="bold" fill="#CCCCCC">必帶物品提醒</text>
    <text x="62" y="654" font-size="22" class="bold" fill="#FFFFFF">運動服、水壺、吉他</text>
    <text x="62" y="678" font-size="16" class="regular" fill="#DDDDDD">無人機電池記得充飽</text>
  </g>

  <!-- 5. 右欄：日期標題與待辦事項 (x: 404~1024, y: 0~712) -->
  <g class="font-sans">
    <text x="434" y="76" font-size="44" class="bold" fill="#000000" letter-spacing="-0.5">2026/12/25</text>
    <text x="692" y="74" font-size="30" class="bold" fill="#333333">(五)</text>

    <!-- 右上角完成進度 -->
    <text x="994" y="52" font-size="18" class="bold" fill="#222222" text-anchor="end">已完成 1 / 5</text>
    <rect x="834" y="64" width="160" height="12" rx="6" fill="#FFFFFF" stroke="#000000" stroke-width="2" />
    <rect x="834" y="64" width="32" height="12" rx="6" fill="#000000" />

    <line x1="434" y1="104" x2="994" y2="104" stroke="#000000" stroke-width="3" />

    <text x="434" y="144" font-size="24" class="bold" fill="#000000">待辦事項</text>
    <text x="994" y="142" font-size="16" class="medium" fill="#555555" text-anchor="end">尚有 4 項未完成</text>

    <!-- 待辦列 1（未完成） -->
    <g transform="translate(434, 168)">
      <rect x="0" y="14" width="28" height="28" rx="4" fill="#FFFFFF" stroke="#000000" stroke-width="3" />
      <rect x="44" y="12" width="64" height="32" rx="6" fill="#EEEEEE" stroke="#000000" stroke-width="1.5" />
      <text x="76" y="34" font-size="18" class="bold" fill="#000000" text-anchor="middle">數學</text>
      <text x="122" y="36" font-size="26" class="bold" fill="#000000">Chap 2, p45–56</text>
      <text x="560" y="35" font-size="18" class="medium" fill="#555555" text-anchor="end">需簽名</text>
      <line x1="0" y1="68" x2="560" y2="68" stroke="#DDDDDD" stroke-width="1.5" stroke-dasharray="4 4" />
    </g>

    <!-- 待辦列 2（未完成） -->
    <g transform="translate(434, 244)">
      <rect x="0" y="14" width="28" height="28" rx="4" fill="#FFFFFF" stroke="#000000" stroke-width="3" />
      <rect x="44" y="12" width="64" height="32" rx="6" fill="#EEEEEE" stroke="#000000" stroke-width="1.5" />
      <text x="76" y="34" font-size="18" class="bold" fill="#000000" text-anchor="middle">國語</text>
      <text x="122" y="36" font-size="26" class="bold" fill="#000000">第三課生字</text>
      <text x="560" y="35" font-size="18" class="medium" fill="#555555" text-anchor="end">約 20 min</text>
      <line x1="0" y1="68" x2="560" y2="68" stroke="#DDDDDD" stroke-width="1.5" stroke-dasharray="4 4" />
    </g>

    <!-- 待辦列 3（逾期） -->
    <g transform="translate(434, 320)">
      <rect x="0" y="14" width="28" height="28" rx="4" fill="#FFFFFF" stroke="#000000" stroke-width="3" />
      <rect x="44" y="12" width="64" height="32" rx="6" fill="#000000" />
      <text x="76" y="34" font-size="18" class="bold" fill="#FFFFFF" text-anchor="middle">逾期</text>
      <text x="122" y="36" font-size="26" class="bold" fill="#000000">[英語] Unit 4 單字訂正</text>
      <line x1="0" y1="68" x2="560" y2="68" stroke="#DDDDDD" stroke-width="1.5" stroke-dasharray="4 4" />
    </g>

    <!-- 待辦列 4（例行項目） -->
    <g transform="translate(434, 396)">
      <rect x="0" y="14" width="28" height="28" rx="4" fill="#FFFFFF" stroke="#000000" stroke-width="3" />
      <rect x="44" y="12" width="64" height="32" rx="6" fill="#EEEEEE" stroke="#000000" stroke-width="1.5" />
      <text x="76" y="34" font-size="18" class="bold" fill="#000000" text-anchor="middle">社團</text>
      <text x="122" y="36" font-size="26" class="bold" fill="#000000">電池記得充電</text>
      <text x="560" y="35" font-size="18" class="medium" fill="#555555" text-anchor="end">每日例行</text>
      <line x1="0" y1="68" x2="560" y2="68" stroke="#DDDDDD" stroke-width="1.5" stroke-dasharray="4 4" />
    </g>

    <!-- 待辦列 5（已完成） -->
    <g transform="translate(434, 472)">
      <rect x="0" y="14" width="28" height="28" rx="4" fill="#555555" stroke="#555555" stroke-width="3" />
      <path d="M6,28 L12,34 L22,22" fill="none" stroke="#FFFFFF" stroke-width="3.5" stroke-linecap="round" stroke-linejoin="round" />
      <rect x="44" y="12" width="64" height="32" rx="6" fill="#F4F4F4" stroke="#999999" stroke-width="1.5" />
      <text x="76" y="34" font-size="18" class="medium" fill="#777777" text-anchor="middle">吉他</text>
      <text x="122" y="36" font-size="26" class="medium" fill="#777777" text-decoration="line-through">帶吉他出門</text>
      <line x1="0" y1="68" x2="560" y2="68" stroke="#DDDDDD" stroke-width="1.5" stroke-dasharray="4 4" />
    </g>
  </g>

  <!-- 6. 底部系統狀態列 (y: 712~758) -->
  <line x1="20" y1="712" x2="1024" y2="712" stroke="#333333" stroke-width="1.5" />
  <g class="font-sans">
    <text x="44" y="741" font-size="15" class="regular" fill="#666666">CWA + Open-Meteo · Google Sheets</text>
    <text x="860" y="742" font-size="18" class="medium" fill="#222222" text-anchor="end">Sync: 12/25 11:31</text>

    <!-- 電池向量圖示 -->
    <g transform="translate(888, 726)">
      <rect x="0" y="0" width="34" height="18" rx="3" fill="none" stroke="#000000" stroke-width="2" />
      <rect x="35" y="5" width="3" height="8" rx="1" fill="#000000" />
      <rect x="3" y="3" width="24" height="12" rx="1" fill="#000000" />
    </g>
    <text x="994" y="742" font-size="18" class="bold" fill="#000000" text-anchor="end">88%</text>
  </g>
</svg>
```

---

## 6. 實作驗收清單 (給 Claude Code)

- [ ] 支援同時輸出「未旋轉預覽圖（`1024x758`）」與「Kindle 實機圖（`758x1024`，`mode="L"` 8-bit 灰階 PNG）」。
- [ ] `LEFT_MARGIN`（預設 `20px`）與旋轉方向（`ROTATE_90` / `ROTATE_270`）可透過設定常數或環境變數切換。
- [ ] 完整實作天氣代碼對應的向量 SVG 圖示集（晴、多雲、陰、陣雨、雷雨），並正確依台灣時間 `16:00` 切換 `[今日]` / `[明日]` 氣象與課表。
- [ ] 測試 7 筆以上待辦事項、超長中文標題截斷、以及 7 節課表不與「必帶物品提醒」區塊重疊。