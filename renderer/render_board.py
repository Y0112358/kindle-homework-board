#!/usr/bin/env python3
"""Kindle Paperwhite 1 (758x1024) 每日作業與課表電子紙看板產圖引擎。

讀取兩份 Google Sheets 發布的 CSV（Tasks / Schedule），輸出 758x1024 的 8-bit 灰階 PNG。

環境變數：
    TASKS_CSV_URL       Tasks 分頁的 CSV URL（必填；也接受本機檔案路徑，方便測試）
    SCHEDULE_CSV_URL    Schedule 分頁的 CSV URL（必填；也接受本機檔案路徑）
    OUTPUT_PATH         輸出 PNG 路徑，預設 dist/board.png
    FONT_BOLD_PATH      中文粗體字型路徑（建議 NotoSansTC-Bold.ttf / .otf）
    FONT_REGULAR_PATH   中文一般字型路徑（建議 NotoSansTC-Regular.ttf / .otf）

設計原則：
    * 全程使用 Asia/Taipei 時區。
    * 影像中不印出腳本執行時間，資料未變時像素完全一致（PNG SHA-256 穩定）。
    * 主色調僅使用 純黑(0)、深灰(80)、淺灰底(230)、純白(255)。
    * Footer（y = 976..1024）保持純白，留給 Kindle 端 eips 疊印電量與同步時間。
"""

from __future__ import annotations

import argparse
import csv
import io
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, time
from pathlib import Path
from typing import Iterable, Optional, Sequence, Union
from zoneinfo import ZoneInfo

from PIL import Image, ImageDraw, ImageFont

# ---------------------------------------------------------------------------
# 基本規格
# ---------------------------------------------------------------------------

TZ_TAIPEI = ZoneInfo("Asia/Taipei")

WIDTH, HEIGHT = 758, 1024

# 頂部預留給 Kindle 原生狀態列的區域（約 20px，與 Header 同為黑底，視覺上連成一條黑色狀態列）。
# Header 的文字（日期／已完成）從 TOP_MARGIN 以下開始排版，避免被 framework 重繪的狀態列壓到。
TOP_MARGIN = 20
HEADER_TOP = 0
HEADER_BAR_HEIGHT = 84  # 實際承載文字的 Header 高度
HEADER_BOTTOM = TOP_MARGIN + HEADER_BAR_HEIGHT  # 104
HEADER_TEXT_CENTER_Y = TOP_MARGIN + HEADER_BAR_HEIGHT // 2  # 62
TASKS_TOP = HEADER_BOTTOM  # 104
TASKS_BOTTOM = 650
SCHEDULE_TOP = 650
SCHEDULE_BOTTOM = 976
FOOTER_TOP = 976

# 電子紙限定色階（繪製時使用 RGB，最後統一轉 L）
INK = (0, 0, 0)
GRAY = (80, 80, 80)
LIGHT_BG = (230, 230, 230)
PAPER = (255, 255, 255)
BLACK = 0
DARK_GRAY = 80
LIGHT_GRAY = 230
WHITE = 255

PAD_X = 24

# ---- Header ----
HEADER_DATE_FONT_SIZE = 38
HEADER_COUNT_FONT_SIZE = 26

# ---- Tasks ----
# 2026-12 調整：字型約放大 20%、行高與項目間距加大（電子紙上更好讀）
TASKS_TOP_PAD = 8
TASKS_BOTTOM_PAD = 8
TASK_FONT_SIZE = 34  # 原 28px → +21%
NOTE_FONT_SIZE = 24  # 原 20px → +20%
TASK_LINE_H = 46  # 原 34px；34px 字型 + 行距
NOTE_LINE_H = 34  # 原 22px
NOTE_INLINE_GAP = 16  # 單行任務把短備註放在右側時的最小間距
ITEM_GAP = 12  # 原 4px；任務項目之間的間隔
MAX_TASK_LINES = 2
CHECKBOX_SIZE = 32  # 原 26px，配合字型放大
CHECKBOX_BORDER = 3
TEXT_LEFT = PAD_X + CHECKBOX_SIZE + 14  # 70
TEXT_RIGHT = WIDTH - PAD_X  # 734
TEXT_WIDTH = TEXT_RIGHT - TEXT_LEFT  # 664
MAX_VISIBLE_TASKS = 10
OVERFLOW_FONT_SIZE = 24
OVERFLOW_LINE_H = 34
EMPTY_FONT_SIZE = 28

# ---- Schedule ----
SCHEDULE_RULE_H = 3
SCHEDULE_TITLE_FONT_SIZE = 28
SCHEDULE_TITLE_CENTER_Y = 678
PERIOD_GRID_TOP = 704
PERIOD_CELL_H = 50
PERIOD_CELL_GAP = 10
PERIOD_ROW2_TOP = PERIOD_GRID_TOP + PERIOD_CELL_H + PERIOD_CELL_GAP  # 764
PERIOD_FONT_SIZE = 26
PERIOD_MIN_FONT_SIZE = 16
PERIOD_CELL_RADIUS = 8
MAX_PERIODS = 7
ITEMS_BOX_TOP = 860
ITEMS_BOX_BOTTOM = 966
ITEMS_BOX_RADIUS = 10
ITEMS_PADDING_X = 18
ITEMS_FONT_SIZE = 26
ITEMS_LINE_H = 34
ITEMS_MAX_LINES = 2

WEEKDAY_CHARS = {1: "一", 2: "二", 3: "三", 4: "四", 5: "五", 6: "六", 7: "日"}
WEEKDAY_NAMES = {1: "週一", 2: "週二", 3: "週三", 4: "週四", 5: "週五"}

DEFAULT_CSV_TIMEOUT = 20.0
SYNC_CLOCK_TOKEN = "DAILY"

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
class TaskLayout:
    task: DisplayTask
    lines: tuple[str, ...]
    note: Optional[str]
    y0: int
    y1: int  # exclusive
    note_inline: bool = False  # True: 備註畫在首行右側；False: 備註畫在任務文字下方


@dataclass(frozen=True)
class TaskPlan:
    layouts: tuple[TaskLayout, ...]
    hidden_count: int
    overflow_y: Optional[int] = None  # 「...尚有 N 項未顯示」列的頂端 y；沒有隱藏項目時為 None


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
        if 1 <= wd <= 5:
            periods = (row.get("periods") or "").strip()
            items = " ".join((row.get("items") or "").split())
            days[wd] = ScheduleDay(weekday=wd, periods=periods, items=items)
    return days


def split_periods(raw: str, max_periods: int = MAX_PERIODS) -> list[str]:
    """以半形或全形斜線切割節次，移除空白項目並限制節數。"""
    parts = [p.strip() for p in (raw or "").replace("／", "/").split("/")]
    return [p for p in parts if p][:max_periods]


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
    """決定看板要顯示哪一天的課表與標題，回傳 (weekday 1..5, 標題字串)。

    * 週一～週五 且 時間 < 16:00 → 今日課表 (週X)
    * 週一～週四 且 時間 >= 16:00 → 明日課表 (週X)
    * 週五 >= 16:00、週六全日、週日全日 → 下週一課表
    """
    minutes = now_time.hour * 60 + now_time.minute
    wd = today.isoweekday()  # 1=Mon .. 7=Sun
    if 1 <= wd <= 5 and minutes < 16 * 60:
        return wd, f"今日課表 ({WEEKDAY_NAMES[wd]})"
    if 1 <= wd <= 4 and minutes >= 16 * 60:
        return wd + 1, f"明日課表 ({WEEKDAY_NAMES[wd + 1]})"
    return 1, "下週一課表"


# ---------------------------------------------------------------------------
# 字型解析
# ---------------------------------------------------------------------------

_HERE = Path(__file__).resolve().parent
_FONT_DIR = _HERE / "fonts"


def _font_candidates(bold: bool) -> list[str]:
    names = (
        ["NotoSansTC-Bold.ttf", "NotoSansTC-Bold.otf"]
        if bold
        else ["NotoSansTC-Regular.ttf", "NotoSansTC-Regular.otf"]
    )
    cands = [str(_FONT_DIR / n) for n in names]
    cands.append(str(_FONT_DIR / "NotoSansTC-VF.ttf"))

    if os.name == "nt":
        win = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
        cands.append(str(win / "NotoSansTC-VF.ttf"))
        cands.append(str(win / ("msjhbd.ttc" if bold else "msjh.ttc")))
    else:
        cands.extend(
            [
                "/usr/share/fonts/opentype/noto/"
                + ("NotoSansCJK-Bold.ttc" if bold else "NotoSansCJK-Regular.ttc"),
                "/usr/share/fonts/truetype/noto/"
                + ("NotoSansTC-Bold.ttf" if bold else "NotoSansTC-Regular.ttf"),
                "/Library/Fonts/"
                + ("NotoSansTC-Bold.otf" if bold else "NotoSansTC-Regular.otf"),
                "/System/Library/Fonts/PingFang.ttc",
            ]
        )
    return cands


def load_font_file(path: str, size: int, bold: bool) -> ImageFont.FreeTypeFont:
    """載入字型；若是可變字型（*-VF.ttf）則切換成 Bold / Regular 實例。"""
    font = ImageFont.truetype(path, size)
    stem = Path(path).stem.upper()
    if "VF" in stem:
        target = "Bold" if bold else "Regular"
        try:
            names = [n.decode() if isinstance(n, bytes) else n for n in font.get_variation_names()]
            if target not in names:
                raise OSError(f"可變字型缺少 {target} 實例")
            font.set_variation_by_name(target)
        except Exception as exc:  # pragma: no cover - 取決於系統字型
            raise OSError(f"無法設定可變字型粗細 {target}: {path}: {exc}") from exc
    return font


def resolve_font_path(bold: bool, override: Optional[str] = None) -> str:
    """決定字型檔路徑：override → 環境變數 → renderer/fonts → 系統字型。"""
    env_name = "FONT_BOLD_PATH" if bold else "FONT_REGULAR_PATH"
    requested = (override or os.environ.get(env_name, "")).strip()
    if requested:
        if not Path(requested).is_file():
            raise FileNotFoundError(f"{env_name} 指定的字型檔不存在：{requested}")
        load_font_file(requested, 20, bold)  # 驗證可載入
        return requested

    for cand in _font_candidates(bold):
        if not Path(cand).is_file():
            continue
        try:
            load_font_file(cand, 20, bold)
            return cand
        except Exception:
            continue

    raise FileNotFoundError(
        "找不到中文字型。請設定 FONT_BOLD_PATH / FONT_REGULAR_PATH，"
        f"或將 NotoSansTC-Bold / NotoSansTC-Regular（.ttf 或 .otf）放入 {_FONT_DIR}"
    )


# ---------------------------------------------------------------------------
# 文字斷行與量測
# ---------------------------------------------------------------------------

_TOKEN_RE = re.compile(r"[A-Za-z0-9]+(?:[._\-/:][A-Za-z0-9]+)*|.", re.S)
ELLIPSIS = "…"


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


# ---------------------------------------------------------------------------
# 渲染器
# ---------------------------------------------------------------------------


class BoardRenderer:
    """負責所有繪製邏輯；建構時解析字型，之後可重複使用。"""

    def __init__(self, bold_font_path: Optional[str] = None, regular_font_path: Optional[str] = None) -> None:
        self.bold_path = resolve_font_path(True, bold_font_path)
        self.regular_path = resolve_font_path(False, regular_font_path)
        self._font_cache: dict[tuple[int, bool], ImageFont.FreeTypeFont] = {}

        self.f_header_date = self._font(HEADER_DATE_FONT_SIZE, True)
        self.f_header_count = self._font(HEADER_COUNT_FONT_SIZE, True)
        self.f_task = self._font(TASK_FONT_SIZE, True)
        self.f_note = self._font(NOTE_FONT_SIZE, False)
        self.f_overflow = self._font(OVERFLOW_FONT_SIZE, False)
        self.f_empty = self._font(EMPTY_FONT_SIZE, False)
        self.f_sched_title = self._font(SCHEDULE_TITLE_FONT_SIZE, True)
        self.f_period = self._font(PERIOD_FONT_SIZE, False)
        self.f_items = self._font(ITEMS_FONT_SIZE, True)

    # ---- 字型快取 ---------------------------------------------------------

    def _font(self, size: int, bold: bool) -> ImageFont.FreeTypeFont:
        key = (size, bold)
        if key not in self._font_cache:
            path = self.bold_path if bold else self.regular_path
            self._font_cache[key] = load_font_file(path, size, bold)
        return self._font_cache[key]

    # ---- 任務版面規劃（公開給測試檢查） ----------------------------------

    def plan_tasks(self, tasks: Sequence[DisplayTask]) -> TaskPlan:
        """計算要顯示的任務、每筆換行結果與 y 座標；保證不超出 84–650 區塊。"""
        if not tasks:
            return TaskPlan(layouts=(), hidden_count=0, overflow_y=None)

        prepared: list[dict] = []
        for t in tasks:
            prefix = ""
            if t.overdue:
                prefix += "[逾期] "
            prefix += f"[{t.category}] "
            lines = wrap_text(t.task, self.f_task, TEXT_WIDTH, MAX_TASK_LINES, initial_prefix=prefix)
            note_inline = False
            note_line: Optional[str] = None
            if t.note:
                note_w = self.f_note.getlength(t.note)
                line_w = self.f_task.getlength(lines[0])
                if len(lines) == 1 and line_w + NOTE_INLINE_GAP + note_w <= TEXT_WIDTH:
                    # 單行任務且空間足夠：備註放右側（省下一行高度）
                    note_inline = True
                    note_line = t.note
                else:
                    note_line = truncate_to_width(t.note, self.f_note, TEXT_WIDTH)
            height = len(lines) * TASK_LINE_H
            if note_line and not note_inline:
                height += NOTE_LINE_H
            prepared.append(
                {
                    "task": t,
                    "lines": lines,
                    "note": note_line,
                    "note_inline": note_inline,
                    "height": height,
                }
            )

        avail_top = TASKS_TOP + TASKS_TOP_PAD
        avail_bottom = TASKS_BOTTOM - TASKS_BOTTOM_PAD
        available = avail_bottom - avail_top

        def total_h(items: Sequence[dict]) -> int:
            if not items:
                return 0
            return sum(i["height"] for i in items) + ITEM_GAP * (len(items) - 1)

        cap = min(len(prepared), MAX_VISIBLE_TASKS)
        if cap == len(prepared) and total_h(prepared[:cap]) <= available:
            shown = prepared[:cap]
            hidden = 0
        else:
            # 需要顯示「...尚有 N 項未顯示」，先預留該列高度
            budget = available - (OVERFLOW_LINE_H + ITEM_GAP)
            shown = []
            used = 0
            for item in prepared[:cap]:
                gap = ITEM_GAP if shown else 0
                if used + gap + item["height"] <= budget:
                    shown.append(item)
                    used += gap + item["height"]
                else:
                    break
            hidden = len(prepared) - len(shown)

        layouts: list[TaskLayout] = []
        y = avail_top
        for i, item in enumerate(shown):
            if i > 0:
                y += ITEM_GAP
            h = item["height"]
            layouts.append(
                TaskLayout(
                    task=item["task"],
                    lines=tuple(item["lines"]),
                    note=item["note"],
                    y0=y,
                    y1=y + h,
                    note_inline=item["note_inline"],
                )
            )
            y += h

        overflow_y: Optional[int] = None
        if hidden > 0:
            overflow_y = y + ITEM_GAP
        return TaskPlan(layouts=tuple(layouts), hidden_count=hidden, overflow_y=overflow_y)

    # ---- 主流程 -----------------------------------------------------------

    def render(
        self,
        tasks: Sequence[DisplayTask],
        schedule_day: Optional[ScheduleDay],
        schedule_title: str,
        now: datetime,
    ) -> Image.Image:
        img = Image.new("RGB", (WIDTH, HEIGHT), PAPER)
        draw = ImageDraw.Draw(img)

        completed = sum(1 for t in tasks if t.done)
        total = len(tasks)

        self._render_header(draw, now, completed, total)
        self._render_tasks(draw, tasks)
        self._render_schedule(draw, schedule_title, schedule_day)
        # Footer（976–1024）不畫任何東西，保持純白留給 Kindle 端疊印

        return img.convert("L")

    # ---- Header -----------------------------------------------------------

    def _render_header(self, draw: ImageDraw.ImageDraw, now: datetime, completed: int, total: int) -> None:
        # 整條黑底（含最上方 TOP_MARGIN 的狀態列區域），文字往下移 TOP_MARGIN 排版
        draw.rectangle([0, HEADER_TOP, WIDTH - 1, HEADER_BOTTOM - 1], fill=INK)
        cy = HEADER_TEXT_CENTER_Y
        date_text = (
            f"{now.year}/{now.month:02d}/{now.day:02d} ({WEEKDAY_CHARS[now.isoweekday()]})"
        )
        draw.text((PAD_X, cy), date_text, font=self.f_header_date, fill=PAPER, anchor="lm")
        count_text = f"已完成 {completed} / {total}"
        draw.text((WIDTH - PAD_X, cy), count_text, font=self.f_header_count, fill=PAPER, anchor="rm")

    # ---- Tasks ------------------------------------------------------------

    def _render_tasks(self, draw: ImageDraw.ImageDraw, tasks: Sequence[DisplayTask]) -> None:
        if not tasks:
            draw.text(
                (WIDTH // 2, (TASKS_TOP + TASKS_BOTTOM) // 2),
                "今天沒有作業，好好休息！",
                font=self.f_empty,
                fill=GRAY,
                anchor="mm",
            )
            return

        plan = self.plan_tasks(tasks)
        if not plan.layouts:
            # 極端情況（單筆任務高度超過預算）：仍顯示提示，不讓區塊空白
            draw.text(
                (WIDTH // 2, (TASKS_TOP + TASKS_BOTTOM) // 2),
                f"...尚有 {plan.hidden_count} 項未顯示",
                font=self.f_overflow,
                fill=GRAY,
                anchor="mm",
            )
            return

        for layout in plan.layouts:
            self._draw_task_item(draw, layout)

        if plan.hidden_count > 0 and plan.overflow_y is not None:
            text = f"...尚有 {plan.hidden_count} 項未顯示"
            cy = plan.overflow_y + OVERFLOW_LINE_H // 2
            draw.text((WIDTH // 2, cy), text, font=self.f_overflow, fill=GRAY, anchor="mm")

    def _draw_task_item(self, draw: ImageDraw.ImageDraw, layout: TaskLayout) -> None:
        t = layout.task
        color = GRAY if t.done else INK

        box_top = layout.y0 + (TASK_LINE_H - CHECKBOX_SIZE) // 2
        self._draw_checkbox(draw, PAD_X, box_top, t.done)

        y = layout.y0
        for line in layout.lines:
            cy = y + TASK_LINE_H // 2
            draw.text((TEXT_LEFT, cy), line, font=self.f_task, fill=color, anchor="lm")
            if t.done:
                w = self.f_task.getlength(line)
                draw.line([(TEXT_LEFT, cy), (TEXT_LEFT + w, cy)], fill=GRAY, width=2)
            y += TASK_LINE_H

        if layout.note:
            if layout.note_inline:
                cy = layout.y0 + TASK_LINE_H // 2
                draw.text((TEXT_RIGHT, cy), layout.note, font=self.f_note, fill=GRAY, anchor="rm")
            else:
                cy = y + NOTE_LINE_H // 2
                draw.text((TEXT_LEFT, cy), layout.note, font=self.f_note, fill=GRAY, anchor="lm")

    @staticmethod
    def _draw_checkbox(draw: ImageDraw.ImageDraw, x: int, y: int, checked: bool) -> None:
        s = CHECKBOX_SIZE
        x1 = x + s - 1
        y1 = y + s - 1
        if checked:
            draw.rounded_rectangle([x, y, x1, y1], radius=5, fill=INK)
            draw.line(
                [(x + 7, y + 16), (x + 13, y + 23), (x + 24, y + 10)],
                fill=PAPER,
                width=4,
                joint="curve",
            )
        else:
            draw.rounded_rectangle([x, y, x1, y1], radius=5, outline=INK, width=CHECKBOX_BORDER)

    # ---- Schedule ---------------------------------------------------------

    def _render_schedule(
        self,
        draw: ImageDraw.ImageDraw,
        title: str,
        day: Optional[ScheduleDay],
    ) -> None:
        # 上緣 3px 實線分隔
        draw.rectangle([0, SCHEDULE_TOP, WIDTH - 1, SCHEDULE_TOP + SCHEDULE_RULE_H - 1], fill=INK)

        # 標題（今日課表 / 明日課表 / 下週一課表）
        draw.text((PAD_X, SCHEDULE_TITLE_CENTER_Y), title, font=self.f_sched_title, fill=INK, anchor="lm")

        # 第 1～7 節：兩列網格（4 + 3）
        periods = split_periods(day.periods if day else "", MAX_PERIODS)
        grid_x0 = PAD_X
        grid_x1 = WIDTH - PAD_X
        total_w = grid_x1 - grid_x0  # 710

        for i in range(MAX_PERIODS):
            if i < 4:
                cols, row, col_idx = 4, 0, i
            else:
                cols, row, col_idx = 3, 1, i - 4
            cw = (total_w - (cols - 1) * PERIOD_CELL_GAP) / cols
            x0 = grid_x0 + col_idx * (cw + PERIOD_CELL_GAP)
            x1 = x0 + cw
            y0 = PERIOD_GRID_TOP if row == 0 else PERIOD_ROW2_TOP
            y1 = y0 + PERIOD_CELL_H
            cx = (x0 + x1) / 2
            cy = (y0 + y1) / 2

            if i < len(periods):
                label = f"{i + 1} {periods[i]}"
                draw.rounded_rectangle(
                    [x0, y0, x1, y1], radius=PERIOD_CELL_RADIUS, fill=PAPER, outline=INK, width=2
                )
                font = self._fit_period_font(label, cw - 16)
                draw.text((cx, cy), label, font=font, fill=INK, anchor="mm")
            else:
                draw.rounded_rectangle(
                    [x0, y0, x1, y1], radius=PERIOD_CELL_RADIUS, fill=LIGHT_BG
                )
                draw.text((cx, cy), f"{i + 1} —", font=self.f_period, fill=GRAY, anchor="mm")

        # 攜帶物品高亮框 y: 860–966
        box = [PAD_X, ITEMS_BOX_TOP, WIDTH - PAD_X, ITEMS_BOX_BOTTOM]
        box_cx = (box[0] + box[2]) / 2
        box_cy = (box[1] + box[3]) / 2
        items_text = (day.items if day else "").strip()

        if items_text:
            draw.rounded_rectangle(box, radius=ITEMS_BOX_RADIUS, fill=INK)
            inner_width = (box[2] - box[0]) - 2 * ITEMS_PADDING_X
            lines = wrap_text(
                items_text,
                self.f_items,
                inner_width,
                ITEMS_MAX_LINES,
                initial_prefix="必帶：",
            )
            total_h = len(lines) * ITEMS_LINE_H
            start_y = box_cy - total_h / 2
            for idx, line in enumerate(lines):
                cy = start_y + idx * ITEMS_LINE_H + ITEMS_LINE_H / 2
                draw.text(
                    (box[0] + ITEMS_PADDING_X, cy),
                    line,
                    font=self.f_items,
                    fill=PAPER,
                    anchor="lm",
                )
        else:
            draw.rounded_rectangle(box, radius=ITEMS_BOX_RADIUS, fill=LIGHT_BG)
            draw.text((box_cx, box_cy), "無特別攜帶物品", font=self.f_items, fill=GRAY, anchor="mm")

    def _fit_period_font(self, text: str, max_width: float) -> ImageFont.FreeTypeFont:
        size = PERIOD_FONT_SIZE
        while size > PERIOD_MIN_FONT_SIZE:
            font = self._font(size, False)
            if font.getlength(text) <= max_width:
                return font
            size -= 2
        return self._font(PERIOD_MIN_FONT_SIZE, False)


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
    bold_font_path: Optional[str] = None,
    regular_font_path: Optional[str] = None,
) -> Image.Image:
    """用已解析、已排序的任務清單與課表資料繪製看板。回傳 mode == 'L' 的 758x1024 影像。"""
    now = normalize_now(now)
    renderer = BoardRenderer(bold_font_path, regular_font_path)
    return renderer.render(tasks, schedule_day, schedule_title, now)


def generate_board_image(
    tasks_csv: str,
    schedule_csv: str,
    now: Optional[datetime] = None,
    bold_font_path: Optional[str] = None,
    regular_font_path: Optional[str] = None,
) -> Image.Image:
    """從兩份 CSV 文字產生看板影像（依 now 的台北時間決定日期與課表）。"""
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
        bold_font_path=bold_font_path,
        regular_font_path=regular_font_path,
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
            headers={"User-Agent": "kindle-homework-board-renderer/1.0"},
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
        description="Render the Kindle Paperwhite 1 homework board (758x1024 8-bit grayscale PNG)."
    )
    parser.add_argument("--now", help="覆寫目前時間（ISO 格式，如 2026-12-21T15:59），僅供預覽／測試")
    parser.add_argument("--output", help="覆寫 OUTPUT_PATH")
    parser.add_argument("--tasks-file", help="本機 Tasks CSV 路徑（覆寫 TASKS_CSV_URL）")
    parser.add_argument("--schedule-file", help="本機 Schedule CSV 路徑（覆寫 SCHEDULE_CSV_URL）")
    args = parser.parse_args(argv)

    tasks_source = (args.tasks_file or os.environ.get("TASKS_CSV_URL", "")).strip()
    schedule_source = (args.schedule_file or os.environ.get("SCHEDULE_CSV_URL", "")).strip()
    if not tasks_source:
        print("錯誤：缺少 TASKS_CSV_URL 環境變數（或 --tasks-file）", file=sys.stderr)
        return 2
    if not schedule_source:
        print("錯誤：缺少 SCHEDULE_CSV_URL 環境變數（或 --schedule-file）", file=sys.stderr)
        return 2

    output_path = (args.output or os.environ.get("OUTPUT_PATH", "")).strip() or "dist/board.png"
    now = _parse_now_argument(args.now) if args.now else datetime.now(TZ_TAIPEI)

    bold_path = resolve_font_path(True)
    regular_path = resolve_font_path(False)

    tasks_csv = load_text(tasks_source)
    schedule_csv = load_text(schedule_source)

    tasks = parse_tasks_csv(tasks_csv)
    schedule = parse_schedule_csv(schedule_csv)
    today = now.date()
    display_tasks = select_tasks(tasks, today)
    weekday, title = select_schedule(today, now.time())

    renderer = BoardRenderer(bold_path, regular_path)
    img = renderer.render(display_tasks, schedule.get(weekday), title, now)
    out = save_png(img, output_path)

    print(
        f"[render_board] {out} | {img.size[0]}x{img.size[1]} mode={img.mode} | "
        f"now={now.isoformat(timespec='minutes')} | schedule={title} | "
        f"tasks shown={sum(1 for t in display_tasks if not t.done)} undone / {len(display_tasks)} total"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
