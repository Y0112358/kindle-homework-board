"""renderer/render_board.py 的單元測試（使用標準庫 unittest，可直接以 pytest 執行）。

執行方式：
    python -m unittest discover -s renderer/tests -p "test_*.py" -v
"""

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import sys
import tempfile
import unittest
from datetime import date, datetime, time, timezone
from pathlib import Path
from unittest import mock

from PIL import Image, ImageChops

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import render_board as rb  # noqa: E402

FIXTURES = Path(__file__).resolve().parent / "fixtures"
TASKS_CSV = FIXTURES / "tasks_sample.csv"
SCHEDULE_CSV = FIXTURES / "schedule_sample.csv"

TZ = rb.TZ_TAIPEI
SEVEN_PERIODS = "國語/數學/英語/自然/體育/社團/自習"


def _make_task(
    due: str,
    task: str = "任務",
    category: str = "其他",
    note: str = "",
    done: bool = False,
    order: int = 0,
) -> rb.BoardTask:
    parsed = rb.parse_date_value(due)
    assert parsed is not None, due
    return rb.BoardTask(due=parsed, category=category, task=task, note=note, done=done, order=order)


def _make_display(
    task: str,
    category: str = "數學",
    note: str = "",
    done: bool = False,
    overdue: bool = False,
    order: int = 0,
) -> rb.DisplayTask:
    return rb.DisplayTask(
        category=category,
        task=task,
        note=note,
        done=done,
        overdue=overdue,
        rank=1,
        due=date(2026, 12, 21),
        order=order,
    )


def _ms_taipei(y: int, m: int, d: int, hh: int, mm: int) -> int:
    return int(datetime(y, m, d, hh, mm, tzinfo=TZ).timestamp() * 1000)


def _sample_status() -> dict:
    return {"ok": True, "battery": 88, "syncedAtMs": _ms_taipei(2026, 12, 25, 11, 31)}


def _sample_weather() -> dict:
    return {
        "available": True,
        "source": "Open-Meteo",
        "place": "新北市新莊區",
        "days": {
            "2026-12-21": {
                "code": 63,
                "category": "rain",
                "description": "陣雨",
                "tmin": 16,
                "tmax": 24,
                "feels_min": 15,
                "feels_max": 23,
                "pop": 70,
            },
            "2026-12-22": {
                "code": 0,
                "category": "clear",
                "description": "晴朗",
                "tmin": 17,
                "tmax": 26,
                "feels_min": 16,
                "feels_max": 27,
                "pop": 10,
            },
            "2026-12-23": {
                "code": 3,
                "category": "overcast",
                "description": "陰",
                "tmin": 15,
                "tmax": 20,
                "feels_min": 14,
                "feels_max": 19,
                "pop": 20,
            },
        },
    }


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _renderer(left_margin: int = rb.DEFAULT_LEFT_MARGIN) -> rb.BoardRenderer:
    return rb.BoardRenderer(left_margin=left_margin)


class DateParsingTests(unittest.TestCase):
    def test_supported_formats(self):
        self.assertEqual(rb.parse_date_value("2026-12-21"), date(2026, 12, 21))
        self.assertEqual(rb.parse_date_value("2026/12/21"), date(2026, 12, 21))
        self.assertEqual(rb.parse_date_value("2026/12/1"), date(2026, 12, 1))
        self.assertEqual(rb.parse_date_value("2026-1-5"), date(2026, 1, 5))
        self.assertEqual(rb.parse_date_value(" 2026/12/21 "), date(2026, 12, 21))

    def test_daily_is_case_insensitive(self):
        for raw in ("DAILY", "daily", "Daily", " dAiLy "):
            self.assertEqual(rb.parse_date_value(raw), "DAILY")

    def test_invalid_dates_return_none(self):
        for raw in ("", "   ", "abc", "2026-02-30", "2026-13-01", "12/21", "2026.12.21", None):
            self.assertIsNone(rb.parse_date_value(raw), repr(raw))

    def test_parse_done(self):
        for raw in ("TRUE", "true", " True ", "1", "yes", True):
            self.assertTrue(rb.parse_done(raw), repr(raw))
        for raw in ("FALSE", "false", "", "0", "no", None, False):
            self.assertFalse(rb.parse_done(raw), repr(raw))


class TaskSelectionTests(unittest.TestCase):
    def test_filter_and_sort_rules(self):
        today = date(2026, 12, 21)
        tasks = [
            _make_task("2026-12-21", "today-undone-1", order=0),
            _make_task("2026-12-20", "overdue-1", order=1),
            _make_task("2026/12/21", "today-done", done=True, order=2),
            _make_task("DAILY", "daily-undone", order=3),
            _make_task("2026-12-25", "future-undone", order=4),
            _make_task("2026-12-21", "today-undone-2", order=5),
            _make_task("2026-12-19", "past-done", done=True, order=6),
            _make_task("daily", "daily-done", done=True, order=7),
            _make_task("2026-12-15", "overdue-2", order=8),
            _make_task("2026-12-25", "future-done", done=True, order=9),
        ]

        selected = rb.select_tasks(tasks, today)
        self.assertEqual(
            [t.task for t in selected],
            [
                "overdue-2",
                "overdue-1",
                "today-undone-1",
                "today-undone-2",
                "daily-undone",
                "today-done",
                "daily-done",
            ],
        )
        self.assertEqual([t.overdue for t in selected], [True, True, False, False, False, False, False])
        self.assertEqual([t.done for t in selected], [False] * 5 + [True, True])
        # 逾期項目依日期舊 → 新
        overdue_dues = [t.due for t in selected if t.overdue]
        self.assertEqual(overdue_dues, [date(2026, 12, 15), date(2026, 12, 20)])

    def test_fixture_csv_with_chinese_long_text_newlines_and_halfwidth_commas(self):
        text = TASKS_CSV.read_text(encoding="utf-8")
        parsed = rb.parse_tasks_csv(text)
        self.assertEqual(len(parsed), 13)

        tasks_text = [t.task for t in parsed]
        # 半形逗號欄位（CSV 引號包覆）完整保留
        self.assertIn("Review Unit 3, practice the dialog with a partner", tasks_text)
        # 欄位內換行完整保留
        multiline = next(t.task for t in parsed if t.task.startswith("應用題"))
        self.assertIn("\n", multiline)
        self.assertIn("計算過程", multiline)
        # 斜線日期 YYYY/M/D 有正確解析
        self.assertEqual(
            next(t.due for t in parsed if "悠遊卡" in t.task),
            date(2026, 12, 18),
        )
        # 不分大小寫的 DAILY
        self.assertEqual(sum(1 for t in parsed if t.is_daily), 2)

        selected = rb.select_tasks(parsed, date(2026, 12, 21))
        names = [t.task for t in selected]

        # 未來日期、昨日以前已完成 → 排除
        self.assertFalse(any("預習分數乘法" in n for n in names))
        self.assertFalse(any("已完成的舊作業" in n for n in names))
        self.assertEqual(len(selected), 11)

        # 逾期未完成：標記 overdue，舊 → 新排序
        overdue = [t for t in selected if t.overdue]
        self.assertEqual(
            [t.task for t in overdue],
            ["補交十一月單字小考訂正", "帶悠遊卡去加值", "社會學習單（臺灣的地形）"],
        )
        self.assertTrue(all(not t.done for t in overdue))

        # 未完成全部排在已完成之前；未完成內 逾期 → 今日 → DAILY
        flags = [t.done for t in selected]
        self.assertEqual(flags, sorted(flags))
        undone_ranks = [t.rank for t in selected if not t.done]
        self.assertEqual(undone_ranks, sorted(undone_ranks))
        self.assertEqual(undone_ranks[0], 0)
        self.assertEqual(undone_ranks[-1], 2)

    def test_blank_checkbox_rows_and_bad_dates_are_skipped(self):
        csv_text = (
            "id,date,category,task,note,done\n"
            ",,,,FALSE\n"
            ",2026-12-21,數學,,,FALSE\n"
            "x1,not-a-date,數學,壞日期,DROP,FALSE\n"
            "x2,2026-12-21,數學,好任務,,FALSE\n"
        )
        parsed = rb.parse_tasks_csv(csv_text)
        self.assertEqual([t.task for t in parsed], ["好任務"])

    def test_csv_with_bom_is_parsed(self):
        csv_text = "\ufeffid,date,category,task,note,done\n1,2026-12-21,國語,朗讀課文,,FALSE\n"
        parsed = rb.parse_tasks_csv(csv_text)
        self.assertEqual(len(parsed), 1)
        self.assertEqual(parsed[0].category, "國語")


class ScheduleSelectionTests(unittest.TestCase):
    def test_weekday_before_16_shows_today(self):
        monday = date(2026, 12, 21)
        self.assertEqual(monday.isoweekday(), 1)
        self.assertEqual(rb.select_schedule(monday, time(8, 0)), (1, "今日事"))
        self.assertEqual(rb.select_schedule(monday, time(15, 59)), (1, "今日事"))

    def test_weekday_at_or_after_16_shows_tomorrow(self):
        monday = date(2026, 12, 21)
        self.assertEqual(rb.select_schedule(monday, time(16, 0)), (2, "明日事"))
        self.assertEqual(rb.select_schedule(monday, time(16, 1)), (2, "明日事"))
        # 接受 datetime 物件
        self.assertEqual(rb.select_schedule(monday, datetime(2026, 12, 21, 16, 1)), (2, "明日事"))
        # 週四 16:00 後顯示週五
        self.assertEqual(rb.select_schedule(date(2026, 12, 24), time(18, 30)), (5, "明日事"))

    def test_friday_after_16_weekend_shows_next_monday(self):
        friday = date(2026, 12, 25)
        self.assertEqual(friday.isoweekday(), 5)
        self.assertEqual(rb.select_schedule(friday, time(15, 59)), (5, "今日事"))
        self.assertEqual(rb.select_schedule(friday, time(16, 5)), (1, "下週一事"))

        saturday = date(2026, 12, 26)
        sunday = date(2026, 12, 27)
        self.assertEqual(saturday.isoweekday(), 6)
        self.assertEqual(sunday.isoweekday(), 7)
        self.assertEqual(rb.select_schedule(saturday, time(9, 0)), (1, "下週一事"))
        self.assertEqual(rb.select_schedule(sunday, time(20, 0)), (1, "下週一事"))

    def test_parse_schedule_fixture(self):
        days = rb.parse_schedule_csv(SCHEDULE_CSV.read_text(encoding="utf-8"))
        self.assertEqual(sorted(days), [1, 2, 3, 4, 5])
        self.assertEqual(days[1].items, "運動服、水壺、直笛")
        self.assertEqual(days[2].items, "美勞用具(色紙, 膠水)、直笛")
        self.assertEqual(days[3].items, "")
        self.assertEqual(
            rb.split_periods(days[1].periods),
            ["國語", "數學", "英語", "自然", "體育", "社團", "自習"],
        )

    def test_split_periods_handles_fullwidth_slash_and_limits(self):
        self.assertEqual(rb.split_periods("國語／數學 / / 英語"), ["國語", "數學", "英語"])
        self.assertEqual(rb.split_periods(""), [])
        many = "/".join(f"科目{i}" for i in range(1, 12))
        self.assertEqual(len(rb.split_periods(many)), 7)


class GeometryTests(unittest.TestCase):
    def test_left_margin_geometry_matches_spec_template_at_20(self):
        g = rb.compute_geometry(20)
        self.assertEqual((g.split_x, g.lx, g.lr, g.lw), (404, 44, 380, 336))
        self.assertEqual((g.rx, g.rr, g.rw), (434, 994, 560))

    def test_left_margin_40_geometry(self):
        g = rb.compute_geometry(40)
        self.assertEqual((g.split_x, g.lx, g.lr, g.lw), (416, 64, 392, 328))
        self.assertEqual((g.rx, g.rr, g.rw), (446, 994, 548))

    def test_normalize_left_margin(self):
        self.assertEqual(rb.normalize_left_margin(None), rb.DEFAULT_LEFT_MARGIN)
        self.assertEqual(rb.normalize_left_margin(""), rb.DEFAULT_LEFT_MARGIN)
        self.assertEqual(rb.normalize_left_margin("20"), 20)
        self.assertEqual(rb.normalize_left_margin(40), 40)
        for bad in ("abc", -1, 201):
            with self.assertRaises(ValueError):
                rb.normalize_left_margin(bad)

    def test_normalize_rotate(self):
        self.assertEqual(rb.normalize_rotate(None), 270)
        self.assertEqual(rb.normalize_rotate(""), 270)
        self.assertEqual(rb.normalize_rotate("270"), 270)
        self.assertEqual(rb.normalize_rotate("90"), 90)
        self.assertEqual(rb.normalize_rotate(270), 270)
        self.assertEqual(rb.normalize_rotate("ROTATE_90"), 90)
        for bad in ("180", "0", "abc"):
            with self.assertRaises(ValueError):
                rb.normalize_rotate(bad)

    def test_renderer_uses_left_margin(self):
        with mock.patch.dict(os.environ, {"BOARD_LEFT_MARGIN": ""}):
            default_renderer = rb.BoardRenderer()
        self.assertEqual(default_renderer.left_margin, rb.DEFAULT_LEFT_MARGIN)
        self.assertEqual(default_renderer.split_x, 416)
        r20 = rb.BoardRenderer(left_margin=20)
        self.assertEqual(r20.geometry, rb.compute_geometry(20))
        self.assertEqual(r20.lr, 380)
        self.assertEqual(r20.rw, 560)


class TextWrappingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = _renderer(20)
        cls.f_task = cls.renderer._font("bold", 26)
        cls.f_note = cls.renderer._font("medium", 18)

    def test_long_chinese_text_wraps_to_at_most_two_lines_with_ellipsis(self):
        long_text = "國語第 8 課生字造詞" * 12
        lines = rb.wrap_text(
            long_text, self.f_task, 400, 2, initial_prefix="[國語] "
        )
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("[國語] "))
        self.assertTrue(lines[-1].endswith("…"))
        for line in lines:
            self.assertLessEqual(self.f_task.getlength(line), 400 + 0.01)

    def test_explicit_newlines_are_preserved(self):
        lines = rb.wrap_text("第一行\n第二行", self.f_task, 400, 3)
        self.assertEqual(lines, ["第一行", "第二行"])

    def test_more_than_two_explicit_lines_get_truncated(self):
        lines = rb.wrap_text("一\n二\n三\n四", self.f_task, 400, 2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith("二"))
        self.assertTrue(lines[1].endswith("…"))

    def test_long_ascii_token_is_split_by_character(self):
        lines = rb.wrap_text("A" * 200, self.f_task, 400, 2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[-1].endswith("…"))
        for line in lines:
            self.assertLessEqual(self.f_task.getlength(line), 400 + 0.01)

    def test_prefix_is_not_split_across_lines(self):
        lines = rb.wrap_text("測" * 100, self.f_task, 400, 2, initial_prefix="[逾期] [自然] ")
        self.assertTrue(lines[0].startswith("[逾期] [自然] "))

    def test_truncate_to_width(self):
        long_note = "需簽名" * 60
        short = rb.truncate_to_width(long_note, self.f_note, 300)
        self.assertTrue(short.endswith("…"))
        self.assertLessEqual(self.f_note.getlength(short), 300 + 0.01)
        self.assertEqual(rb.truncate_to_width("20min", self.f_note, 300), "20min")

    def test_fit_with_ellipsis_measures_the_combined_string(self):
        # 模擬 Linux FreeType 下「字串接上省略號」的實際寬度與個別量測相加不同
        # （曾造成 CI 上超長英數字串截斷後寬度超出 2.4px 的回歸測試）
        class _ShapedFont:
            def getlength(self, s):
                return 18.0 * len(s) + (2.4 if s.endswith("…") and len(s) > 1 else 0.0)

        font = _ShapedFont()
        out = rb._fit_with_ellipsis("A" * 37, font, 672)
        self.assertTrue(out.endswith("…"))
        self.assertLessEqual(font.getlength(out), 672.0)
        self.assertEqual(len(out) - 1, 36)


class WeatherPanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = _renderer(20)
        cls.weather = _sample_weather()

    def test_before_16_shows_today_white_badge(self):
        w = self.renderer._build_weather_context(self.weather, datetime(2026, 12, 21, 15, 59, tzinfo=TZ))
        self.assertEqual(w["label"], "今日")
        self.assertFalse(w["night"])
        self.assertTrue(w["has_data"])
        self.assertEqual(w["icon"], "rain")
        self.assertEqual(w["desc"], "陣雨")
        self.assertEqual(w["temp_text"], "16°–24°C")
        self.assertEqual(w["feels_text"], "體感 15°–23°C")
        self.assertEqual(w["pop_text"], "70%")
        self.assertEqual(w["advice_text"], "建議攜帶雨具")
        self.assertTrue(w["advice_emphasis"])
        self.assertTrue(w["show_advice"])
        # margin 20：膠囊位置與 SPEC 範本一致（x=176）
        self.assertEqual(w["pill_x"], 176)
        self.assertEqual(w["badge_x"], 316)

    def test_at_16_shows_tomorrow_black_badge(self):
        at_16 = self.renderer._build_weather_context(self.weather, datetime(2026, 12, 21, 16, 0, tzinfo=TZ))
        self.assertEqual(at_16["label"], "明日")
        self.assertTrue(at_16["night"])
        self.assertEqual(at_16["icon"], "clear")
        self.assertEqual(at_16["desc"], "晴朗")
        self.assertEqual(at_16["temp_text"], "17°–26°C")
        self.assertEqual(at_16["pop_text"], "10%")
        self.assertEqual(at_16["advice_text"], "降雨機率低")
        self.assertFalse(at_16["advice_emphasis"])
        self.assertTrue(at_16["show_advice"])

    def test_low_temperature_shows_warm_advice(self):
        # 2026-12-21 20:00 → 明日 12-22（clear, tmin 17）→ 降雨機率低
        w = self.renderer._build_weather_context(self.weather, datetime(2026, 12, 22, 20, 0, tzinfo=TZ))
        self.assertEqual(w["label"], "明日")
        # 12-23 overcast, pop 20, tmin 15 → 注意保暖外套
        self.assertEqual(w["icon"], "overcast")
        self.assertEqual(w["advice_text"], "注意保暖外套")
        self.assertFalse(w["advice_emphasis"])

    def test_weather_fonts_enlarged_one_level(self):
        w = self.renderer._build_weather_context(self.weather, datetime(2026, 12, 21, 15, 59, tzinfo=TZ))
        self.assertEqual(w["place_font"], 18)
        self.assertEqual(w["badge_font"], 16)
        self.assertEqual(w["desc_font"], 24)
        self.assertEqual(w["temp_font"], 48)
        self.assertEqual(w["feels_font"], 18)
        self.assertEqual(w["pop_label_font"], 15)
        self.assertEqual(w["pop_font"], 28)
        self.assertEqual(w["advice_font"], 20)
        self.assertEqual((w["desc_y"], w["temp_y"], w["feels_y"]), (90, 146, 176))
        self.assertEqual((w["pop_label_y"], w["pop_value_y"]), (12, 40))
        # 與其他元素不重疊：降雨數值底部仍在分隔線 y=272 之上
        self.assertLess(w["rain_y"] + w["pop_value_y"] + 6, 272)

    def test_missing_weather_renders_placeholder(self):
        for weather in (None, {}, {"available": False, "days": {}}):
            w = self.renderer._build_weather_context(weather, datetime(2026, 12, 21, 9, 0, tzinfo=TZ))
            self.assertFalse(w["has_data"])
            self.assertEqual(w["place"], "新北市新莊區")
            self.assertEqual(w["label"], "今日")
            self.assertEqual(w["desc"], "尚無天氣資料")
            self.assertEqual(w["temp_text"], "--°C")
            self.assertEqual(w["feels_text"], "")
            self.assertEqual(w["pop_text"], "--%")
            self.assertFalse(w["show_advice"])
            self.assertEqual(w["icon_color"], "#BBBBBB")

    def test_svg_contains_weather_texts(self):
        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        svg = self.renderer.build_svg([], None, "今日事", now, weather=self.weather, schedule_weekday=1)
        for text in ("新北市新莊區", ">今日<", "陣雨", "16°–24°C", "體感 15°–23°C", "最高降雨機率", "70%", "建議攜帶雨具"):
            self.assertIn(text, svg)
        svg_missing = self.renderer.build_svg([], None, "今日事", now, weather=None, schedule_weekday=1)
        self.assertIn("尚無天氣資料", svg_missing)
        self.assertIn("--%", svg_missing)
        self.assertNotIn("建議攜帶雨具", svg_missing)

    def test_svg_switches_badge_and_icon_at_16(self):
        svg_pm = self.renderer.build_svg(
            [], None, "明日事", datetime(2026, 12, 21, 16, 1, tzinfo=TZ),
            weather=self.weather, schedule_weekday=2,
        )
        self.assertIn(">明日<", svg_pm)
        self.assertIn("晴朗", svg_pm)
        self.assertIn("降雨機率低", svg_pm)
        # 明日徽章為黑底白字：badge rect fill="#000000"
        self.assertIn(f'x="{self.renderer.lr - 64}" y="30" width="64" height="24" rx="4" fill="#000000"', svg_pm)


class SchedulePanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = _renderer(20)

    def test_seven_periods_compact_rows_do_not_overlap_items_box(self):
        day = rb.ScheduleDay(1, SEVEN_PERIODS, "運動服、水壺")
        ctx = self.renderer._build_schedule_context(day, "今日事", 1)
        periods = ctx["periods"]
        self.assertEqual(len(periods), 7)
        self.assertTrue(ctx["has_periods"])
        self.assertEqual(periods[0]["top"], rb.SCHED_PERIOD_TOP)
        self.assertEqual(periods[1]["top"] - periods[0]["top"], rb.SCHED_PERIOD_ROW_H_COMPACT)
        last_bottom = periods[-1]["top"] + 28
        self.assertEqual(last_bottom, 572)
        self.assertLessEqual(last_bottom, rb.ITEMS_BOX_TOP)
        # 至少留 12px 間距，不與必帶物品框（y=592）重疊
        self.assertGreaterEqual(rb.ITEMS_BOX_TOP - last_bottom, 12)

    def test_up_to_five_periods_use_wide_rows(self):
        day = rb.ScheduleDay(1, "國語/數學/英語/自然/體育", "")
        ctx = self.renderer._build_schedule_context(day, "今日事", 1)
        periods = ctx["periods"]
        self.assertEqual(len(periods), 5)
        self.assertEqual(periods[1]["top"] - periods[0]["top"], rb.SCHED_PERIOD_ROW_H_WIDE)
        self.assertEqual(periods[-1]["top"] + 28, 536)

    def test_subject_truncated_to_column_width(self):
        day = rb.ScheduleDay(1, "非常非常非常非常長的科目名稱/數學", "")
        ctx = self.renderer._build_schedule_context(day, "今日事", 1)
        subject = ctx["periods"][0]["subject"]
        self.assertTrue(subject.endswith("…"))
        font = self.renderer._font("medium", rb.SCHED_PERIOD_FONT)
        self.assertLessEqual(font.getlength(subject), self.renderer.lw - 42 + 0.01)

    def test_badge_x_follows_title_width_without_overlap(self):
        day = rb.ScheduleDay(1, SEVEN_PERIODS, "")
        title_font = self.renderer._font("bold", rb.SCHED_TITLE_FONT)
        for title in ("今日事", "明日事", "下週一事"):
            ctx = self.renderer._build_schedule_context(day, title, 1)
            title_end = ctx["title_x"] + title_font.getlength(title)
            self.assertGreaterEqual(ctx["badge_x"], title_end + 10)
            self.assertLessEqual(ctx["badge_x"] + 56, self.renderer.lr)
            self.assertEqual(ctx["badge_text"], "週一")
        ctx_today = self.renderer._build_schedule_context(day, "今日事", 1)
        ctx_next = self.renderer._build_schedule_context(day, "下週一事", 1)
        # 4 字標題的徽章必須比 3 字標題更靠右，避免重疊
        self.assertGreater(ctx_next["badge_x"], ctx_today["badge_x"])
        # 標題字型放大為 30px：44 + 3*30 + 12 = 146
        self.assertEqual(ctx_today["badge_x"], 146)

    def test_items_box_filled_and_empty_states(self):
        filled = self.renderer._build_schedule_context(
            rb.ScheduleDay(1, SEVEN_PERIODS, "運動服、水壺、直笛"), "今日事", 1
        )
        box = filled["items_box"]
        self.assertTrue(box["has_items"])
        self.assertEqual(box["lines"], ["運動服、水壺、直笛"])
        self.assertEqual(box["line_ys"], [650])
        self.assertEqual(box["label_y"], 618)
        self.assertEqual((box["box_x"], box["box_y"], box["box_w"], box["box_h"]), (44, 592, 336, 96))

        empty = self.renderer._build_schedule_context(rb.ScheduleDay(1, SEVEN_PERIODS, ""), "今日事", 1)
        self.assertFalse(empty["items_box"]["has_items"])
        self.assertEqual(empty["items_box"]["lines"], [])

        svg_filled = self.renderer.build_svg([], rb.ScheduleDay(1, SEVEN_PERIODS, "運動服、水壺"), "今日事",
                                             datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1)
        self.assertIn("必帶物品提醒", svg_filled)
        self.assertNotIn("無特別攜帶物品", svg_filled)
        svg_empty = self.renderer.build_svg([], rb.ScheduleDay(1, SEVEN_PERIODS, ""), "今日事",
                                            datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1)
        self.assertIn("無特別攜帶物品", svg_empty)
        self.assertNotIn("必帶物品提醒", svg_empty)

    def test_long_items_wrap_to_at_most_two_lines(self):
        long_items = "運動服、水壺、直笛、美勞用具（色紙、膠水、剪刀）、跳繩、餐具、口罩、悠遊卡、健保卡、閱讀書"
        ctx = self.renderer._build_schedule_context(rb.ScheduleDay(1, SEVEN_PERIODS, long_items), "今日事", 1)
        box = ctx["items_box"]
        self.assertTrue(box["has_items"])
        self.assertEqual(len(box["lines"]), 2)
        self.assertEqual(box["line_ys"], [650, 680])
        font = self.renderer._font("bold", rb.ITEMS_FONT)
        for line in box["lines"]:
            self.assertLessEqual(font.getlength(line), self.renderer.lw - 36 + 0.01)
        self.assertTrue(box["lines"][-1].endswith("…"))

    def test_schedule_fonts_enlarged_one_level(self):
        ctx = self.renderer._build_schedule_context(rb.ScheduleDay(1, SEVEN_PERIODS, "運動服"), "今日事", 1)
        self.assertEqual(ctx["title_font"], 30)
        self.assertEqual(ctx["badge_font"], 18)
        self.assertEqual(ctx["period_font"], 28)
        self.assertEqual(ctx["num_font"], 20)
        box = ctx["items_box"]
        self.assertEqual((box["label_font"], box["content_font"], box["empty_font"]), (18, 26, 24))
        # 7 節放大字型後列距 34、基線 top+24 仍不碰到必帶框
        self.assertEqual(ctx["periods"][1]["subj_baseline"] - ctx["periods"][0]["subj_baseline"], 34)
        self.assertEqual(ctx["periods"][-1]["subj_baseline"], 544 + 24)
        self.assertLessEqual(ctx["periods"][-1]["top"] + 28, rb.ITEMS_BOX_TOP)

    def test_missing_schedule_shows_placeholder(self):
        ctx = self.renderer._build_schedule_context(None, "今日事", 1)
        self.assertFalse(ctx["has_periods"])
        self.assertFalse(ctx["items_box"]["has_items"])
        svg = self.renderer.build_svg([], None, "今日事", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1)
        self.assertIn("尚無課表資料", svg)


class TaskPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = _renderer(rb.DEFAULT_LEFT_MARGIN)

    def test_adaptive_row_heights(self):
        expected = {
            1: (76, 1, 0),
            5: (76, 5, 0),
            7: (76, 7, 0),
            8: (66, 8, 0),
            9: (59, 9, 0),
            10: (57, 8, 2),
            25: (57, 8, 17),
        }
        for n, (row_h, shown, hidden) in expected.items():
            tasks = [_make_display(f"任務 {i}", order=i) for i in range(n)]
            plan = self.renderer.plan_tasks(tasks)
            self.assertEqual(plan.metrics.row_h, row_h, f"n={n}")
            self.assertEqual(len(plan.layouts), shown, f"n={n}")
            self.assertEqual(plan.hidden_count, hidden, f"n={n}")
            if hidden:
                self.assertIsNotNone(plan.overflow_y)
                self.assertEqual(plan.overflow_text, f"...尚有 {hidden} 項未顯示")
            else:
                self.assertIsNone(plan.overflow_y)
                self.assertEqual(plan.overflow_text, "")

    def test_fonts_and_components_shrink_with_row_height(self):
        m76 = self.renderer.build_metrics(76)
        self.assertEqual((m76.task_font, m76.note_font, m76.capsule_font), (26, 18, 18))
        self.assertEqual((m76.checkbox_size, m76.capsule_w, m76.capsule_h), (28, 64, 32))
        self.assertEqual(m76.check_path, "M6,28 L12,34 L22,22")
        self.assertEqual((m76.task_x, m76.capsule_x, m76.sep_y), (122, 44, 68))

        m66 = self.renderer.build_metrics(66)
        self.assertEqual((m66.task_font, m66.note_font, m66.capsule_font), (23, 16, 16))
        self.assertEqual((m66.checkbox_size, m66.capsule_w, m66.capsule_h), (24, 56, 28))

        m59 = self.renderer.build_metrics(59)
        self.assertEqual((m59.task_font, m59.note_font, m59.capsule_font), (20, 14, 14))
        self.assertEqual((m59.checkbox_size, m59.capsule_w, m59.capsule_h), (22, 50, 25))

        m57 = self.renderer.build_metrics(57)
        self.assertEqual((m57.task_font, m57.note_font, m57.capsule_font), (20, 14, 14))
        self.assertEqual((m57.checkbox_size, m57.capsule_w, m57.capsule_h), (21, 48, 24))
        # 字型與元件只會隨列高縮小，不會放大
        for prev, cur in ((m76, m66), (m66, m59), (m59, m57)):
            self.assertLessEqual(cur.task_font, prev.task_font)
            self.assertLessEqual(cur.note_font, prev.note_font)
            self.assertLessEqual(cur.checkbox_size, prev.checkbox_size)
            self.assertLessEqual(cur.capsule_w, prev.capsule_w)

    def test_rows_fit_inside_tasks_region_and_never_overlap(self):
        for n in (1, 7, 8, 9, 10, 25):
            tasks = [_make_display(f"任務 {i}", order=i) for i in range(n)]
            plan = self.renderer.plan_tasks(tasks)
            prev_y1 = None
            for layout in plan.layouts:
                self.assertGreaterEqual(layout.y0, rb.TASKS_TOP)
                self.assertLessEqual(layout.y1, rb.TASKS_BOTTOM)
                self.assertEqual(layout.y1 - layout.y0, plan.metrics.row_h)
                if prev_y1 is not None:
                    self.assertGreaterEqual(layout.y0, prev_y1)
                prev_y1 = layout.y1
            if plan.overflow_y is not None:
                self.assertEqual(plan.overflow_y, rb.TASKS_TOP + 8 * rb.ROW_H_MANY)
                self.assertLessEqual(plan.overflow_y + plan.metrics.row_h, rb.TASKS_BOTTOM)

    def test_fixture_11_tasks_show_8_plus_overflow_row(self):
        display = rb.select_tasks(rb.parse_tasks_csv(TASKS_CSV.read_text(encoding="utf-8")), date(2026, 12, 21))
        self.assertEqual(len(display), 11)
        plan = self.renderer.plan_tasks(display)
        self.assertEqual(plan.metrics.row_h, 57)
        self.assertEqual(len(plan.layouts), 8)
        self.assertEqual(plan.hidden_count, 3)
        self.assertEqual(plan.overflow_y, 624)
        self.assertEqual(plan.overflow_text, "...尚有 3 項未顯示")
        self.assertLessEqual(plan.overflow_y + plan.metrics.row_h, rb.TASKS_BOTTOM)

    def test_long_task_title_truncated_with_ellipsis(self):
        tasks = [_make_display("國語第 8 課生字造詞" * 12, category="國語")]
        plan = self.renderer.plan_tasks(tasks)
        layout = plan.layouts[0]
        self.assertTrue(layout.text.endswith("…"))
        font = self.renderer._font("bold", plan.metrics.task_font)
        max_w = self.renderer.rw - plan.metrics.task_x - 4
        self.assertLessEqual(font.getlength(layout.text), max_w + 0.01)

    def test_overdue_and_done_rows_formatting(self):
        tasks = [
            _make_display("Unit 4 單字訂正", category="英語", overdue=True, order=0),
            _make_display("第三課生字", category="國語", note="約 20 min", order=1),
            _make_display("帶吉他出門", category="音樂", note="已完成", done=True, order=2),
        ]
        plan = self.renderer.plan_tasks(tasks)
        overdue, normal, done = plan.layouts
        # 逾期以列首實心方框表示，不再有「逾期」膠囊與 [科目] 前綴
        self.assertEqual(overdue.text, "Unit 4 單字訂正")
        self.assertEqual(overdue.category_label, "英語")
        self.assertEqual(normal.category_label, "國語")
        self.assertFalse(normal.text.startswith("["))
        self.assertEqual(normal.note, "約 20 min")
        self.assertEqual(done.category_label, "音樂")
        self.assertEqual(done.note, "已完成")

        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        svg = self.renderer.build_svg(tasks, None, "今日事", now, schedule_weekday=1)
        self.assertIn(">Unit 4 單字訂正<", svg)
        # 「逾期」只出現在 footer 圖例，不再有列上的黑底逾期膠囊
        self.assertEqual(svg.count(">逾期<"), 1)
        self.assertNotIn('text-anchor="middle">逾期<', svg)
        self.assertIn('text-decoration="line-through"', svg)
        self.assertIn("已完成 1 / 3", svg)
        self.assertIn("尚有 2 項未完成", svg)

    def test_task_symbols_match_state(self):
        tasks = [
            _make_display("逾期任務", category="英語", overdue=True, order=0),
            _make_display("今日任務", category="數學", order=1),
            _make_display("例行任務", category="例行", order=2),
        ]
        tasks[2] = rb.DisplayTask(
            category="例行", task="例行任務", note="", done=False, overdue=False,
            rank=2, due=None, order=2,
        )
        ctx = self.renderer._build_tasks_context(tasks)
        self.assertEqual([r["symbol"] for r in ctx["rows"]], ["overdue", "todo", "routine"])
        done_ctx = self.renderer._build_tasks_context(
            [rb.DisplayTask(category="例行", task="例行已完成", note="", done=True, overdue=False,
                            rank=2, due=None, order=0)]
        )
        self.assertEqual(done_ctx["rows"][0]["symbol"], "done")

        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        svg = self.renderer.build_svg(tasks, None, "今日事", now, schedule_weekday=1)
        # 逾期列首為實心黑方框（1 列 + footer 圖例 = 2 次）
        self.assertEqual(svg.count('fill="#000000" stroke="#000000"'), 2)
        # 逾期列改用一般科目膠囊，不再有「逾期」文字膠囊
        self.assertIn(">英語<", svg)
        self.assertEqual(svg.count(">逾期<"), 1)
        self.assertNotIn('text-anchor="middle">逾期<', svg)
        # 例行空心愛心：1 個任務列 + 1 個 footer 圖例 = 2 次
        self.assertEqual(svg.count(rb.HEART_PATH), 2)
        # 一般待辦列首仍是空心方框
        self.assertIn('fill="#FFFFFF" stroke="#000000"', svg)
        # 已完成的灰底白勾仍存在
        self.assertIn('fill="#555555" stroke="#555555"', svg)

    def test_long_note_truncated_and_right_aligned(self):
        tasks = [_make_display("任務", note="備註" * 60)]
        plan = self.renderer.plan_tasks(tasks)
        layout = plan.layouts[0]
        note_font = self.renderer._font("medium", plan.metrics.note_font)
        self.assertTrue(layout.note.endswith("…"))
        self.assertLessEqual(note_font.getlength(layout.note), self.renderer.rw * 0.35 + 0.01)

    def test_long_category_capsule_truncated(self):
        tasks = [_make_display("任務", category="自然與生活科技")]
        plan = self.renderer.plan_tasks(tasks)
        layout = plan.layouts[0]
        self.assertTrue(layout.category_label.endswith("…"))
        font = self.renderer._font("bold", plan.metrics.capsule_font)
        self.assertLessEqual(font.getlength(layout.category_label), plan.metrics.capsule_w - 8 + 0.01)

    def test_tasks_context_progress_and_overflow(self):
        tasks = [
            _make_display("A", order=0),
            _make_display("B", order=1),
            _make_display("C", order=2),
            _make_display("D", order=3),
            _make_display("E", done=True, order=4),
        ]
        ctx = self.renderer._build_tasks_context(tasks)
        self.assertEqual((ctx["total"], ctx["done"], ctx["undone"]), (5, 1, 4))
        self.assertEqual(ctx["progress_fill_w"], 32)
        self.assertEqual(ctx["progress_fill_rx"], 6.0)
        self.assertTrue(ctx["has_tasks"])
        self.assertFalse(ctx["overflow"]["show"])

        empty_ctx = self.renderer._build_tasks_context([])
        self.assertEqual((empty_ctx["total"], empty_ctx["progress_fill_w"]), (0, 0))
        self.assertFalse(empty_ctx["has_tasks"])
        svg = self.renderer.build_svg([], None, "今日事", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1)
        self.assertIn("今天沒有作業，好好休息！", svg)


class FooterStatusTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = _renderer(rb.DEFAULT_LEFT_MARGIN)

    def test_known_status_formats_sync_and_battery(self):
        info = rb.parse_kindle_status(_sample_status())
        self.assertEqual(info["battery"], 88)
        self.assertTrue(info["battery_known"])
        self.assertEqual(info["battery_text"], "88%")
        self.assertEqual(info["battery_fill_w"], 25)
        self.assertEqual(info["sync_text"], "Sync: 12/25 11:31")

    def test_missing_or_invalid_status_shows_placeholders(self):
        for data in (None, {}, {"ok": False}, {"battery": "abc", "syncedAtMs": 0}):
            info = rb.parse_kindle_status(data)
            self.assertIsNone(info["battery"])
            self.assertFalse(info["battery_known"])
            self.assertEqual(info["battery_text"], "--%")
            self.assertEqual(info["battery_fill_w"], 0)
            self.assertEqual(info["sync_text"], "Sync: --/-- --:--")

    def test_battery_edges_and_timestamp_variants(self):
        info0 = rb.parse_kindle_status({"battery": 0, "syncedAtMs": _ms_taipei(2026, 12, 25, 0, 5)})
        self.assertTrue(info0["battery_known"])
        self.assertEqual((info0["battery_text"], info0["battery_fill_w"]), ("0%", 0))
        self.assertEqual(info0["sync_text"], "Sync: 12/25 00:05")

        info100 = rb.parse_kindle_status({"bat": "100"})
        self.assertEqual((info100["battery"], info100["battery_fill_w"]), (100, 28))

        # 秒為單位的時間戳也接受
        sec = int(datetime(2026, 12, 25, 11, 31, tzinfo=TZ).timestamp())
        info_sec = rb.parse_kindle_status({"battery": 50, "synced_at_ms": sec})
        self.assertEqual(info_sec["battery_fill_w"], 14)
        self.assertEqual(info_sec["sync_text"], "Sync: 12/25 11:31")

        # 超出範圍的電量視為無效
        self.assertIsNone(rb.parse_kindle_status({"battery": 150})["battery"])

    def test_svg_footer_contains_sync_and_battery(self):
        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        svg = self.renderer.build_svg([], None, "今日事", now, status=_sample_status(), schedule_weekday=1)
        self.assertIn("Sync: 12/25 11:31", svg)
        self.assertIn(">88%<", svg)
        self.assertIn("Open-Meteo · Google Sheets", svg)
        svg_unknown = self.renderer.build_svg([], None, "今日事", now, status=None, schedule_weekday=1)
        self.assertIn("Sync: --/-- --:--", svg_unknown)
        self.assertIn(">--%<", svg_unknown)

    def test_footer_legend_before_sync(self):
        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        svg = self.renderer.build_svg([], None, "今日事", now, status=_sample_status(), schedule_weekday=1)
        footer_ctx = self.renderer._build_footer_context(_sample_status())
        legend = footer_ctx["legend"]
        self.assertTrue(legend["show"])
        self.assertEqual([e["kind"] for e in legend["entries"]], ["todo", "overdue", "routine", "done"])
        self.assertEqual([e["label"] for e in legend["entries"]], ["待辦", "逾期", "例行", "完成"])
        # 圖例在 Sync 文字前方，且不與左側資料來源重疊
        self.assertLess(legend["right"], legend["sync_start"])
        source_font = self.renderer._font("regular", rb.FOOTER_SOURCE_FONT)
        source_end = self.renderer.lx + source_font.getlength(rb.FOOTER_SOURCE_TEXT)
        self.assertGreater(legend["left"], source_end + 10)
        xs = [e["symbol_x"] for e in legend["entries"]]
        self.assertEqual(xs, sorted(xs))
        for text in ("待辦", "逾期", "例行", "完成", "Sync: 12/25 11:31", "88%"):
            self.assertIn(text, svg)
        # 文件順序：圖例在 Sync 之前
        self.assertLess(svg.index(">待辦<"), svg.index("Sync: 12/25 11:31"))
        self.assertLess(svg.index(">完成<"), svg.index("Sync: 12/25 11:31"))
        self.assertEqual((legend["text_y"], legend["symbol_y"]), (741, 730))
        self.assertAlmostEqual(legend["heart_scale"], 13 / 28.0, places=5)

    def test_load_status_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "status.json"
            good.write_text(json.dumps(_sample_status()), encoding="utf-8")
            self.assertEqual(rb.load_status_file(str(good))["battery"], 88)
            self.assertIsNone(rb.load_status_file(str(Path(tmp) / "missing.json")))
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            self.assertIsNone(rb.load_status_file(str(bad)))
            self.assertIsNone(rb.load_status_file(None))


class RenderOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks_csv = TASKS_CSV.read_text(encoding="utf-8")
        cls.schedule_csv = SCHEDULE_CSV.read_text(encoding="utf-8")
        cls.weather = _sample_weather()
        cls.status = _sample_status()
        cls.renderer40 = _renderer(rb.DEFAULT_LEFT_MARGIN)
        cls.geo40 = rb.compute_geometry(rb.DEFAULT_LEFT_MARGIN)
        # 2026-12-21 15:59（週一）與 16:01：同一份 CSVs，用來驗證 16:00 切換
        cls.now_1559 = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        cls.now_1601 = datetime(2026, 12, 21, 16, 1, tzinfo=TZ)
        cls.img_1559 = rb.generate_board_image(
            cls.tasks_csv, cls.schedule_csv, now=cls.now_1559,
            weather=cls.weather, status=cls.status, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        cls.img_1601 = rb.generate_board_image(
            cls.tasks_csv, cls.schedule_csv, now=cls.now_1601,
            weather=cls.weather, status=cls.status, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )

    def test_landscape_output_is_1024x758_8bit_grayscale_without_alpha(self):
        img = self.img_1559
        self.assertEqual(img.size, (1024, 758))
        self.assertEqual(img.size, (rb.CANVAS_W, rb.CANVAS_H))
        self.assertEqual(img.mode, "L")
        self.assertNotIn("transparency", img.info)

        with tempfile.TemporaryDirectory() as tmp:
            out = rb.save_png(img, Path(tmp) / "preview.png")
            with Image.open(out) as saved:
                self.assertEqual(saved.format, "PNG")
                self.assertEqual(saved.mode, "L")
                self.assertEqual(saved.size, (1024, 758))
                self.assertNotIn("transparency", saved.info)

    def test_kindle_output_is_758x1024_grayscale(self):
        k = rb.rotate_for_kindle(self.img_1559, 270)
        self.assertEqual(k.size, (758, 1024))
        self.assertEqual(k.size, (rb.KINDLE_W, rb.KINDLE_H))
        self.assertEqual(k.mode, "L")
        with tempfile.TemporaryDirectory() as tmp:
            out = rb.save_png(k, Path(tmp) / "board.png")
            with Image.open(out) as saved:
                self.assertEqual(saved.format, "PNG")
                self.assertEqual(saved.mode, "L")
                self.assertEqual(saved.size, (758, 1024))
                self.assertNotIn("transparency", saved.info)

    def test_rotation_orientation_maps_design_left_to_portrait_top(self):
        src = Image.new("L", (1024, 758), 255)
        src.putpixel((2, 100), 0)  # 靠近設計畫布左緣
        r270 = rb.rotate_for_kindle(src, 270)  # 順時針 90°（預設）
        self.assertEqual(r270.getpixel((758 - 1 - 100, 2)), 0)
        r90 = rb.rotate_for_kindle(src, 90)  # 逆時針 90°
        self.assertEqual(r90.getpixel((100, 1024 - 1 - 2)), 0)
        self.assertNotEqual(r270.tobytes(), r90.tobytes())

    def test_left_margin_columns_are_pure_white_and_configurable(self):
        img40 = self.img_1559
        self.assertEqual(img40.crop((0, 0, 40, 758)).getextrema(), (255, 255))

        img20 = rb.generate_board_image(
            self.tasks_csv, self.schedule_csv, now=self.now_1559,
            weather=self.weather, status=self.status, left_margin=20,
        )
        self.assertEqual(img20.size, (1024, 758))
        self.assertEqual(img20.crop((0, 0, 20, 758)).getextrema(), (255, 255))
        self.assertNotEqual(img40.tobytes(), img20.tobytes())

    def test_smart_day_switch_changes_only_left_column(self):
        img_am, img_pm = self.img_1559, self.img_1601
        self.assertNotEqual(img_am.tobytes(), img_pm.tobytes())
        diff = ImageChops.difference(img_am, img_pm)
        bbox = diff.getbbox()
        self.assertIsNotNone(bbox)
        # 差異只在左欄（氣象 + 課表），右欄待辦與標題完全相同
        self.assertLess(bbox[1], 272)  # 氣象區有變
        self.assertLessEqual(bbox[2], self.geo40.split_x)
        self.assertLessEqual(bbox[3], rb.FOOTER_TOP)
        right_box = (self.geo40.rx, 0, self.geo40.rr, rb.FOOTER_TOP)
        self.assertEqual(img_am.crop(right_box).tobytes(), img_pm.crop(right_box).tobytes())

        svg_pm = self.renderer40.build_svg(
            rb.select_tasks(rb.parse_tasks_csv(self.tasks_csv), date(2026, 12, 21)),
            rb.parse_schedule_csv(self.schedule_csv).get(2),
            "明日事",
            self.now_1601,
            weather=self.weather,
            status=self.status,
            schedule_weekday=2,
        )
        self.assertIn("明日事", svg_pm)
        self.assertIn(">週二<", svg_pm)

    def test_friday_1605_and_sunday_show_same_next_monday_schedule(self):
        # 2026-12-25（五）16:05 與 12-27（日）10:00 都顯示「下週一事」與週一課表內容
        empty_tasks = "id,date,category,task,note,done\n"
        fri = rb.generate_board_image(
            empty_tasks, self.schedule_csv, now=datetime(2026, 12, 25, 16, 5, tzinfo=TZ),
            weather=self.weather, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        sun = rb.generate_board_image(
            empty_tasks, self.schedule_csv, now=datetime(2026, 12, 27, 10, 0, tzinfo=TZ),
            weather=self.weather, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        # 課表區（y 272~712, 左欄）像素相同（日期與氣象不同不影響此區）
        box = (0, 272, self.geo40.split_x, rb.FOOTER_TOP)
        self.assertEqual(fri.crop(box).tobytes(), sun.crop(box).tobytes())

    def test_status_only_changes_footer_region(self):
        img_unknown = rb.generate_board_image(
            self.tasks_csv, self.schedule_csv, now=self.now_1559,
            weather=self.weather, status=None, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        diff = ImageChops.difference(self.img_1559, img_unknown)
        bbox = diff.getbbox()
        self.assertIsNotNone(bbox)
        self.assertGreaterEqual(bbox[1], rb.FOOTER_TOP)
        self.assertLess(bbox[1], 758)
        # 主內容區（y < 712）完全相同
        self.assertEqual(
            self.img_1559.crop((0, 0, 1024, rb.FOOTER_TOP)).tobytes(),
            img_unknown.crop((0, 0, 1024, rb.FOOTER_TOP)).tobytes(),
        )

    def test_render_is_deterministic_for_same_inputs(self):
        again = rb.generate_board_image(
            self.tasks_csv, self.schedule_csv, now=self.now_1559,
            weather=self.weather, status=self.status, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        self.assertEqual(self.img_1559.tobytes(), again.tobytes())
        with tempfile.TemporaryDirectory() as tmp:
            rotated = rb.rotate_for_kindle(self.img_1559, 270)
            p1 = rb.save_png(rotated, Path(tmp) / "a.png")
            p2 = rb.save_png(rotated, Path(tmp) / "b.png")
            self.assertEqual(_sha256(p1), _sha256(p2))

    def test_naive_datetime_is_treated_as_taipei_time(self):
        self.assertEqual(rb.normalize_now(datetime(2026, 12, 21, 15, 59)).tzinfo, TZ)
        utc = datetime(2026, 12, 21, 7, 59, tzinfo=timezone.utc)
        self.assertEqual(rb.normalize_now(utc), datetime(2026, 12, 21, 15, 59, tzinfo=TZ))

    def test_empty_tasks_and_missing_schedule_render(self):
        img = rb.generate_board_image(
            "id,date,category,task,note,done\n",
            "weekday,periods,items\n",
            now=datetime(2026, 12, 21, 9, 0, tzinfo=TZ),
        )
        self.assertEqual(img.size, (1024, 758))
        self.assertEqual(img.mode, "L")
        # 空白任務與無課表時仍應有內容（提示文字）
        self.assertLess(img.crop((self.geo40.rx, 168, self.geo40.rr, rb.TASKS_BOTTOM)).getextrema()[0], 200)
        self.assertLess(img.crop((self.geo40.lx, 272, self.geo40.lr, 592)).getextrema()[0], 200)

    def test_many_tasks_and_long_items_render_without_overflow(self):
        tasks = [
            _make_task(
                "2026-12-21",
                f"今天的第 {i} 項作業：請完成課本第 {i} 頁到第 {i + 10} 頁的所有練習題並訂正錯誤",
                category="數學",
                note=f"需簽名 {i}" if i % 2 == 0 else "",
                order=i,
            )
            for i in range(25)
        ]
        display = rb.select_tasks(tasks, date(2026, 12, 21))
        self.assertEqual(len(display), 25)
        plan = self.renderer40.plan_tasks(display)
        self.assertEqual((len(plan.layouts), plan.hidden_count), (8, 17))
        self.assertIsNotNone(plan.overflow_y)
        self.assertLessEqual(plan.overflow_y + plan.metrics.row_h, rb.TASKS_BOTTOM)

        long_items = "運動服、水壺、直笛、美勞用具（色紙、膠水、剪刀）、跳繩、餐具、口罩、悠遊卡、健保卡、閱讀書"
        day = rb.ScheduleDay(1, SEVEN_PERIODS, long_items)
        img = rb.render_board_image(
            display, day, "今日事", self.now_1559, weather=self.weather, status=self.status,
            schedule_weekday=1, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        self.assertEqual(img.size, (1024, 758))
        self.assertEqual(img.mode, "L")

    def test_save_png_converts_rgb_to_grayscale(self):
        rgb = Image.new("RGB", (16, 16), (255, 0, 0))
        with tempfile.TemporaryDirectory() as tmp:
            out = rb.save_png(rgb, Path(tmp) / "nested" / "sample.png")
            with Image.open(out) as saved:
                self.assertEqual(saved.mode, "L")


class CliTests(unittest.TestCase):
    def test_cli_main_writes_kindle_png_and_preview_with_local_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmpdir = Path(tmp)
            weather_file = tmpdir / "weather.json"
            weather_file.write_text(json.dumps(_sample_weather(), ensure_ascii=False), encoding="utf-8")
            status_file = tmpdir / "status.json"
            status_file.write_text(json.dumps(_sample_status()), encoding="utf-8")
            out = tmpdir / "dist" / "board.png"
            preview = tmpdir / "dist" / "preview.png"

            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = rb.main(
                    [
                        "--tasks-file", str(TASKS_CSV),
                        "--schedule-file", str(SCHEDULE_CSV),
                        "--weather-file", str(weather_file),
                        "--status-file", str(status_file),
                        "--output", str(out),
                        "--preview", str(preview),
                        "--now", "2026-12-21T15:59",
                        "--left-margin", "20",
                        "--rotate", "90",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(out.is_file())
            self.assertTrue(preview.is_file())
            with Image.open(out) as img:
                self.assertEqual(img.size, (758, 1024))
                self.assertEqual(img.mode, "L")
            with Image.open(preview) as img:
                self.assertEqual(img.size, (1024, 758))
                self.assertEqual(img.mode, "L")
            stdout = buf.getvalue()
            self.assertIn("今日事", stdout)
            self.assertIn("rotate=90 left_margin=20", stdout)
            self.assertIn("battery=88%", stdout)

    def test_cli_main_respects_environment_variables(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "board.png"
            preview = Path(tmp) / "preview.png"
            env = {
                "TASKS_CSV_URL": str(TASKS_CSV),
                "SCHEDULE_CSV_URL": str(SCHEDULE_CSV),
                "OUTPUT_PATH": str(out),
                "PREVIEW_PATH": str(preview),
                "BOARD_ROTATE": "90",
                "BOARD_LEFT_MARGIN": "20",
                "WEATHER_JSON_PATH": "",
                "KINDLE_STATUS_JSON_PATH": "",
            }
            with mock.patch.dict(os.environ, env, clear=False):
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    rc = rb.main(["--now", "2026-12-21T15:59"])
            self.assertEqual(rc, 0)
            with Image.open(out) as img:
                self.assertEqual((img.size, img.mode), ((758, 1024), "L"))
            with Image.open(preview) as img:
                self.assertEqual((img.size, img.mode), ((1024, 758), "L"))
            self.assertIn("rotate=90 left_margin=20", buf.getvalue())

    def test_cli_main_requires_csv_sources(self):
        with mock.patch.dict(os.environ, {"TASKS_CSV_URL": "", "SCHEDULE_CSV_URL": ""}):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = rb.main([])
            self.assertEqual(rc, 2)
            self.assertIn("TASKS_CSV_URL", err.getvalue())

    def test_cli_main_rejects_invalid_options(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "board.png"
            base = [
                "--tasks-file", str(TASKS_CSV),
                "--schedule-file", str(SCHEDULE_CSV),
                "--output", str(out),
                "--now", "2026-12-21T15:59",
            ]
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = rb.main(base + ["--rotate", "180"])
            self.assertEqual(rc, 2)
            self.assertIn("ROTATE", err.getvalue())

            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = rb.main(base + ["--left-margin", "999"])
            self.assertEqual(rc, 2)
            self.assertIn("LEFT_MARGIN", err.getvalue())
            self.assertFalse(out.exists())


if __name__ == "__main__":
    unittest.main()
