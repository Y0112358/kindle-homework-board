#!/usr/bin/env python3
"""Kindle Paperwhite 1 每日作業與課表電子紙看板產圖引擎（橫式黃金比例版面）。

設計畫布 1024x758（橫式）→ SVG（Jinja2 模板）→ resvg-py 光柵化 → Pillow 轉 8-bit 灰階
→ 旋轉 90°/270° → 758x1024 的最終 PNG（Kindle `eips -g` 原生直式影格）。

環境變數：
    TASKS_CSV_URL            Tasks 分頁的 CSV URL（必填；也接受本機檔案路徑，方便測試）
    SCHEDULE_CSV_URL         Schedule 分頁的 CSV URL（必填；也接受本機檔案路徑）
    OUTPUT_PATH              最終 Kindle PNG（758x1024 灰階）輸出路徑，預設 dist/board.png
    PREVIEW_PATH             （選配）未旋轉預覽圖（1024x758 灰階）輸出路徑
    WEATHER_JSON_PATH        （選配）weather.py 產出的天氣 JSON；缺少時顯示「尚無天氣資料」
    KINDLE_STATUS_JSON_PATH  （選配）GAS 回傳的 Kindle 狀態 JSON（電量／同步時間）
    FONT_BOLD_PATH / FONT_MEDIUM_PATH / FONT_REGULAR_PATH
                             字型路徑（Noto Sans TC 系列）
    BOARD_ROTATE             旋轉方向：270（預設，順時針 90°）或 90（逆時針 90°）
    BOARD_LEFT_MARGIN        最左側預留寬度，預設 40（Kindle 原生狀態列仍啟用時）；
                             若已停用 framework 狀態列可設 20（規格書預設）

設計原則：
    * 全程使用 Asia/Taipei 時區；21:00 切換今日／明日（氣象與每週行程同步，含週六日）。
    * 最終輸出必為 mode="L"（8-bit 灰階、無 alpha）。
    * 相同輸入（含天氣 JSON、狀態 JSON、時間）產生完全相同的像素。
"""

from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import asdict, dataclass
from datetime import date, datetime, time, timezone
from pathlib import Path
from typing import Any, Iterable, Optional, Sequence, Union
from zoneinfo import ZoneInfo

import resvg_py
from jinja2 import Environment, FileSystemLoader, select_autoescape
from PIL import Image, ImageFont

import weather as weather_mod

# ---------------------------------------------------------------------------
# 基本規格
# ---------------------------------------------------------------------------

TZ_TAIPEI = ZoneInfo("Asia/Taipei")

CANVAS_W, CANVAS_H = 1024, 758  # 橫式設計畫布
KINDLE_W, KINDLE_H = 758, 1024  # KPW1 eips -g 原生直式輸出

DEFAULT_LEFT_MARGIN = 40  # Kindle 原生狀態列仍啟用時；停用後可設 20（規格書預設）
DEFAULT_ROTATE = 270  # ROTATE_270 = 順時針 90°：設計畫布左緣 → 直式影像頂端
SPLIT_RATIO = 0.382  # 黃金比例左欄寬度
LEFT_PAD = 24
RIGHT_INNER_PAD = 30
RIGHT_RIGHT_PAD = 30
FOOTER_TOP = 712

# ---- 底部狀態列 ----
FOOTER_SOURCE_TEXT = "Open-Meteo · Google Sheets"
FOOTER_SOURCE_FONT = 15
FOOTER_SYNC_FONT = 18
FOOTER_SYNC_RIGHT_OFFSET = 134  # Sync 文字右緣 = rr - 134 (860)
FOOTER_BATTERY_OFFSET = 106  # 電池圖示左緣 = rr - 106 (888)
BATTERY_INNER_MAX_W = 28

# ---- 氣象區（2026-12-25 放大一級 +2~4px） ----
WEATHER_PLACE_FONT = 18
WEATHER_BADGE_FONT = 16
WEATHER_DESC_FONT = 24
WEATHER_TEMP_FONT = 48
WEATHER_TEMP_MIN_FONT = 30
WEATHER_FEELS_FONT = 18
WEATHER_POP_LABEL_FONT = 15
WEATHER_POP_FONT = 28
WEATHER_ADVICE_FONT = 20
WEATHER_PILL_W, WEATHER_PILL_H = 204, 40

# ---- 行程區（v2.3：左欄下方，日期移到左欄上方；無節次） ----
SCHED_TITLE_FONT = 34  # 右欄「今日行程」原 30 放大 2 級（+4px）
TASKS_TITLE_FONT = 30  # 左欄「待辦事項」維持 30
SCHED_BADGE_FONT = 18
SCHED_TITLE_Y = 380
SCHED_BADGE_TOP = 358
SCHED_BADGE_TEXT_Y = 378
LEFT_DIVIDER_Y = 344
# 右欄「今日行程」標題後方的完成度（文字＋進度條，右對齊 rr）
SCHED_PROGRESS_TEXT_FONT = 16
SCHED_PROGRESS_TEXT_Y = 50
SCHED_PROGRESS_BAR_Y = 56
SCHED_PROGRESS_BAR_W = 160
SCHED_PROGRESS_BAR_H = 10
# 右欄「今日行程」清單（y 96~578，寬 rw；無項目符號、已完成灰階、續行對齊時間後方）
RIGHT_AGENDA_TOP = 96
RIGHT_AGENDA_BOTTOM = 580
AGENDA_MAX_FONT = 36
AGENDA_MIN_FONT = 18
AGENDA_DONE_FILL = "#777777"
AGENDA_UNDONE_FILL = "#000000"
# 行程清單間距與分隔線樣式（預設 loose-dashed：放寬間距＋細虛線，CLI --agenda-style 可切換）
AGENDA_STYLES = {
    "current": {"line_h_factor": 1.16, "gap_factor": 0.22, "dashed": False},
    "loose": {"line_h_factor": 1.22, "gap_factor": 0.40, "dashed": False},
    "loose-dashed": {"line_h_factor": 1.22, "gap_factor": 0.40, "dashed": True},
}
DEFAULT_AGENDA_STYLE = "loose-dashed"
AGENDA_SEPARATOR_COLOR = "#AAAAAA"
AGENDA_SEPARATOR_WIDTH = 1.2
AGENDA_SEPARATOR_DASH = "4 4"
ITEMS_BOX_BASE_TOP, ITEMS_BOX_H = 592, 77  # 高度為原本 96 的 80%（96×0.8=76.8→77）
ITEMS_BOX_SHIFT_DOWN = 23  # 再往下移動 30% 框高（round(77×0.30)=23）
ITEMS_BOX_TOP = ITEMS_BOX_BASE_TOP + ITEMS_BOX_SHIFT_DOWN  # 615，底部 692（footer 線 712）
ITEMS_LABEL_FONT = 18
ITEMS_FONT = 26
ITEMS_FONT_TWO_LINES = 22
ITEMS_EMPTY_FONT = 24
MAX_PERIODS = 7

# ---- 底部圖例（列於 Sync 前方） ----
LEGEND_FONT = 15
LEGEND_SYMBOL_SIZE = 13
LEGEND_SYMBOL_GAP = 5
LEGEND_ITEM_GAP = 14
LEGEND_SYNC_GAP = 24
LEGEND_BASELINE = 741
LEGEND_SYMBOL_TOP = 730
HEART_PATH = (
    "M14,25 C14,25 2,17 2,9 C2,5.2 5,2.5 8.7,2.5 "
    "C11,2.5 13,3.8 14,5.6 C15,3.8 17,2.5 19.3,2.5 "
    "C23,2.5 26,5.2 26,9 C26,17 14,25 14,25 Z"
)

# ---- 待辦區（v2.4：左欄下方精簡列；右欄為「今日行程」） ----
TASKS_TOP = 394
TASKS_BOTTOM = ITEMS_BOX_TOP - 10  # 605：攜帶物品框（y615）上方保留 10px
RIGHT_TITLE_Y = 64
PROGRESS_BAR_W = 160
PROGRESS_BAR_H = 10
PROGRESS_TEXT_Y = 366
PROGRESS_BAR_Y = 372
DATE_FONT_SIZE = 44
WEEKDAY_FONT_SIZE = 30
EMPTY_TASKS_FONT_SIZE = 22

BASE_ROW_H = 48  # 精簡列基準高度（字型 22px、列首圓點 14px、膠囊 44×24）
ROW_H_LE_3 = 56  # 1–3 筆：列高 56（最多 168px）
ROW_H_4 = 52     # 4 筆：52×4=208px
ROW_H_5 = 42     # 5 筆：42×5=210px
ROW_H_6 = 35     # 6 筆：35×6=210px
ROW_H_7 = 30     # 7 筆：30×7=210px
ROW_H_8 = 26     # 8 筆：26×8=208px
ROW_H_MANY = 26  # >8 筆：列高 26，顯示 7 筆＋溢位列（8×26=208px）
VISIBLE_ROWS_MANY = 7
OVERFLOW_FONT_SIZE = 18

WEEKDAY_CHARS = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "日"}
WEEKDAY_NAMES = {1: "週一", 2: "週二", 3: "週三", 4: "週四", 5: "週五", 6: "週六", 7: "週日"}

SWITCH_HOUR = 21  # 21:00 前顯示今日行程／天氣，21:00 起切換為明日
DEFAULT_CSV_TIMEOUT = 20.0
SYNC_CLOCK_TOKEN = "DAILY"
ELLIPSIS = "…"

_HERE = Path(__file__).resolve().parent
_FONT_DIR = _HERE / "fonts"
_TEMPLATE_DIR = _HERE / "templates"
_TEMPLATE_NAME = "board.svg.j2"

_JINJA_ENV = Environment(
    loader=FileSystemLoader(str(_TEMPLATE_DIR)),
    autoescape=select_autoescape(enabled_extensions=("j2", "svg", "xml"), default=True),
    trim_blocks=True,
    lstrip_blocks=True,
)


def _round(value: float) -> int:
    """四捨五入（正數；避免 Python round() 的銀行家捨入造成版面差 1px）。"""
    return int(value + 0.5)


# ---------------------------------------------------------------------------
# 資料模型
# ---------------------------------------------------------------------------

DueValue = Union[date, str]  # datetime.date 或 "DAILY"


@dataclass(frozen=True)
class BoardTask:
    """CSV 解析後的一筆原始任務。"""

    due: DueValue
    category: str
    task: str
    note: str
    done: bool
    order: int = 0

    @property
    def is_daily(self) -> bool:
        return self.due == SYNC_CLOCK_TOKEN


@dataclass(frozen=True)
class DisplayTask:
    """經過日期過濾與排序、準備繪製的任務。"""

    category: str
    task: str
    note: str
    done: bool
    overdue: bool
    rank: int  # 0=逾期, 1=今日, 2=DAILY
    due: Optional[date] = None
    order: int = 0


@dataclass(frozen=True)
class ScheduleDay:
    weekday: int
    periods: str
    items: str


@dataclass(frozen=True)
class AgendaItem:
    """右欄行程清單的一項（DayPilot 同步時已完成項目前有「✓ 」標記）。"""

    text: str
    done: bool = False


@dataclass(frozen=True)
class Geometry:
    """依 LEFT_MARGIN 計算出的版面座標。"""

    left_margin: int
    split_x: int
    lx: int
    lr: int
    lw: int
    rx: int
    rr: int
    rw: int


@dataclass(frozen=True)
class TaskMetrics:
    """待辦列的尺寸（依列高比例縮小，供 SVG 模板與測試使用，座標相對列頂端）。"""

    row_h: int
    scale: float
    task_font: int
    note_font: int
    capsule_font: int
    checkbox_size: int
    checkbox_radius: int
    checkbox_stroke: float
    check_stroke: float
    check_path: str
    cb_top: int
    capsule_x: int
    capsule_w: int
    capsule_h: int
    capsule_radius: int
    cap_top: int
    cap_text_x: float
    cap_text_y: int
    task_x: int
    task_text_y: int
    dot_cx: float
    dot_r: int
    done_dot_r: int
    note_text_y: int
    note_gap: int
    cy: int
    sep_y: int
    routine_transform: str
    routine_scale: float
    routine_stroke_width: float


@dataclass(frozen=True)
class TaskLayout:
    task: DisplayTask
    text: str  # 實際繪製的單行任務文字（逾期含 [科目] 前綴，已截斷）
    note: str  # 實際繪製的備註（右對齊，已截斷；空字串表示無）
    category_label: str  # 科目膠囊文字
    y0: int
    y1: int  # exclusive


@dataclass(frozen=True)
class TaskPlan:
    layouts: tuple[TaskLayout, ...]
    hidden_count: int
    metrics: TaskMetrics
    overflow_y: Optional[int] = None  # 溢位列頂端 y；沒有隱藏項目時為 None
    overflow_text: str = ""


# ---------------------------------------------------------------------------
# CSV / 日期解析
# ---------------------------------------------------------------------------

_DATE_RE = re.compile(r"^(\d{4})[-/](\d{1,2})[-/](\d{1,2})$")


def parse_date_value(raw: object) -> Optional[DueValue]:
    """解析 date 欄位：YYYY-MM-DD、YYYY/MM/DD、YYYY/M/D、DAILY（不分大小寫）。

    無法解析（含不存在的日期，如 2026-02-30）回傳 None。
    """
    s = str(raw if raw is not None else "").strip()
    if not s:
        return None
    if s.upper() == SYNC_CLOCK_TOKEN:
        return SYNC_CLOCK_TOKEN
    m = _DATE_RE.match(s)
    if not m:
        return None
    try:
        return date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return None


def parse_done(raw: object) -> bool:
    """解析 done 欄位（Google Sheets CSV 匯出為 TRUE / FALSE）。"""
    return str(raw if raw is not None else "").strip().lower() in {
        "true",
        "1",
        "yes",
        "y",
        "checked",
    }


def _iter_csv_dicts(text: str) -> list[dict[str, str]]:
    """把 CSV 文字轉成以（小寫去空白）標題為 key 的 dict 清單。"""
    clean = text.lstrip("\ufeff")
    rows = list(csv.reader(io.StringIO(clean)))
    if not rows:
        return []
    header = [h.strip().lower() for h in rows[0]]
    out: list[dict[str, str]] = []
    for raw in rows[1:]:
        if not raw or not any((cell or "").strip() for cell in raw):
            continue
        row: dict[str, str] = {}
        for i, name in enumerate(header):
            if not name:
                continue
            row[name] = raw[i] if i < len(raw) else ""
        out.append(row)
    return out


def parse_tasks_csv(text: str) -> list[BoardTask]:
    """解析 Tasks CSV。task 或 date 為空的列（例如核取方塊預設的空白列）會略過。"""
    tasks: list[BoardTask] = []
    for idx, row in enumerate(_iter_csv_dicts(text)):
        task_text = (row.get("task") or "").strip()
        raw_date = (row.get("date") or "").strip()
        if not task_text or not raw_date:
            continue
        due = parse_date_value(raw_date)
        if due is None:
            print(
                f"[render_board] 略過無法解析日期的列：date={raw_date!r} task={task_text[:20]!r}",
                file=sys.stderr,
            )
            continue
        category = (row.get("category") or "").strip() or "其他"
        note = " ".join((row.get("note") or "").split())
        done = parse_done(row.get("done"))
        tasks.append(
            BoardTask(
                due=due,
                category=category,
                task=task_text,
                note=note,
                done=done,
                order=idx,
            )
        )
    return tasks


def parse_schedule_csv(text: str) -> dict[int, ScheduleDay]:
    """解析 Schedule CSV，回傳 weekday(1..5) → ScheduleDay 的對照表。"""
    days: dict[int, ScheduleDay] = {}
    for row in _iter_csv_dicts(text):
        raw_wd = (row.get("weekday") or "").strip()
        try:
            wd = int(float(raw_wd))
        except ValueError:
            continue
        if 1 <= wd <= 7:
            periods = (row.get("periods") or "").strip()
            items = " ".join((row.get("items") or "").split())
            days[wd] = ScheduleDay(weekday=wd, periods=periods, items=items)
    return days


def split_periods(raw: str, max_periods: int = MAX_PERIODS) -> list[str]:
    """（舊版相容）以半形或全形斜線切割節次，移除空白項目並限制節數。"""
    parts = [p.strip() for p in (raw or "").replace("／", "/").split("/")]
    return [p for p in parts if p][:max_periods]


def split_daily_plan(raw: str) -> list[str]:
    """把每日行程文字（每行一項）轉成項目清單；忽略空白行、壓縮行內空白。"""
    lines = []
    for line in (raw or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        text = " ".join(line.replace("\u3000", " ").split())
        if text:
            lines.append(text)
    return lines


_AGENDA_DONE_RE = re.compile(r"^(?:✓|✔|\[完成\])\s*")
_AGENDA_TIME_RE = re.compile(r"^(\d{1,2}:\d{2})[ \t]+(.+)$")


def parse_agenda_line(raw: object) -> Optional[AgendaItem]:
    """解析單行程文字：開頭的「✓ 」代表已完成並從顯示文字移除。"""
    text = " ".join(str(raw if raw is not None else "").replace("\u3000", " ").split())
    if not text:
        return None
    done = False
    m = _AGENDA_DONE_RE.match(text)
    if m:
        done = True
        text = text[m.end():].strip()
        if not text:
            return None
    return AgendaItem(text=text, done=done)


def parse_agenda_items(raw: str) -> list[AgendaItem]:
    """把每日行程文字轉成 AgendaItem 清單（保留完成狀態）。"""
    items: list[AgendaItem] = []
    for line in (raw or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        item = parse_agenda_line(line)
        if item is not None:
            items.append(item)
    return items


# ---------------------------------------------------------------------------
# 商業邏輯：任務過濾排序 & 課表切換
# ---------------------------------------------------------------------------


def select_tasks(tasks: Iterable[BoardTask], today: date) -> list[DisplayTask]:
    """依規格過濾並排序任務。

    納入：DAILY、date == today、或 date < today 且未完成（標記 overdue）。
    排除：未來日期、昨日以前已完成。
    排序：未完成優先；未完成內 逾期(舊→新) → 今日 → DAILY。
    """
    selected: list[DisplayTask] = []
    for t in tasks:
        if t.is_daily:
            selected.append(
                DisplayTask(
                    category=t.category,
                    task=t.task,
                    note=t.note,
                    done=t.done,
                    overdue=False,
                    rank=2,
                    due=None,
                    order=t.order,
                )
            )
            continue

        assert isinstance(t.due, date)
        if t.due > today:
            continue  # 未來日期不顯示
        if t.due < today:
            if t.done:
                continue  # 昨日以前已完成不顯示
            selected.append(
                DisplayTask(
                    category=t.category,
                    task=t.task,
                    note=t.note,
                    done=False,
                    overdue=True,
                    rank=0,
                    due=t.due,
                    order=t.order,
                )
            )
        else:
            selected.append(
                DisplayTask(
                    category=t.category,
                    task=t.task,
                    note=t.note,
                    done=t.done,
                    overdue=False,
                    rank=1,
                    due=t.due,
                    order=t.order,
                )
            )

    selected.sort(
        key=lambda d: (
            d.done,
            d.rank,
            d.due or date.min,
            d.order,
        )
    )
    return selected


def select_schedule(today: date, now_time: Union[time, datetime]) -> tuple[int, str]:
    """決定看板要顯示哪一天的行程與標題，回傳 (weekday 1..7, 標題字串)。

    每週行程包含週一～週日：
    * 時間 < 21:00 → 今日行程（星期標籤 = 今天）
    * 時間 >= 21:00 → 明日行程（星期標籤 = 明天；週日晚上標題為「下週一行程」、標籤 = 週一）
    """
    minutes = now_time.hour * 60 + now_time.minute
    wd = today.isoweekday()  # 1=Mon .. 7=Sun
    if minutes < SWITCH_HOUR * 60:
        return wd, "今日行程"
    if wd == 7:
        return 1, "下週一行程"
    return wd + 1, "明日行程"


# ---------------------------------------------------------------------------
# 版面座標
# ---------------------------------------------------------------------------


def normalize_agenda_style(value: object = None) -> str:
    """行程清單樣式：loose-dashed（預設：放寬＋細虛線）、loose（放寬間距）、current（舊間距）。"""
    raw = str(value if value is not None else "").strip().lower()
    if not raw:
        return DEFAULT_AGENDA_STYLE
    if raw not in AGENDA_STYLES:
        raise ValueError(f"不支援的 agenda_style：{raw!r}（可用：{'、'.join(AGENDA_STYLES)}）")
    return raw


def normalize_left_margin(value: object = None) -> int:
    """正規化 LEFT_MARGIN（預設 40，可設 0~200 的整數）。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_LEFT_MARGIN
    try:
        margin = int(value)  # type: ignore[arg-type]
    except (TypeError, ValueError) as exc:
        raise ValueError(f"LEFT_MARGIN 必須是整數（收到 {value!r}）") from exc
    if not 0 <= margin <= 200:
        raise ValueError(f"LEFT_MARGIN 必須介於 0~200（收到 {margin}）")
    return margin


def normalize_rotate(value: object = None) -> int:
    """正規化旋轉方向：只接受 90 / 270（預設 270）。"""
    if value is None or (isinstance(value, str) and not value.strip()):
        return DEFAULT_ROTATE
    s = str(value).strip().upper().replace("ROTATE_", "")
    if s in ("90", "270"):
        return int(s)
    raise ValueError(f"ROTATE 只接受 90 或 270（收到 {value!r}）")


def compute_geometry(left_margin: int) -> Geometry:
    """依黃金比例計算版面座標（left_margin=20 時與 SPEC 範本完全一致）。"""
    m = normalize_left_margin(left_margin)
    split_x = m + _round((CANVAS_W - m) * SPLIT_RATIO)
    lx = m + LEFT_PAD
    lr = split_x - LEFT_PAD
    rx = split_x + RIGHT_INNER_PAD
    rr = CANVAS_W - RIGHT_RIGHT_PAD
    return Geometry(
        left_margin=m,
        split_x=split_x,
        lx=lx,
        lr=lr,
        lw=lr - lx,
        rx=rx,
        rr=rr,
        rw=rr - rx,
    )


# ---------------------------------------------------------------------------
# 字型解析
# ---------------------------------------------------------------------------

_FONT_ENV = {
    "bold": "FONT_BOLD_PATH",
    "medium": "FONT_MEDIUM_PATH",
    "regular": "FONT_REGULAR_PATH",
}


def _normalize_weight(weight: object) -> str:
    if weight is True:
        return "bold"
    if weight is False:
        return "regular"
    w = str(weight or "regular").strip().lower()
    return w if w in _FONT_ENV else "regular"


def _font_candidates(weight: str) -> list[str]:
    weight = _normalize_weight(weight)
    title = {"bold": "Bold", "medium": "Medium", "regular": "Regular"}[weight]
    cands = [
        str(_FONT_DIR / f"NotoSansTC-{title}.ttf"),
        str(_FONT_DIR / f"NotoSansTC-{title}.otf"),
        str(_FONT_DIR / "NotoSansTC-VF.ttf"),
    ]
    if os.name == "nt":
        win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        cands.append(str(win / "NotoSansTC-VF.ttf"))
        win_fallback = {"bold": "msjhbd.ttc", "medium": "msjh.ttc", "regular": "msjh.ttc"}[weight]
        cands.append(str(win / win_fallback))
    else:
        cands.extend(
            [
                f"/usr/share/fonts/opentype/noto/NotoSansCJK-{title}.ttc",
                f"/usr/share/fonts/truetype/noto/NotoSansTC-{title}.ttf",
                f"/Library/Fonts/NotoSansTC-{title}.otf",
                "/System/Library/Fonts/PingFang.ttc",
            ]
        )
    return cands


def load_font_file(path: str, size: int, weight: object = "regular") -> ImageFont.FreeTypeFont:
    """載入字型；若是可變字型（*-VF.ttf）則切換成對應粗細實例。"""
    weight_s = _normalize_weight(weight)
    font = ImageFont.truetype(path, size)
    stem = Path(path).stem.upper()
    if "VF" in stem:
        target = {"bold": "Bold", "medium": "Medium", "regular": "Regular"}[weight_s]
        try:
            names = [n.decode() if isinstance(n, bytes) else n for n in font.get_variation_names()]
            if target not in names:
                if weight_s == "medium" and "Regular" in names:
                    target = "Regular"
                else:
                    raise OSError(f"可變字型缺少 {target} 實例")
            font.set_variation_by_name(target)
        except Exception as exc:  # pragma: no cover - 取決於系統字型
            raise OSError(f"無法設定可變字型粗細 {target}: {path}: {exc}") from exc
    return font


def resolve_font_path(weight: object = "regular", override: Optional[str] = None) -> str:
    """決定字型檔路徑：override → 環境變數 → renderer/fonts → 系統字型。

    medium 找不到時會退回 regular 並在 stderr 警告（不中斷產圖）。
    """
    weight_s = _normalize_weight(weight)
    env_name = _FONT_ENV[weight_s]
    requested = (override or os.environ.get(env_name, "")).strip()
    if requested:
        if not Path(requested).is_file():
            raise FileNotFoundError(f"{env_name} 指定的字型檔不存在：{requested}")
        load_font_file(requested, 20, weight_s)  # 驗證可載入
        return requested

    for cand in _font_candidates(weight_s):
        if not Path(cand).is_file():
            continue
        try:
            load_font_file(cand, 20, weight_s)
            return cand
        except Exception:
            continue

    if weight_s == "medium":
        print(
            "[render_board] 找不到 NotoSansTC-Medium，改用 Regular 字型代替（建議設定 FONT_MEDIUM_PATH）",
            file=sys.stderr,
        )
        reg_override = os.environ.get("FONT_REGULAR_PATH", "").strip() or None
        return resolve_font_path("regular", reg_override)

    raise FileNotFoundError(
        f"找不到中文字型（{weight_s}）。請設定 {env_name}，"
        f"或將 NotoSansTC-Bold / NotoSansTC-Medium / NotoSansTC-Regular（.ttf 或 .otf）放入 {_FONT_DIR}"
    )


# ---------------------------------------------------------------------------
# 文字斷行與量測
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[._\-/:][A-Za-z0-9]+)*|.", re.S)


def _wrap_all_lines(text: str, font: ImageFont.FreeTypeFont, max_width: float, initial_prefix: str = "") -> list[str]:
    """把文字依寬度斷行（CJK 可逐字斷、英數詞彙盡量不拆），回傳完整行列表。"""
    lines: list[str] = []
    paragraphs = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    for p_idx, para in enumerate(paragraphs):
        cur = initial_prefix if p_idx == 0 else ""
        for tok in _TOKEN_RE.findall(para):
            if not cur and tok.isspace():
                continue
            candidate = cur + tok
            if font.getlength(candidate) <= max_width:
                cur = candidate
                continue
            if cur.strip():
                lines.append(cur.rstrip())
                cur = ""
                if tok.isspace():
                    continue
            piece = tok.lstrip()
            # 單一 token 比整行寬：逐字切出可放入的最大前綴
            while piece:
                if font.getlength(piece) <= max_width:
                    cur = piece
                    break
                lo, hi = 1, len(piece)
                while lo < hi:
                    mid = (lo + hi + 1) // 2
                    if font.getlength(piece[:mid]) <= max_width:
                        lo = mid
                    else:
                        hi = mid - 1
                lines.append(piece[:lo])
                piece = piece[lo:]
        lines.append(cur.rstrip())
    return lines if lines else [""]


def _fit_with_ellipsis(line: str, font: ImageFont.FreeTypeFont, max_width: float, ellipsis: str = ELLIPSIS) -> str:
    """在行尾加上省略號，必要時裁掉部分字元使整行不超過 max_width。

    注意：一律量測「實際要畫出的完整字串」（prefix + 省略號），不可用
    getlength(prefix) + getlength(省略號) 相加——不同平台的 FreeType / 字型
    shaping 可能讓組合後的寬度與分別量測的總和略有差異。
    """
    line = line.rstrip()
    if font.getlength(ellipsis) > max_width:
        return ""
    if font.getlength(line + ellipsis) <= max_width:
        return line + ellipsis
    lo, hi, best = 0, len(line), 0
    while lo <= hi:
        mid = (lo + hi) // 2
        if font.getlength(line[:mid].rstrip() + ellipsis) <= max_width:
            best = mid
            lo = mid + 1
        else:
            hi = mid - 1
    return line[:best].rstrip() + ellipsis


def wrap_text(
    text: str,
    font: ImageFont.FreeTypeFont,
    max_width: float,
    max_lines: int,
    initial_prefix: str = "",
) -> list[str]:
    """斷行並限制行數；超出時在最後一行加上「…」。"""
    if max_lines <= 0:
        return []
    all_lines = _wrap_all_lines(text, font, max_width, initial_prefix=initial_prefix)
    if len(all_lines) <= max_lines:
        return all_lines
    kept = all_lines[:max_lines]
    kept[-1] = _fit_with_ellipsis(kept[-1], font, max_width)
    return kept


def truncate_to_width(text: str, font: ImageFont.FreeTypeFont, max_width: float, ellipsis: str = ELLIPSIS) -> str:
    """單行截斷；超過寬度時截斷並加上「…」。"""
    if font.getlength(text) <= max_width:
        return text
    return _fit_with_ellipsis(text, font, max_width, ellipsis=ellipsis)


def _agenda_marker_metrics(font_size: int) -> dict:
    """行程項目前方的小方框（未完成空心、已完成帶勾）尺寸（依字級縮放）。"""
    size = max(12, _round(font_size * 0.64))
    gap = max(6, _round(font_size * 0.30))
    radius = max(2, _round(size * 0.16))
    stroke = max(2.0, round(font_size * 0.065, 1))
    check_stroke = max(2.2, round(font_size * 0.08, 1))
    check_path = (
        f"M{round(size * 0.24, 1)},{round(size * 0.52, 1)} "
        f"L{round(size * 0.43, 1)},{round(size * 0.71, 1)} "
        f"L{round(size * 0.77, 1)},{round(size * 0.30, 1)}"
    )
    return {
        "size": size,
        "gap": gap,
        "radius": radius,
        "stroke": stroke,
        "check_stroke": check_stroke,
        "check_path": check_path,
    }


def _wrap_agenda_item(
    text: str, font: ImageFont.FreeTypeFont, max_width: float, max_lines: int
) -> list[tuple[str, float]]:
    """行程項目斷行，回傳 [(行文字, x 位移)]。

    以「HH:mm 」開頭的項目，續行位移到時間（含空白）之後，讓第二行與第一行的
    任務文字起點對齊；沒有時間前綴的項目續行不縮排。
    """
    if max_lines <= 0:
        return []
    m = _AGENDA_TIME_RE.match(text)
    if not m:
        return [(line, 0.0) for line in wrap_text(text, font, max_width, max_lines)]
    prefix = m.group(1) + " "
    body = m.group(2).strip()
    indent = font.getlength(prefix)
    body_w = max_width - indent
    if body_w < 24:
        return [(line, 0.0) for line in wrap_text(text, font, max_width, max_lines)]
    body_lines = _wrap_all_lines(body, font, body_w)
    if len(body_lines) > max_lines:
        body_lines = body_lines[:max_lines]
        body_lines[-1] = _fit_with_ellipsis(body_lines[-1], font, body_w)
    if not body_lines:
        body_lines = [""]
    lines: list[tuple[str, float]] = []
    for idx, line in enumerate(body_lines):
        if idx == 0:
            lines.append((prefix + line, 0.0))
        else:
            lines.append((line, indent))
    return lines


# ---------------------------------------------------------------------------
# Kindle 狀態（電量／同步時間）
# ---------------------------------------------------------------------------


def load_status_file(path: Optional[str]) -> Optional[dict]:
    """讀取 GAS 回傳的 Kindle 狀態 JSON；不存在或解析失敗回 None。"""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[render_board] 無法讀取狀態檔 {path}：{exc}", file=sys.stderr)
        return None
    return data if isinstance(data, dict) else None


def _parse_timestamp_value(raw: object) -> Optional[float]:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        value = float(raw)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    if value <= 0:
        return None
    # GAS Date.now() 是毫秒（約 1.7e12）；也容許秒為單位的數值
    return value / 1000.0 if value > 1e11 else value


def parse_kindle_status(status: Optional[dict]) -> dict:
    """把狀態 JSON 轉成 footer 需要的欄位；缺失時顯示 --% 與 --/-- --:--。"""
    battery: Optional[int] = None
    sync_text = "Sync: --/-- --:--"
    if isinstance(status, dict):
        raw_bat = status.get("battery", status.get("bat"))
        if raw_bat is not None and not isinstance(raw_bat, bool):
            try:
                bat = int(round(float(raw_bat)))
                if 0 <= bat <= 100:
                    battery = bat
            except (TypeError, ValueError):
                battery = None

        seconds = _parse_timestamp_value(status.get("syncedAtMs", status.get("synced_at_ms")))
        if seconds is not None:
            try:
                dt = datetime.fromtimestamp(seconds, tz=timezone.utc).astimezone(TZ_TAIPEI)
                sync_text = f"Sync: {dt.strftime('%m/%d %H:%M')}"
            except (OverflowError, OSError, ValueError):
                sync_text = "Sync: --/-- --:--"

    fill_w = _round(BATTERY_INNER_MAX_W * battery / 100.0) if battery is not None else 0
    return {
        "battery": battery,
        "battery_known": battery is not None,
        "battery_text": f"{battery}%" if battery is not None else "--%",
        "battery_fill_w": max(0, min(BATTERY_INNER_MAX_W, fill_w)),
        "sync_text": sync_text,
    }


# ---------------------------------------------------------------------------
# 渲染器
# ---------------------------------------------------------------------------


class BoardRenderer:
    """負責版面計算與 SVG 產生；建構時解析字型與幾何。"""

    def __init__(
        self,
        bold_font_path: Optional[str] = None,
        medium_font_path: Optional[str] = None,
        regular_font_path: Optional[str] = None,
        left_margin: Optional[int] = None,
        agenda_style: Optional[str] = None,
    ) -> None:
        self.bold_path = resolve_font_path("bold", bold_font_path)
        self.regular_path = resolve_font_path("regular", regular_font_path)
        self.medium_path = resolve_font_path("medium", medium_font_path)
        self.font_files = list(dict.fromkeys([self.bold_path, self.medium_path, self.regular_path]))

        self.agenda_style = normalize_agenda_style(
            agenda_style if agenda_style is not None else os.environ.get("BOARD_AGENDA_STYLE")
        )
        self.left_margin = normalize_left_margin(
            left_margin if left_margin is not None else os.environ.get("BOARD_LEFT_MARGIN")
        )
        g = compute_geometry(self.left_margin)
        self.geometry = g
        self.split_x = g.split_x
        self.lx = g.lx
        self.lr = g.lr
        self.lw = g.lw
        self.rx = g.rx
        self.rr = g.rr
        self.rw = g.rw

        self._font_cache: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}

    # ---- 字型快取 ---------------------------------------------------------

    def _font(self, weight: str, size: int) -> ImageFont.FreeTypeFont:
        weight_s = _normalize_weight(weight)
        key = (weight_s, int(size))
        if key not in self._font_cache:
            path = {
                "bold": self.bold_path,
                "medium": self.medium_path,
                "regular": self.regular_path,
            }[weight_s]
            self._font_cache[key] = load_font_file(path, int(size), weight_s)
        return self._font_cache[key]

    def _fit_font(
        self, weight: str, text: str, max_width: float, start: int, minimum: int, step: int = 2
    ) -> tuple[ImageFont.FreeTypeFont, int]:
        size = start
        font = self._font(weight, size)
        while size > minimum and font.getlength(text) > max_width:
            size -= step
            font = self._font(weight, size)
        return font, size

    # ---- 待辦列尺寸（公開給測試檢查） ------------------------------------

    @staticmethod
    def build_metrics(row_h: int) -> TaskMetrics:
        """左欄精簡待辦列尺寸：以列高 48 為基準（字型 22、核取方塊 22、膠囊 44×24），
        列高更小時等比例縮小；列高 >=48 時維持基準尺寸不放大。"""
        scale = min(1.0, row_h / float(BASE_ROW_H))
        cy = row_h // 2
        cb_size = max(16, _round(22 * scale))
        cb_stroke = max(2.2, round(2.8 * scale, 1))
        check_stroke = max(2.2, round(3.0 * scale, 1))
        cb_top = cy - cb_size // 2

        def p(v: float) -> int:  # 打勾路徑（以 22px 方框為基準縮放）
            return _round(v * cb_size / 22.0)

        check_path = f"M{p(5)},{cb_top + p(11)} L{p(10)},{cb_top + p(16)} L{p(17)},{cb_top + p(7)}"

        task_font = max(18, _round(22 * scale))
        note_font = max(12, _round(13 * scale))
        cap_font = max(11, _round(13 * scale))
        cap_w = max(34, _round(44 * scale))
        cap_h = max(18, _round(24 * scale))
        cap_x = _round(28 * scale)
        cap_r = max(2, _round(4 * scale))
        task_x = max(_round(80 * scale), cap_x + cap_w + 4)
        routine_scale = cb_size / 28.0
        routine_transform = f"translate(0, {cb_top}) scale({routine_scale:.4f})"
        routine_stroke_width = round(2.8 / routine_scale, 2)
        if row_h >= 48:
            sep_inset = 8
        elif row_h >= 32:
            sep_inset = 6
        elif row_h >= 28:
            sep_inset = 4
        else:
            sep_inset = 2
        sep_y = row_h - sep_inset
        dot_cx = cb_size / 2.0
        dot_r = max(4, _round(cb_size * 0.30))
        done_dot_r = max(5, _round(cb_size * 0.36))

        return TaskMetrics(
            row_h=row_h,
            scale=scale,
            task_font=task_font,
            note_font=note_font,
            capsule_font=cap_font,
            checkbox_size=cb_size,
            checkbox_radius=max(2, _round(3.5 * scale)),
            checkbox_stroke=cb_stroke,
            check_stroke=check_stroke,
            check_path=check_path,
            cb_top=cb_top,
            capsule_x=cap_x,
            capsule_w=cap_w,
            capsule_h=cap_h,
            capsule_radius=cap_r,
            cap_top=cy - cap_h // 2,
            cap_text_x=cap_x + cap_w / 2.0,
            cap_text_y=cy + _round(0.32 * cap_font),
            task_x=task_x,
            task_text_y=cy + _round(0.30 * task_font),
            dot_cx=dot_cx,
            dot_r=dot_r,
            done_dot_r=done_dot_r,
            note_text_y=cy + _round(0.38 * note_font),
            note_gap=max(6, _round(8 * scale)),
            cy=cy,
            sep_y=sep_y,
            routine_transform=routine_transform,
            routine_scale=routine_scale,
            routine_stroke_width=routine_stroke_width,
        )

    def _format_task_texts(self, t: DisplayTask, metrics: TaskMetrics) -> tuple[str, str, str]:
        """回傳 (任務文字, 備註, 膠囊文字)，均已依欄寬截斷。"""
        category = " ".join((t.category or "").split()) or "其他"
        task_weight = "medium" if t.done else "bold"

        # 逾期以列首實心方框表示（不再使用「逾期」膠囊），所有列都顯示科目膠囊
        cap_weight = "medium" if t.done else "bold"
        cap_measure_font = self._font(cap_weight, metrics.capsule_font)
        cap_label = truncate_to_width(category, cap_measure_font, max(8, metrics.capsule_w - 8))

        raw_task = " ".join((t.task or "").split())

        note_font = self._font("medium", metrics.note_font)
        raw_note = " ".join((t.note or "").split())
        note = ""
        note_w = 0.0
        if raw_note:
            max_note_w = max(30, _round(self.lw * 0.30))
            note = truncate_to_width(raw_note, note_font, max_note_w)
            note_w = note_font.getlength(note) if note else 0.0

        reserved = (note_w + metrics.note_gap) if note else 0.0
        task_max_w = max(50.0, self.lw - metrics.task_x - reserved - 4)
        text = truncate_to_width(raw_task, self._font(task_weight, metrics.task_font), task_max_w)
        return text, note, cap_label

    def plan_tasks(self, tasks: Sequence[DisplayTask]) -> TaskPlan:
        """計算要顯示的任務、列高與每列文字（配合左欄底部攜帶物品框，總高上限 211px）。

        * 1–3 筆：列高 56，全部顯示
        * 4 筆：列高 52；5 筆：42；6 筆：35；7 筆：30；8 筆：26，全部顯示
        * >8 筆：列高 26，顯示前 7 筆＋溢位列「...尚有 N 項未顯示」
        """
        n = len(tasks)
        if n == 0:
            return TaskPlan(layouts=(), hidden_count=0, metrics=self.build_metrics(ROW_H_LE_3))

        if n <= 3:
            row_h, visible = ROW_H_LE_3, n
        elif n == 4:
            row_h, visible = ROW_H_4, 4
        elif n == 5:
            row_h, visible = ROW_H_5, 5
        elif n == 6:
            row_h, visible = ROW_H_6, 6
        elif n == 7:
            row_h, visible = ROW_H_7, 7
        elif n == 8:
            row_h, visible = ROW_H_8, 8
        else:
            row_h, visible = ROW_H_MANY, VISIBLE_ROWS_MANY

        metrics = self.build_metrics(row_h)
        layouts: list[TaskLayout] = []
        for i, t in enumerate(tasks[:visible]):
            y0 = TASKS_TOP + i * row_h
            text, note, cap_label = self._format_task_texts(t, metrics)
            layouts.append(
                TaskLayout(
                    task=t,
                    text=text,
                    note=note,
                    category_label=cap_label,
                    y0=y0,
                    y1=y0 + row_h,
                )
            )

        hidden = n - visible
        overflow_y = (TASKS_TOP + visible * row_h) if hidden > 0 else None
        overflow_text = f"...尚有 {hidden} 項未顯示" if hidden > 0 else ""
        return TaskPlan(
            layouts=tuple(layouts),
            hidden_count=hidden,
            metrics=metrics,
            overflow_y=overflow_y,
            overflow_text=overflow_text,
        )

    # ---- 各區塊 context ---------------------------------------------------

    def _build_weather_context(self, weather: Optional[dict], now: datetime) -> dict:
        panel = weather_mod.select_weather_panel(weather, now)
        day = panel.get("day") if isinstance(panel.get("day"), dict) else {}
        has = bool(panel.get("has_data"))
        category = panel.get("category") if has else "overcast"
        if category not in ("clear", "partly", "overcast", "rain", "thunder"):
            category = "overcast"

        if has:
            desc = str(day.get("description") or weather_mod.classify_wmo(day.get("code"))[1])
            tmin, tmax = day.get("tmin"), day.get("tmax")
            if isinstance(tmin, (int, float)) and isinstance(tmax, (int, float)):
                temp_text = f"{int(tmin)}°–{int(tmax)}°C"
            else:
                temp_text = "--°C"
            fmin, fmax = day.get("feels_min"), day.get("feels_max")
            if isinstance(fmin, (int, float)) and isinstance(fmax, (int, float)):
                feels_text = f"體感 {int(fmin)}°–{int(fmax)}°C"
            else:
                feels_text = ""
            pop = day.get("pop")
            pop_text = f"{int(pop)}%" if isinstance(pop, (int, float)) and not isinstance(pop, bool) else "--%"
            advice = weather_mod.weather_advice(day)
        else:
            desc = "尚無天氣資料"
            temp_text = "--°C"
            feels_text = ""
            pop_text = "--%"
            advice = {"text": "", "emphasis": False}

        desc_font = self._font("bold", WEATHER_DESC_FONT)
        desc_max_w = max(40, self.lw - 106 - 4)
        desc = truncate_to_width(desc, desc_font, desc_max_w)

        temp_font_obj, temp_font = self._fit_font(
            "bold", temp_text, max(60, self.lw - 104 - 4), WEATHER_TEMP_FONT, WEATHER_TEMP_MIN_FONT
        )
        if feels_text:
            feels_font = self._font("medium", WEATHER_FEELS_FONT)
            feels_text = truncate_to_width(feels_text, feels_font, desc_max_w)

        pill_x = self.lr - WEATHER_PILL_W
        pop_font = self._font("bold", WEATHER_POP_FONT)
        pop_max_w = max(30, pill_x - (self.lx + 26) - 4)
        pop_text = truncate_to_width(pop_text, pop_font, pop_max_w)

        advice_text = str(advice.get("text") or "")
        return {
            "place": panel.get("place") or weather_mod.DEFAULT_PLACE,
            "place_font": WEATHER_PLACE_FONT,
            "badge_font": WEATHER_BADGE_FONT,
            "desc_font": WEATHER_DESC_FONT,
            "feels_font": WEATHER_FEELS_FONT,
            "pop_label_font": WEATHER_POP_LABEL_FONT,
            "pop_font": WEATHER_POP_FONT,
            "advice_font": WEATHER_ADVICE_FONT,
            "label": panel.get("label") or "今日",
            "night": bool(panel.get("label_night")),
            "has_data": has,
            "icon": category,
            "icon_color": "#000000" if has else "#BBBBBB",
            "desc": desc,
            "temp_text": temp_text,
            "temp_font": temp_font,
            "feels_text": feels_text,
            "pop_text": pop_text,
            "advice_text": advice_text,
            "advice_emphasis": bool(advice.get("emphasis")),
            "show_advice": bool(has and advice_text),
            "place_y": 122,
            "badge_x": self.lr - 64,
            "badge_y": 104,
            "badge_w": 64,
            "badge_h": 24,
            "badge_text_x": self.lr - 32,
            "badge_text_y": 121,
            "icon_x": self.lx,
            "icon_y": 140,
            "desc_x": self.lx + 106,
            "desc_y": 162,
            "temp_x": self.lx + 104,
            "temp_y": 218,
            "feels_x": self.lx + 106,
            "feels_y": 246,
            "rain_x": self.lx,
            "rain_y": 278,
            "pop_label_y": 12,
            "pop_value_y": 38,
            "pill_x": pill_x,
            "pill_y": 278,
            "pill_w": WEATHER_PILL_W,
            "pill_h": WEATHER_PILL_H,
        }

    def _plan_agenda(self, items: Sequence[Union[AgendaItem, str]]) -> dict:
        """右欄「今日行程」清單：在 y 96~578、寬 rw 的空間中自動選最大字級、
        長行可折 2 行（續行對齊時間後方）；超過 7 項顯示前 6 項＋「...尚有 N 項」。
        無項目符號；已完成（AgendaItem.done）以灰階顯示，未完成全黑。"""
        text_x = self.rx
        normalized: list[AgendaItem] = []
        for it in items:
            if isinstance(it, AgendaItem):
                normalized.append(it)
            else:
                parsed = parse_agenda_line(it)
                if parsed is not None:
                    normalized.append(parsed)
        items = normalized
        style = AGENDA_STYLES[self.agenda_style]
        line_factor = style["line_h_factor"]
        gap_factor = style["gap_factor"]
        dashed = bool(style["dashed"])
        base = {
            "has_items": bool(items),
            "text_x": text_x,
            "marker_x": self.rx,
            "marker_size": 0,
            "marker_gap": 0,
            "marker_radius": 0,
            "marker_stroke": 0,
            "marker_check_stroke": 0,
            "marker_check_path": "",
            "dashed": dashed,
            "separator_color": AGENDA_SEPARATOR_COLOR,
            "separator_width": AGENDA_SEPARATOR_WIDTH,
            "separator_dash": AGENDA_SEPARATOR_DASH,
            "done_fill": AGENDA_DONE_FILL,
            "undone_fill": AGENDA_UNDONE_FILL,
            "empty_text": "無行程安排",
            "empty_font": 26,
            "empty_baseline": RIGHT_AGENDA_TOP + 44,
            "rows": [],
            "font": 26,
        }
        if not items:
            return base

        n = len(items)
        visible = n if n <= 7 else 6
        hidden = 0 if n <= 7 else n - 6
        show = list(items[:visible])
        height = RIGHT_AGENDA_BOTTOM - RIGHT_AGENDA_TOP

        def plan_font(font_size: int):
            font = self._font("medium", font_size)
            line_h = max(18, _round(font_size * line_factor))
            gap = max(4, _round(font_size * gap_factor))
            marker = _agenda_marker_metrics(font_size)
            tx = self.rx + marker["size"] + marker["gap"]
            max_w = max(60, self.rw - marker["size"] - marker["gap"] - 4)
            row_lines = [_wrap_agenda_item(it.text, font, max_w, 2) for it in show]
            if hidden:
                row_lines.append([(f"...尚有 {hidden} 項", 0.0)])
            total = sum(len(lines) for lines in row_lines) * line_h + gap * (len(row_lines) - 1)
            return font_size, line_h, gap, marker, tx, max_w, row_lines, total

        chosen = None
        for font_size in range(AGENDA_MAX_FONT, AGENDA_MIN_FONT - 1, -1):
            cand = plan_font(font_size)
            if cand[7] <= height:
                chosen = cand
                break
        if chosen is None:
            chosen = plan_font(AGENDA_MIN_FONT)

        font_size, line_h, gap, marker, text_x, max_w, row_lines, _ = chosen
        rows = []
        y = RIGHT_AGENDA_TOP
        baseline_offset = _round(line_h * 0.78)
        for idx, lines in enumerate(row_lines):
            is_overflow = hidden > 0 and idx == len(row_lines) - 1
            done = False if is_overflow else show[idx].done
            fill = "#555555" if is_overflow else (AGENDA_DONE_FILL if done else AGENDA_UNDONE_FILL)
            marker_color = "#777777" if done else "#000000"
            marker_y = 0 if is_overflow else y + max(0, _round((line_h - marker["size"]) / 2.0))
            row_end_y = y + len(lines) * line_h
            separator_y = None
            if dashed and idx < len(row_lines) - 1:
                separator_y = row_end_y + _round(gap / 2.0)
            rows.append(
                {
                    "overflow": is_overflow,
                    "done": done,
                    "fill": fill,
                    "marker_y": marker_y,
                    "marker_color": marker_color,
                    "separator_y": separator_y,
                    "lines": [
                        {
                            "text": line_text,
                            "x": text_x + x_offset,
                            "baseline": y + baseline_offset + j * line_h,
                        }
                        for j, (line_text, x_offset) in enumerate(lines)
                    ],
                }
            )
            y = row_end_y + gap

        base.update({
            "font": font_size,
            "text_x": text_x,
            "marker_size": marker["size"],
            "marker_gap": marker["gap"],
            "marker_radius": marker["radius"],
            "marker_stroke": marker["stroke"],
            "marker_check_stroke": marker["check_stroke"],
            "marker_check_path": marker["check_path"],
            "rows": rows,
        })
        return base

    def _build_schedule_context(
        self,
        day: Optional[ScheduleDay],
        title: str,
        weekday: Optional[int],
    ) -> dict:
        title = (title or "今日行程").strip()
        agenda_items = parse_agenda_items(day.periods if day else "")
        agenda = self._plan_agenda(agenda_items)
        progress_total = len(agenda_items)
        progress_done = sum(1 for item in agenda_items if item.done)
        progress_fill_w = (
            _round(SCHED_PROGRESS_BAR_W * progress_done / progress_total) if progress_total else 0
        )
        progress_fill_rx = min(5.0, progress_fill_w / 2.0) if progress_fill_w > 0 else 0

        target_weekday: Optional[int] = None
        if weekday in WEEKDAY_NAMES:
            target_weekday = int(weekday)  # type: ignore[arg-type]
        elif day is not None and day.weekday in WEEKDAY_NAMES:
            target_weekday = day.weekday
        badge_text = WEEKDAY_NAMES.get(target_weekday, "") if target_weekday else ""

        title_font = self._font("bold", SCHED_TITLE_FONT)
        right_badge_x = self.rx + _round(title_font.getlength(title)) + 12
        right_badge_x = min(right_badge_x, self.rr - 56)

        items_text = " ".join(day.items.split()) if day else ""
        has_items = bool(items_text)
        lines: list[str] = []
        content_font = ITEMS_FONT
        label_y = ITEMS_BOX_TOP + 21
        line_ys: list[int] = []
        if has_items:
            items_max_w = max(40, self.lw - 38)
            lines = wrap_text(items_text, self._font("bold", ITEMS_FONT), items_max_w, 2)
            if len(lines) <= 1:
                line_ys = [ITEMS_BOX_TOP + 50][: len(lines)]
            else:
                # 盒高降為 80% 後兩行用較小字級與較緊行距，避免文字碰到框底
                content_font = ITEMS_FONT_TWO_LINES
                lines = wrap_text(items_text, self._font("bold", content_font), items_max_w, 2)
                label_y = ITEMS_BOX_TOP + 20
                line_ys = [ITEMS_BOX_TOP + 47, ITEMS_BOX_TOP + 69][: len(lines)]

        return {
            "title": title,                 # 今日行程／明日行程／下週一行程（顯示在右欄標題）
            "left_title": "待辦事項",       # 左欄下方標題（依使用者指定與附圖對調）
            "title_font": SCHED_TITLE_FONT,
            "left_title_font": TASKS_TITLE_FONT,
            "badge_font": SCHED_BADGE_FONT,
            "title_x": self.lx,
            "title_y": SCHED_TITLE_Y,
            "badge_text": badge_text,
            "right_badge_x": right_badge_x,
            "right_badge_y": 42,
            "right_badge_text_x": right_badge_x + 28,
            "right_badge_text_y": 62,
            "progress_text_font": SCHED_PROGRESS_TEXT_FONT,
            "progress_text_y": SCHED_PROGRESS_TEXT_Y,
            "progress_bar_y": SCHED_PROGRESS_BAR_Y,
            "progress_bar_w": SCHED_PROGRESS_BAR_W,
            "progress_bar_h": SCHED_PROGRESS_BAR_H,
            "progress_done": progress_done,
            "progress_total": progress_total,
            "progress_fill_w": progress_fill_w,
            "progress_fill_rx": progress_fill_rx,
            "agenda": agenda,
            "items_box": {
                "has_items": has_items,
                "label_font": ITEMS_LABEL_FONT,
                "content_font": content_font,
                "empty_font": ITEMS_EMPTY_FONT,
                "lines": lines,
                "line_ys": line_ys,
                "label_y": label_y,
                "empty_y": ITEMS_BOX_TOP + _round(ITEMS_BOX_H / 2.0) + 7,
                "box_x": self.lx,
                "box_y": ITEMS_BOX_TOP,
                "box_w": self.lw,
                "box_h": ITEMS_BOX_H,
            },
        }

    def _build_tasks_context(self, tasks: Sequence[DisplayTask]) -> dict:
        total = len(tasks)
        done = sum(1 for t in tasks if t.done)
        undone = total - done
        plan = self.plan_tasks(tasks)
        m = plan.metrics
        progress_fill_w = _round(PROGRESS_BAR_W * done / total) if total else 0
        progress_fill_rx = min(5.0, progress_fill_w / 2.0) if progress_fill_w > 0 else 0

        rows = []
        for layout in plan.layouts:
            t = layout.task
            if t.done:
                symbol = "done"
            elif t.overdue:
                symbol = "overdue"
            elif t.rank == 2:
                symbol = "routine"
            else:
                symbol = "todo"
            rows.append(
                {
                    "y0": layout.y0,
                    "text": layout.text,
                    "note": layout.note,
                    "done": t.done,
                    "overdue": t.overdue,
                    "symbol": symbol,
                    "category_label": layout.category_label,
                }
            )
        overflow = {
            "show": plan.hidden_count > 0,
            "y0": plan.overflow_y or 0,
            "text": plan.overflow_text,
            "text_y": m.cy + _round(0.38 * OVERFLOW_FONT_SIZE),
            "sep_y": m.sep_y,
        }
        return {
            "total": total,
            "done": done,
            "undone": undone,
            "progress_fill_w": progress_fill_w,
            "progress_fill_rx": progress_fill_rx,
            "has_tasks": total > 0,
            "rows": rows,
            "overflow": overflow,
            "plan": plan,
        }

    def _build_footer_context(self, status: Optional[dict]) -> dict:
        info = parse_kindle_status(status)
        sync_font = self._font("medium", FOOTER_SYNC_FONT)
        sync_right = self.rr - FOOTER_SYNC_RIGHT_OFFSET
        sync_start = sync_right - sync_font.getlength(info["sync_text"])

        legend_font = self._font("medium", LEGEND_FONT)
        spec = [("todo", "待辦"), ("done", "完成")]
        widths = [
            LEGEND_SYMBOL_SIZE + LEGEND_SYMBOL_GAP + legend_font.getlength(label)
            for _, label in spec
        ]
        total_w = sum(widths) + LEGEND_ITEM_GAP * (len(spec) - 1)
        legend_right = sync_start - LEGEND_SYNC_GAP
        x = legend_right - total_w
        items = []
        for (kind, label), width in zip(spec, widths):
            items.append(
                {
                    "kind": kind,
                    "label": label,
                    "symbol_x": round(x, 1),
                    "text_x": round(x + LEGEND_SYMBOL_SIZE + LEGEND_SYMBOL_GAP, 1),
                }
            )
            x += width + LEGEND_ITEM_GAP

        legend = {
            "show": True,
            "entries": items,
            "text_y": LEGEND_BASELINE,
            "symbol_y": LEGEND_SYMBOL_TOP,
            "symbol_size": LEGEND_SYMBOL_SIZE,
            "font_size": LEGEND_FONT,
            "todo_r": round(LEGEND_SYMBOL_SIZE * 0.34, 1),
            "done_r": round(LEGEND_SYMBOL_SIZE * 0.42, 1),
            "right": round(legend_right, 1),
            "left": round(legend_right - total_w, 1),
            "sync_start": round(sync_start, 1),
        }
        return {"source": FOOTER_SOURCE_TEXT, **info, "legend": legend}

    # ---- SVG / 影像 -------------------------------------------------------

    def build_svg(
        self,
        tasks: Sequence[DisplayTask],
        schedule_day: Optional[ScheduleDay],
        schedule_title: str,
        now: datetime,
        weather: Optional[dict] = None,
        status: Optional[dict] = None,
        schedule_weekday: Optional[int] = None,
    ) -> str:
        """產生完整 1024x758 SVG 字串（供 resvg 光柵化與測試檢查）。"""
        now = normalize_now(now)
        date_text = f"{now.year}/{now.month:02d}/{now.day:02d}"
        weekday_char = WEEKDAY_CHARS[now.isoweekday()]
        date_font = self._font("bold", DATE_FONT_SIZE)
        weekday_x = self.lx + _round(date_font.getlength(date_text)) + 16

        tasks_ctx = self._build_tasks_context(tasks)
        metrics = tasks_ctx["plan"].metrics
        ctx = {
            "W": CANVAS_W,
            "H": CANVAS_H,
            "M": self.left_margin,
            "split_x": self.split_x,
            "lx": self.lx,
            "lr": self.lr,
            "lw": self.lw,
            "rx": self.rx,
            "rr": self.rr,
            "rw": self.rw,
            "date_text": date_text,
            "weekday_char": weekday_char,
            "weekday_x": weekday_x,
            "progress_text_y": PROGRESS_TEXT_Y,
            "progress_bar_y": PROGRESS_BAR_Y,
            "right_title_y": RIGHT_TITLE_Y,
            "w": self._build_weather_context(weather, now),
            "s": self._build_schedule_context(schedule_day, schedule_title, schedule_weekday),
            "t": {k: v for k, v in tasks_ctx.items() if k != "plan"},
            "m": asdict(metrics),
            "f": self._build_footer_context(status),
        }
        return _JINJA_ENV.get_template(_TEMPLATE_NAME).render(**ctx)

    def rasterize(self, svg: str) -> Image.Image:
        """把 SVG 光柵化為 1024x758 的 8-bit 灰階影像（橫式預覽用）。"""
        return rasterize_svg(svg, self.font_files)

    def render(
        self,
        tasks: Sequence[DisplayTask],
        schedule_day: Optional[ScheduleDay],
        schedule_title: str,
        now: datetime,
        weather: Optional[dict] = None,
        status: Optional[dict] = None,
        schedule_weekday: Optional[int] = None,
    ) -> Image.Image:
        """回傳 1024x758 橫式、mode == 'L' 的看板影像（尚未旋轉）。"""
        svg = self.build_svg(
            tasks,
            schedule_day,
            schedule_title,
            now,
            weather=weather,
            status=status,
            schedule_weekday=schedule_weekday,
        )
        return self.rasterize(svg)


def rasterize_svg(svg: str, font_files: Sequence[str], background: str = "#ffffff") -> Image.Image:
    """以 resvg-py 載入指定字型檔光柵化 SVG，回傳 8-bit 灰階的 1024x758 影像。"""
    files = list(dict.fromkeys(str(f) for f in font_files))
    png_bytes = resvg_py.svg_to_bytes(
        svg_string=svg,
        font_files=files,
        skip_system_fonts=True,
        background=background,
    )
    with Image.open(io.BytesIO(png_bytes)) as raw:
        img = raw.convert("L")
    if img.size != (CANVAS_W, CANVAS_H):
        raise RuntimeError(f"resvg 輸出尺寸異常：{img.size}，預期 {(CANVAS_W, CANVAS_H)}")
    return img


def rotate_for_kindle(img: Image.Image, rotate: int = DEFAULT_ROTATE) -> Image.Image:
    """把 1024x758 橫式影像旋轉為 758x1024 直式灰階影像。

    rotate=270（預設）代表順時針轉 90°：設計畫布左緣（LEFT_MARGIN）→ 直式影像頂端，
    對應 Kindle 原生狀態列所在的位置。rotate=90 則是逆時針轉 90°。
    """
    r = normalize_rotate(rotate)
    if img.mode != "L":
        img = img.convert("L")
    if r == 270:
        out = img.transpose(Image.Transpose.ROTATE_270)
    else:
        out = img.transpose(Image.Transpose.ROTATE_90)
    if out.size != (KINDLE_W, KINDLE_H):
        raise RuntimeError(f"旋轉後尺寸異常：{out.size}，預期 {(KINDLE_W, KINDLE_H)}")
    return out


# ---------------------------------------------------------------------------
# 高階 API
# ---------------------------------------------------------------------------


def normalize_now(now: Optional[datetime] = None) -> datetime:
    """回傳 Asia/Taipei 時區的 aware datetime。"""
    if now is None:
        return datetime.now(TZ_TAIPEI)
    if now.tzinfo is None:
        return now.replace(tzinfo=TZ_TAIPEI)
    return now.astimezone(TZ_TAIPEI)


def render_board_image(
    tasks: Sequence[DisplayTask],
    schedule_day: Optional[ScheduleDay],
    schedule_title: str,
    now: datetime,
    weather: Optional[dict] = None,
    status: Optional[dict] = None,
    schedule_weekday: Optional[int] = None,
    bold_font_path: Optional[str] = None,
    medium_font_path: Optional[str] = None,
    regular_font_path: Optional[str] = None,
    left_margin: Optional[int] = None,
    agenda_style: Optional[str] = None,
) -> Image.Image:
    """用已解析、已排序的任務清單與課表資料繪製橫式看板（1024x758, mode='L'）。"""
    now = normalize_now(now)
    renderer = BoardRenderer(
        bold_font_path, medium_font_path, regular_font_path, left_margin, agenda_style=agenda_style
    )
    return renderer.render(
        tasks,
        schedule_day,
        schedule_title,
        now,
        weather=weather,
        status=status,
        schedule_weekday=schedule_weekday,
    )


def generate_board_image(
    tasks_csv: str,
    schedule_csv: str,
    now: Optional[datetime] = None,
    weather: Optional[dict] = None,
    status: Optional[dict] = None,
    bold_font_path: Optional[str] = None,
    medium_font_path: Optional[str] = None,
    regular_font_path: Optional[str] = None,
    left_margin: Optional[int] = None,
    agenda_style: Optional[str] = None,
) -> Image.Image:
    """從兩份 CSV 文字產生橫式看板影像（1024x758, mode='L'）。"""
    now = normalize_now(now)
    tasks = parse_tasks_csv(tasks_csv)
    schedule = parse_schedule_csv(schedule_csv)
    today = now.date()
    display_tasks = select_tasks(tasks, today)
    weekday, title = select_schedule(today, now.time())
    return render_board_image(
        display_tasks,
        schedule.get(weekday),
        title,
        now,
        weather=weather,
        status=status,
        schedule_weekday=weekday,
        bold_font_path=bold_font_path,
        medium_font_path=medium_font_path,
        regular_font_path=regular_font_path,
        left_margin=left_margin,
        agenda_style=agenda_style,
    )


def save_png(img: Image.Image, out_path: Union[str, Path]) -> Path:
    """存成 8-bit 灰階、無 alpha 的 PNG（optimize=True）。"""
    path = Path(out_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if img.mode != "L":
        img = img.convert("L")
    img.save(path, format="PNG", optimize=True)
    return path


# ---------------------------------------------------------------------------
# 輸入載入 / CLI
# ---------------------------------------------------------------------------


def load_text(source: str, timeout: float = DEFAULT_CSV_TIMEOUT) -> str:
    """讀取 CSV 文字。source 為 http(s) URL 時下載，否則視為本機檔案路徑。"""
    if re.match(r"^https?://", source, re.I):
        req = urllib.request.Request(
            source,
            headers={"User-Agent": "kindle-homework-board-renderer/2.0"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                status = getattr(resp, "status", 200)
                if status != 200:
                    raise RuntimeError(f"下載 CSV 失敗（HTTP {status}）：{source}")
                raw = resp.read()
        except urllib.error.URLError as exc:
            raise RuntimeError(f"下載 CSV 失敗：{source}：{exc}") from exc
        return raw.decode("utf-8-sig")
    return Path(source).read_text(encoding="utf-8-sig")


def _parse_now_argument(value: str) -> datetime:
    dt = datetime.fromisoformat(value.strip())
    return normalize_now(dt)


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Render the Kindle Paperwhite 1 homework board (1024x758 landscape preview + 758x1024 grayscale PNG)."
    )
    parser.add_argument("--now", help="覆寫目前時間（ISO 格式，如 2026-12-21T15:59），僅供預覽／測試")
    parser.add_argument("--output", help="覆寫 OUTPUT_PATH（Kindle 758x1024 直式 PNG）")
    parser.add_argument("--preview", help="覆寫 PREVIEW_PATH（未旋轉 1024x758 預覽 PNG）")
    parser.add_argument("--tasks-file", help="本機 Tasks CSV 路徑（覆寫 TASKS_CSV_URL）")
    parser.add_argument("--schedule-file", help="本機 Schedule CSV 路徑（覆寫 SCHEDULE_CSV_URL）")
    parser.add_argument("--weather-file", help="本機天氣 JSON 路徑（覆寫 WEATHER_JSON_PATH）")
    parser.add_argument("--status-file", help="本機 Kindle 狀態 JSON 路徑（覆寫 KINDLE_STATUS_JSON_PATH）")
    parser.add_argument("--left-margin", type=int, help="覆寫 BOARD_LEFT_MARGIN（0~200，預設 40）")
    parser.add_argument("--rotate", help="覆寫 BOARD_ROTATE（90 或 270，預設 270）")
    parser.add_argument(
        "--agenda-style",
        choices=tuple(AGENDA_STYLES.keys()),
        help="行程清單樣式：loose-dashed（預設：放寬＋細虛線）、loose（放寬上下間距）、current（舊間距）",
    )
    args = parser.parse_args(argv)

    tasks_source = (args.tasks_file or os.environ.get("TASKS_CSV_URL", "")).strip()
    schedule_source = (args.schedule_file or os.environ.get("SCHEDULE_CSV_URL", "")).strip()
    if not tasks_source:
        print("錯誤：缺少 TASKS_CSV_URL 環境變數（或 --tasks-file）", file=sys.stderr)
        return 2
    if not schedule_source:
        print("錯誤：缺少 SCHEDULE_CSV_URL 環境變數（或 --schedule-file）", file=sys.stderr)
        return 2

    try:
        rotate = normalize_rotate(args.rotate if args.rotate is not None else os.environ.get("BOARD_ROTATE", ""))
        left_margin = normalize_left_margin(
            args.left_margin if args.left_margin is not None else os.environ.get("BOARD_LEFT_MARGIN", "")
        )
        agenda_style = normalize_agenda_style(
            args.agenda_style if args.agenda_style is not None else os.environ.get("BOARD_AGENDA_STYLE")
        )
    except ValueError as exc:
        print(f"錯誤：{exc}", file=sys.stderr)
        return 2

    output_path = (args.output or os.environ.get("OUTPUT_PATH", "")).strip() or "dist/board.png"
    preview_path = (args.preview or os.environ.get("PREVIEW_PATH", "")).strip()
    now = _parse_now_argument(args.now) if args.now else datetime.now(TZ_TAIPEI)

    weather_path = (args.weather_file or os.environ.get("WEATHER_JSON_PATH", "")).strip()
    status_path = (args.status_file or os.environ.get("KINDLE_STATUS_JSON_PATH", "")).strip()
    weather = weather_mod.load_weather_file(weather_path) if weather_path else None
    status = load_status_file(status_path) if status_path else None

    tasks_csv = load_text(tasks_source)
    schedule_csv = load_text(schedule_source)

    tasks = parse_tasks_csv(tasks_csv)
    schedule = parse_schedule_csv(schedule_csv)
    today = now.date()
    display_tasks = select_tasks(tasks, today)
    weekday, title = select_schedule(today, now.time())

    renderer = BoardRenderer(left_margin=left_margin, agenda_style=agenda_style)
    landscape = renderer.render(
        display_tasks,
        schedule.get(weekday),
        title,
        now,
        weather=weather,
        status=status,
        schedule_weekday=weekday,
    )
    kindle_img = rotate_for_kindle(landscape, rotate)
    out = save_png(kindle_img, output_path)
    if preview_path:
        save_png(landscape, preview_path)

    weather_panel = weather_mod.select_weather_panel(weather, now)
    status_info = parse_kindle_status(status)
    print(
        f"[render_board] {out} | {kindle_img.size[0]}x{kindle_img.size[1]} mode={kindle_img.mode} | "
        f"rotate={rotate} left_margin={left_margin} | "
        f"now={now.isoformat(timespec='minutes')} | schedule={title} | "
        f"tasks shown={sum(1 for t in display_tasks if not t.done)} undone / {len(display_tasks)} total | "
        f"weather={weather_panel['label']} {weather_panel['category']} | "
        f"sync={status_info['sync_text']} battery={status_info['battery_text']}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
