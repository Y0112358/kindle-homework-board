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
DAILY_PLAN = "鋼琴課\n晚上英文課"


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


def _renderer(left_margin: int = rb.DEFAULT_LEFT_MARGIN, agenda_style=None) -> rb.BoardRenderer:
    return rb.BoardRenderer(left_margin=left_margin, agenda_style=agenda_style)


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
    def test_before_2230_shows_today(self):
        monday = date(2026, 12, 21)
        self.assertEqual(monday.isoweekday(), 1)
        self.assertEqual(rb.select_schedule(monday, time(8, 0)), (1, "今日行程"))
        self.assertEqual(rb.select_schedule(monday, time(15, 59)), (1, "今日行程"))
        self.assertEqual(rb.select_schedule(monday, time(20, 59)), (1, "今日行程"))
        self.assertEqual(rb.select_schedule(monday, time(21, 0)), (1, "今日行程"))
        self.assertEqual(rb.select_schedule(monday, time(22, 29)), (1, "今日行程"))

    def test_at_or_after_2230_shows_tomorrow(self):
        monday = date(2026, 12, 21)
        self.assertEqual(rb.select_schedule(monday, time(22, 30)), (2, "明日行程"))
        self.assertEqual(rb.select_schedule(monday, time(22, 31)), (2, "明日行程"))
        # 接受 datetime 物件
        self.assertEqual(rb.select_schedule(monday, datetime(2026, 12, 21, 22, 30)), (2, "明日行程"))
        # 週四 22:30（含）顯示週五、22:29 仍為週四
        self.assertEqual(rb.select_schedule(date(2026, 12, 24), time(22, 29)), (4, "今日行程"))
        self.assertEqual(rb.select_schedule(date(2026, 12, 24), time(22, 30)), (5, "明日行程"))

    def test_weekend_included_and_sunday_night_shows_next_monday(self):
        friday = date(2026, 12, 25)
        saturday = date(2026, 12, 26)
        sunday = date(2026, 12, 27)
        self.assertEqual(friday.isoweekday(), 5)
        self.assertEqual(saturday.isoweekday(), 6)
        self.assertEqual(sunday.isoweekday(), 7)
        # 週五 22:30（含）起顯示週六（明日行程）
        self.assertEqual(rb.select_schedule(friday, time(22, 29)), (5, "今日行程"))
        self.assertEqual(rb.select_schedule(friday, time(22, 30)), (6, "明日行程"))
        # 週六：白天週六，22:30 起顯示週日
        self.assertEqual(rb.select_schedule(saturday, time(9, 0)), (6, "今日行程"))
        self.assertEqual(rb.select_schedule(saturday, time(22, 30)), (7, "明日行程"))
        # 週日：白天週日，22:30 起顯示下週一
        self.assertEqual(rb.select_schedule(sunday, time(22, 29)), (7, "今日行程"))
        self.assertEqual(rb.select_schedule(sunday, time(22, 30)), (1, "下週一行程"))

    def test_parse_schedule_fixture(self):
        days = rb.parse_schedule_csv(SCHEDULE_CSV.read_text(encoding="utf-8"))
        self.assertEqual(sorted(days), [1, 2, 3, 4, 5, 6, 7])
        self.assertEqual(days[1].items, "運動服、水壺、直笛")
        self.assertEqual(days[2].items, "美勞用具(色紙, 膠水)、直笛")
        self.assertEqual(days[3].items, "")
        self.assertEqual(rb.split_daily_plan(days[1].periods), ["鋼琴課", "晚上英文課"])
        self.assertEqual(rb.split_daily_plan(days[2].periods), ["吉他課", "數學家教"])
        self.assertEqual(rb.split_daily_plan(days[3].periods), ["下午公園玩"])
        self.assertEqual(rb.split_daily_plan(days[7].periods), ["教會"])

    def test_split_daily_plan_handles_blank_lines_and_crlf(self):
        raw = "  鋼琴課  \r\n\r\n  晚上　英文課 \n   \n"
        self.assertEqual(rb.split_daily_plan(raw), ["鋼琴課", "晚上 英文課"])
        self.assertEqual(rb.split_daily_plan(""), [])
        self.assertEqual(rb.split_daily_plan(None), [])

    def test_split_periods_legacy_helper(self):
        self.assertEqual(rb.split_periods("國語／數學 / / 英語"), ["國語", "數學", "英語"])
        self.assertEqual(len(rb.split_periods("/".join(f"科目{i}" for i in range(1, 12)))), 7)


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

    def test_before_2230_shows_today_white_badge(self):
        w = self.renderer._build_weather_context(self.weather, datetime(2026, 12, 21, 22, 29, tzinfo=TZ))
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

    def test_at_2230_shows_tomorrow_black_badge(self):
        at_2230 = self.renderer._build_weather_context(self.weather, datetime(2026, 12, 21, 22, 30, tzinfo=TZ))
        self.assertEqual(at_2230["label"], "明日")
        self.assertTrue(at_2230["night"])
        self.assertEqual(at_2230["icon"], "clear")
        self.assertEqual(at_2230["desc"], "晴朗")
        self.assertEqual(at_2230["temp_text"], "17°–26°C")
        self.assertEqual(at_2230["pop_text"], "10%")
        self.assertEqual(at_2230["advice_text"], "降雨機率低")
        self.assertFalse(at_2230["advice_emphasis"])
        self.assertTrue(at_2230["show_advice"])

    def test_low_temperature_shows_warm_advice(self):
        # 2026-12-22 22:30（>=22:30）→ 明日 12-23（overcast, pop 20, tmin 15）→ 注意保暖外套
        w = self.renderer._build_weather_context(self.weather, datetime(2026, 12, 22, 22, 30, tzinfo=TZ))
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
        self.assertEqual(w["feels_font"], 22)
        self.assertEqual(w["pop_label_font"], 15)
        self.assertEqual(w["pop_font"], 28)
        self.assertEqual(w["advice_font"], 20)
        self.assertEqual((w["desc_y"], w["temp_y"], w["feels_y"]), (162, 218, 246))
        self.assertEqual((w["pop_label_y"], w["pop_value_y"]), (12, 38))
        # 與其他元素不重疊：降雨數值底部仍在左欄分隔線 y=344 之上
        self.assertLess(w["rain_y"] + w["pop_value_y"] + 6, rb.LEFT_DIVIDER_Y)
        # 日期標題移到左欄上方，氣象區整體位於日期下方
        self.assertGreater(w["badge_y"], 76)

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
        svg = self.renderer.build_svg([], None, "今日行程", now, weather=self.weather, schedule_weekday=1)
        for text in ("新北市新莊區", ">今日<", "陣雨", "16°–24°C", "體感 15°–23°C", "最高降雨機率", "70%", "建議攜帶雨具"):
            self.assertIn(text, svg)
        svg_missing = self.renderer.build_svg([], None, "今日行程", now, weather=None, schedule_weekday=1)
        self.assertIn("尚無天氣資料", svg_missing)
        self.assertIn("--%", svg_missing)
        self.assertNotIn("建議攜帶雨具", svg_missing)

    def test_svg_switches_badge_and_icon_at_2230(self):
        svg_pm = self.renderer.build_svg(
            [], None, "明日行程", datetime(2026, 12, 21, 22, 30, tzinfo=TZ),
            weather=self.weather, schedule_weekday=2,
        )
        self.assertIn(">明日<", svg_pm)
        self.assertIn("晴朗", svg_pm)
        self.assertIn("降雨機率低", svg_pm)
        # 明日徽章為黑底白字：badge rect fill="#000000"
        self.assertIn(f'x="{self.renderer.lr - 64}" y="104" width="64" height="24" rx="4" fill="#000000"', svg_pm)


class SchedulePanelTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = _renderer(20)

    def test_daily_plan_lines_render_with_square_markers(self):
        day = rb.ScheduleDay(1, "鋼琴課\n晚上英文課", "運動服、水壺")
        ctx = self.renderer._build_schedule_context(day, "今日行程", 1)
        agenda = ctx["agenda"]
        self.assertTrue(agenda["has_items"])
        self.assertEqual(agenda["font"], 36)  # 寬右欄、項目少 → 最大字級
        self.assertEqual(
            [[line["text"] for line in row["lines"]] for row in agenda["rows"]],
            [["鋼琴課"], ["晚上英文課"]],
        )
        line_h = max(18, rb._round(36 * 1.22))  # 預設 loose-dashed
        gap = max(4, rb._round(36 * 0.40))
        b0 = agenda["rows"][0]["lines"][0]["baseline"]
        b1 = agenda["rows"][1]["lines"][0]["baseline"]
        self.assertEqual(b1 - b0, line_h + gap)
        self.assertTrue(agenda["dashed"])
        self.assertIsNotNone(agenda["rows"][0]["separator_y"])
        self.assertIsNone(agenda["rows"][1]["separator_y"])
        self.assertEqual(ctx["badge_text"], "週一")
        # 右欄起點 rx=434（margin 20）：每項前有小方框，文字接在方框右側
        self.assertEqual(agenda["marker_x"], 434)
        self.assertEqual(agenda["marker_size"], 23)  # round(36 * 0.64)
        self.assertEqual(agenda["marker_gap"], 11)   # round(36 * 0.30)
        self.assertEqual(agenda["text_x"], 434 + 23 + 11)
        self.assertNotIn("bullet_cx", agenda)
        self.assertTrue(all(not row["done"] for row in agenda["rows"]))
        self.assertTrue(all(line["x"] == agenda["text_x"] for row in agenda["rows"] for line in row["lines"]))

        svg = self.renderer.build_svg(
            [], day, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1
        )
        self.assertIn(">鋼琴課<", svg)
        self.assertIn(">晚上英文課<", svg)
        # 舊的空心圓項目符號已移除；改畫兩個未完成小方框
        self.assertNotIn('<circle cx="444"', svg)
        self.assertEqual(svg.count('width="23" height="23"'), 2)
        # 不再有節次數字徽章（#E8E8E8 底色）
        self.assertNotIn("#E8E8E8", svg)

    def test_completed_agenda_items_are_gray_and_marker_stripped(self):
        parsed = rb.parse_agenda_items("✓ 09:00 liberead\n09:00 未完成\n[完成] 13:30 鋼琴課")
        self.assertEqual(
            [(i.text, i.done) for i in parsed],
            [("09:00 liberead", True), ("09:00 未完成", False), ("13:30 鋼琴課", True)],
        )
        day = rb.ScheduleDay(1, "✓ 09:00 liberead\n09:00 未完成\n✓ 13:30 鋼琴課", "")
        ctx = self.renderer._build_schedule_context(day, "今日行程", 1)
        agenda = ctx["agenda"]
        self.assertEqual([row["done"] for row in agenda["rows"]], [True, False, True])
        self.assertEqual(
            [row["fill"] for row in agenda["rows"]],
            [rb.AGENDA_DONE_FILL, rb.AGENDA_UNDONE_FILL, rb.AGENDA_DONE_FILL],
        )
        self.assertEqual(
            [row["marker_color"] for row in agenda["rows"]],
            [rb.AGENDA_DONE_FILL, rb.AGENDA_UNDONE_FILL, rb.AGENDA_DONE_FILL],
        )
        self.assertEqual(
            [[line["text"] for line in row["lines"]] for row in agenda["rows"]],
            [["09:00 liberead"], ["09:00 未完成"], ["13:30 鋼琴課"]],
        )
        svg = self.renderer.build_svg(
            [], day, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1
        )
        self.assertNotIn("✓", svg)
        self.assertIn('fill="#777777">09:00 liberead<', svg)
        self.assertIn('fill="#000000">09:00 未完成<', svg)
        self.assertIn('fill="#777777">13:30 鋼琴課<', svg)
        # 已完成列的小方框為灰色並帶勾、未完成為黑色空心
        self.assertIn('stroke="#777777" stroke-width="2.3"', svg)
        self.assertIn('stroke="#000000" stroke-width="2.3"', svg)
        self.assertIn(f'd="{agenda["marker_check_path"]}"', svg)

    def test_agenda_fits_and_overflow(self):
        for n in range(1, 8):
            plan = "\n".join(f"行程 {i}" for i in range(1, n + 1))
            ctx = self.renderer._build_schedule_context(rb.ScheduleDay(1, plan, ""), "今日行程", 1)
            agenda = ctx["agenda"]
            self.assertGreaterEqual(agenda["font"], rb.AGENDA_MIN_FONT, f"n={n}")
            self.assertLessEqual(agenda["font"], rb.AGENDA_MAX_FONT, f"n={n}")
            self.assertEqual(len(agenda["rows"]), n, f"n={n}")
            self.assertFalse(any(r["overflow"] for r in agenda["rows"]), f"n={n}")
            self.assertEqual([[l["text"] for l in r["lines"]] for r in agenda["rows"]],
                             [[f"行程 {i}"] for i in range(1, n + 1)])
            last = agenda["rows"][-1]["lines"][-1]["baseline"]
            self.assertLess(last + 4, rb.RIGHT_AGENDA_BOTTOM + 2, f"n={n}")

        # 10 筆短行程仍可縮字完整放入，不再固定 6 筆就收合
        plan10 = "\n".join(f"行程 {i}" for i in range(1, 11))
        ctx10 = self.renderer._build_schedule_context(rb.ScheduleDay(1, plan10, ""), "今日行程", 1)
        agenda10 = ctx10["agenda"]
        self.assertEqual(len(agenda10["rows"]), 10)
        self.assertFalse(any(r["overflow"] for r in agenda10["rows"]))
        self.assertEqual([[l["text"] for l in r["lines"]] for r in agenda10["rows"]],
                         [[f"行程 {i}"] for i in range(1, 11)])
        last10 = agenda10["rows"][-1]["lines"][-1]["baseline"]
        self.assertLess(last10 + 4, rb.RIGHT_AGENDA_BOTTOM + 2)
        self.assertLess(last10 + 4, rb.ITEMS_BOX_TOP)

        # 30 筆：最小字級仍放不完時，塞滿可用高度後才顯示精確的溢位提示
        plan30 = "\n".join(f"行程 {i}" for i in range(1, 31))
        agenda30 = self.renderer._build_schedule_context(
            rb.ScheduleDay(1, plan30, ""), "今日行程", 1
        )["agenda"]
        self.assertEqual(agenda30["font"], rb.AGENDA_MIN_FONT)
        self.assertEqual(len(agenda30["rows"]), 16)
        self.assertEqual([r["overflow"] for r in agenda30["rows"]], [False] * 15 + [True])
        self.assertEqual([[l["text"] for l in r["lines"]] for r in agenda30["rows"][:-1]],
                         [[f"行程 {i}"] for i in range(1, 16)])
        self.assertEqual([l["text"] for l in agenda30["rows"][-1]["lines"]], ["...尚有 15 項"])
        self.assertEqual(agenda30["rows"][-1]["fill"], "#555555")
        last30 = agenda30["rows"][-1]["lines"][-1]["baseline"]
        self.assertLess(last30 + 4, rb.RIGHT_AGENDA_BOTTOM + 2)
        svg = self.renderer.build_svg(
            [], rb.ScheduleDay(1, plan30, ""), "今日行程",
            datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1,
        )
        self.assertIn("...尚有 15 項", svg)

    def test_agenda_dynamic_fit_shows_all_eight_items_without_wasted_space(self):
        # 實際 8 項週一行程（含長標題）：全部顯示、不提早出現溢位提示，且填滿大部分高度
        lines = [
            "09:00 liberead",
            "10:00 每次2個影片/單字50個",
            "13:30 鋼琴課",
            "15:00 貓貓班(作業小考思考題紙本)",
            "17:00 練吉他",
            "18:00 outschool 課",
            "20:00 歷史/地理/公民 課本習作/自修/影片",
            "20:00 社會課導師課作業",
        ]
        ctx = self.renderer._build_schedule_context(
            rb.ScheduleDay(1, "\n".join(lines), ""), "今日行程", 1
        )
        agenda = ctx["agenda"]
        self.assertEqual(len(agenda["rows"]), 8)
        self.assertFalse(any(r["overflow"] for r in agenda["rows"]))
        self.assertGreaterEqual(agenda["font"], 28)
        last = agenda["rows"][-1]["lines"][-1]["baseline"]
        self.assertLess(last + 4, rb.RIGHT_AGENDA_BOTTOM + 2)
        self.assertLess(last + 4, rb.ITEMS_BOX_TOP)
        self.assertGreater(last, rb.RIGHT_AGENDA_TOP + (rb.RIGHT_AGENDA_BOTTOM - rb.RIGHT_AGENDA_TOP) * 0.7)
        svg = self.renderer.build_svg(
            [], rb.ScheduleDay(1, "\n".join(lines), ""), "今日行程",
            datetime(2026, 12, 28, 9, 0, tzinfo=TZ), schedule_weekday=1,
        )
        self.assertNotIn("...尚有", svg)

    def test_agenda_wraps_real_daypilot_style_long_lines(self):
        # 真實 DayPilot 週一 7 項（含長標題）：全部保留、最多折 2 行、不超出必帶物品框
        lines = [
            "09:00 liberead",
            "10:00 每次2個影片/單字50個",
            "13:30 鋼琴課",
            "15:00 貓貓班(作業小考思考題紙本)",
            "17:00 練吉他",
            "18:00 outschool 課",
            "20:00 歷史/地理/公民 課本習作/自修/影片",
        ]
        plan = "\n".join(lines)
        ctx = self.renderer._build_schedule_context(rb.ScheduleDay(1, plan, ""), "今日行程", 1)
        agenda = ctx["agenda"]
        self.assertEqual(len(agenda["rows"]), 7)
        self.assertGreaterEqual(agenda["font"], 28)  # 右欄寬，仍可用大字
        font = self.renderer._font("medium", agenda["font"])
        text_x = agenda["text_x"]
        for orig, row in zip(lines, agenda["rows"]):
            self.assertLessEqual(len(row["lines"]), 2)
            indent = font.getlength(orig[:orig.index(" ") + 1])
            self.assertEqual(row["lines"][0]["x"], text_x)
            if len(row["lines"]) > 1:
                self.assertAlmostEqual(row["lines"][1]["x"], text_x + indent, places=3)
            joined = ""
            for line in row["lines"]:
                self.assertLessEqual(line["x"] + font.getlength(line["text"]), self.renderer.rr - 4 + 0.01)
                self.assertFalse(line["text"].endswith("…"))
                joined += line["text"]
            self.assertEqual(joined.replace(" ", ""), orig.replace(" ", ""))
        last = agenda["rows"][-1]["lines"][-1]["baseline"]
        self.assertLess(last + 4, rb.ITEMS_BOX_TOP)

    def test_timed_item_wrapped_second_line_aligns_after_time(self):
        day = rb.ScheduleDay(1, "12:00 貓貓班(作業小考思考題紙本)", "")
        ctx = self.renderer._build_schedule_context(day, "今日行程", 1)
        agenda = ctx["agenda"]
        row = agenda["rows"][0]
        self.assertEqual(len(row["lines"]), 2)
        font = self.renderer._font("medium", agenda["font"])
        indent = font.getlength("12:00 ")
        first, second = row["lines"]
        self.assertEqual(first["x"], agenda["text_x"])
        self.assertTrue(first["text"].startswith("12:00 "))
        self.assertFalse(second["text"].startswith("12:00"))
        self.assertAlmostEqual(second["x"], agenda["text_x"] + indent, places=3)
        max_w = self.renderer.rr - 4 - agenda["text_x"]
        self.assertLessEqual(font.getlength(first["text"]), max_w + 0.01)
        self.assertLessEqual(second["x"] + font.getlength(second["text"]), self.renderer.rr - 4 + 0.01)
        svg = self.renderer.build_svg(
            [], day, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1
        )
        self.assertIn(f'x="{second["x"]}"', svg)

    def test_long_activity_truncated_when_even_min_font_overflow_wraps(self):
        long_item = "非常非常非常長的行程名稱" * 4
        ctx = self.renderer._build_schedule_context(rb.ScheduleDay(1, long_item, ""), "今日行程", 1)
        lines = [line["text"] for line in ctx["agenda"]["rows"][0]["lines"]]
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[-1].endswith("…"))
        font = self.renderer._font("medium", ctx["agenda"]["font"])
        for line in ctx["agenda"]["rows"][0]["lines"]:
            self.assertLessEqual(line["x"] + font.getlength(line["text"]), self.renderer.rx + self.renderer.rw - 4 + 0.01)

    def test_empty_agenda_shows_placeholder(self):
        day = rb.ScheduleDay(1, "", "")
        ctx = self.renderer._build_schedule_context(day, "今日行程", 1)
        self.assertFalse(ctx["agenda"]["has_items"])
        self.assertEqual(ctx["agenda"]["rows"], [])
        svg = self.renderer.build_svg(
            [], day, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1
        )
        self.assertIn("無行程安排", svg)
        self.assertNotIn("尚無課表資料", svg)
        self.assertFalse(self.renderer._build_schedule_context(None, "今日行程", 1)["agenda"]["has_items"])

    def test_right_title_and_badge_x_follow_title_width(self):
        day = rb.ScheduleDay(1, "鋼琴課", "")
        title_font = self.renderer._font("bold", rb.SCHED_TITLE_FONT)
        for title in ("今日行程", "明日行程", "下週一行程"):
            ctx = self.renderer._build_schedule_context(day, title, 1)
            title_end = self.renderer.rx + title_font.getlength(title)
            self.assertGreaterEqual(ctx["right_badge_x"], title_end + 10)
            self.assertLessEqual(ctx["right_badge_x"] + 56, self.renderer.rr)
            self.assertEqual(ctx["badge_text"], "週一")
            self.assertEqual(ctx["left_title"], "待辦事項")
        ctx_today = self.renderer._build_schedule_context(day, "今日行程", 1)
        ctx_next = self.renderer._build_schedule_context(day, "下週一行程", 1)
        self.assertGreater(ctx_next["right_badge_x"], ctx_today["right_badge_x"])
        # 右欄標題字型 34px（原 30 放大 2 級）、rx=434（margin 20）：434 + 4*34 + 12 = 582
        self.assertEqual(ctx_today["right_badge_x"], 582)
        svg = self.renderer.build_svg(
            [], day, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1
        )
        self.assertIn('x="44" y="380" font-size="30" class="bold" fill="#000000">待辦事項<', svg)
        self.assertIn('x="434" y="64" font-size="34" class="bold" fill="#000000">今日行程<', svg)
        self.assertIn('x="582" y="42" width="56" height="28" rx="6" fill="#000000"', svg)

    def test_weekday_badge_supports_saturday_and_sunday(self):
        ctx6 = self.renderer._build_schedule_context(rb.ScheduleDay(6, "家族活動", ""), "今日行程", 6)
        self.assertEqual(ctx6["badge_text"], "週六")
        ctx7 = self.renderer._build_schedule_context(rb.ScheduleDay(7, "教會", ""), "今日行程", 7)
        self.assertEqual(ctx7["badge_text"], "週日")

    def test_items_box_filled_and_empty_states(self):
        filled = self.renderer._build_schedule_context(
            rb.ScheduleDay(1, "鋼琴課", "運動服、水壺、直笛"), "今日行程", 1
        )
        box = filled["items_box"]
        self.assertTrue(box["has_items"])
        self.assertEqual(box["lines"], ["運動服、水壺、直笛"])
        self.assertEqual(box["line_ys"], [665])
        self.assertEqual(box["label_y"], 636)
        self.assertEqual(box["empty_y"], 661)
        # 必帶物品框：高度 77（80%）、y 615–692，移到左欄最底下（margin 20：lx=44、lw=336）
        self.assertEqual((box["box_x"], box["box_y"], box["box_w"], box["box_h"]), (44, 615, 336, 77))
        self.assertEqual(rb.ITEMS_BOX_H, 77)
        self.assertEqual(rb.ITEMS_BOX_SHIFT_DOWN, 23)
        self.assertLessEqual(rb.ITEMS_BOX_TOP + rb.ITEMS_BOX_H, rb.FOOTER_TOP - 20)
        self.assertLessEqual(rb.TASKS_BOTTOM, rb.ITEMS_BOX_TOP - 10)

        empty = self.renderer._build_schedule_context(rb.ScheduleDay(1, "鋼琴課", ""), "今日行程", 1)
        self.assertFalse(empty["items_box"]["has_items"])
        self.assertEqual(empty["items_box"]["lines"], [])

        svg_filled = self.renderer.build_svg([], rb.ScheduleDay(1, "鋼琴課", "運動服、水壺"), "今日行程",
                                             datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1)
        self.assertIn("必帶物品提醒", svg_filled)
        self.assertNotIn("無特別攜帶物品", svg_filled)
        svg_empty = self.renderer.build_svg([], rb.ScheduleDay(1, "鋼琴課", ""), "今日行程",
                                            datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1)
        self.assertIn("無特別攜帶物品", svg_empty)
        self.assertNotIn("必帶物品提醒", svg_empty)

    def test_long_items_wrap_to_at_most_two_lines(self):
        long_items = "運動服、水壺、直笛、美勞用具（色紙、膠水、剪刀）、跳繩、餐具、口罩、悠遊卡、健保卡、閱讀書"
        ctx = self.renderer._build_schedule_context(rb.ScheduleDay(1, "鋼琴課", long_items), "今日行程", 1)
        box = ctx["items_box"]
        self.assertTrue(box["has_items"])
        self.assertEqual(len(box["lines"]), 2)
        self.assertEqual(box["content_font"], rb.ITEMS_FONT_TWO_LINES)
        self.assertEqual(box["line_ys"], [662, 684])
        font = self.renderer._font("bold", box["content_font"])
        for line in box["lines"]:
            self.assertLessEqual(font.getlength(line), self.renderer.lw - 38 + 0.01)
        # 超過兩行容量時最後一行加省略號
        very_long = self.renderer._build_schedule_context(
            rb.ScheduleDay(1, "鋼琴課", long_items * 2), "今日行程", 1
        )["items_box"]
        self.assertEqual(len(very_long["lines"]), 2)
        self.assertTrue(very_long["lines"][-1].endswith("…"))

    def test_schedule_fonts_enlarged_one_level(self):
        ctx = self.renderer._build_schedule_context(rb.ScheduleDay(1, "鋼琴課", "運動服"), "今日行程", 1)
        self.assertEqual(ctx["title_font"], 34)       # 右欄標題再放大 2 級
        self.assertEqual(ctx["left_title_font"], 30)  # 左欄待辦事項維持 30
        self.assertEqual(ctx["badge_font"], 18)
        self.assertEqual(ctx["agenda"]["font"], 36)  # 單項行程在寬右欄用最大字級

    def test_schedule_progress_after_title_and_tasks_progress_removed(self):
        day = rb.ScheduleDay(1, "✓ 09:00 a\n09:00 b\n✓ 13:30 c\n09:00 d", "")
        ctx = self.renderer._build_schedule_context(day, "今日行程", 1)
        self.assertEqual((ctx["progress_done"], ctx["progress_total"]), (2, 4))
        self.assertEqual(ctx["progress_fill_w"], 80)  # 160 * 2/4
        self.assertEqual(ctx["progress_fill_rx"], 5.0)
        self.assertEqual((ctx["progress_text_y"], ctx["progress_bar_y"]), (50, 56))
        self.assertEqual((ctx["progress_bar_w"], ctx["progress_bar_h"]), (160, 10))

        # 待辦完成度不再顯示於左欄；右欄顯示行程完成度
        tasks = [
            _make_display("A", order=0),
            _make_display("B", order=1),
            _make_display("C", done=True, order=2),
        ]
        now = datetime(2026, 12, 21, 9, 0, tzinfo=TZ)
        svg = self.renderer.build_svg(tasks, day, "今日行程", now, schedule_weekday=1)
        self.assertIn("已完成 2 / 4", svg)
        self.assertNotIn("已完成 1 / 3", svg)
        self.assertIn('x="994" y="50" font-size="16" class="bold" fill="#222222" text-anchor="end">已完成 2 / 4<', svg)
        self.assertIn('x="834" y="56" width="160" height="10" rx="5" fill="#FFFFFF" stroke="#000000" stroke-width="2"', svg)
        self.assertIn('x="834" y="56" width="80" height="10" rx="5.0" fill="#000000"', svg)

        # 沒有行程時顯示 0 / 0、進度條不填色
        empty = self.renderer._build_schedule_context(rb.ScheduleDay(1, "", ""), "今日行程", 1)
        self.assertEqual((empty["progress_done"], empty["progress_total"]), (0, 0))
        self.assertEqual(empty["progress_fill_w"], 0)
        svg_empty = self.renderer.build_svg([], rb.ScheduleDay(1, "", ""), "今日行程", now, schedule_weekday=1)
        self.assertIn("已完成 0 / 0", svg_empty)
        box = ctx["items_box"]
        self.assertEqual((box["label_font"], box["content_font"], box["empty_font"]), (18, 26, 24))

    def test_missing_schedule_shows_placeholder(self):
        ctx = self.renderer._build_schedule_context(None, "今日行程", 1)
        self.assertFalse(ctx["agenda"]["has_items"])
        self.assertFalse(ctx["items_box"]["has_items"])
        svg = self.renderer.build_svg([], None, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1)
        self.assertIn("無行程安排", svg)

    def test_agenda_style_loose_and_dashed_options(self):
        self.assertEqual(rb.normalize_agenda_style(None), "loose-dashed")
        self.assertEqual(rb.normalize_agenda_style("loose"), "loose")
        self.assertEqual(rb.normalize_agenda_style("LOOSE-DASHED"), "loose-dashed")
        self.assertEqual(rb.normalize_agenda_style("current"), "current")
        with self.assertRaises(ValueError):
            rb.normalize_agenda_style("unknown")

        plan = "09:00 liberead\n09:00 鋼琴課\n09:00 yay"
        day = rb.ScheduleDay(1, plan, "")
        base = _renderer(20, "current")._build_schedule_context(day, "今日行程", 1)["agenda"]
        loose = _renderer(20, "loose")._build_schedule_context(day, "今日行程", 1)["agenda"]
        dashed_r = _renderer(20, "loose-dashed")
        dashed = dashed_r._build_schedule_context(day, "今日行程", 1)["agenda"]
        self.assertEqual(base["font"], 36)
        self.assertEqual(loose["font"], 36)
        self.assertEqual(dashed["font"], 36)
        self.assertFalse(base["dashed"])
        self.assertFalse(loose["dashed"])
        self.assertTrue(dashed["dashed"])
        base_step = base["rows"][1]["lines"][0]["baseline"] - base["rows"][0]["lines"][0]["baseline"]
        loose_step = loose["rows"][1]["lines"][0]["baseline"] - loose["rows"][0]["lines"][0]["baseline"]
        self.assertGreater(loose_step, base_step)  # 放寬上下間距
        self.assertEqual(
            [r["lines"][0]["baseline"] for r in loose["rows"]],
            [r["lines"][0]["baseline"] for r in dashed["rows"]],
        )
        self.assertTrue(all(r["separator_y"] is None for r in base["rows"]))
        self.assertTrue(all(r["separator_y"] is None for r in loose["rows"]))
        self.assertIsNotNone(dashed["rows"][0]["separator_y"])
        self.assertIsNotNone(dashed["rows"][1]["separator_y"])
        self.assertIsNone(dashed["rows"][2]["separator_y"])  # 最後一項下方不畫線
        self.assertLess(
            dashed["rows"][0]["lines"][0]["baseline"],
            dashed["rows"][0]["separator_y"],
        )
        self.assertLess(
            dashed["rows"][0]["separator_y"],
            dashed["rows"][1]["lines"][0]["baseline"],
        )
        svg_loose = _renderer(20, "loose").build_svg(
            [], day, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1
        )
        svg_dashed = dashed_r.build_svg(
            [], day, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1
        )
        self.assertNotIn(rb.AGENDA_SEPARATOR_COLOR, svg_loose)
        self.assertEqual(svg_dashed.count('stroke="#AAAAAA" stroke-width="1.2" stroke-dasharray="4 4"'), 2)


class TaskPlanTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = _renderer(rb.DEFAULT_LEFT_MARGIN)

    def test_adaptive_row_heights(self):
        expected = {
            1: (56, 1, 0),
            3: (56, 3, 0),
            4: (52, 4, 0),
            5: (42, 5, 0),
            6: (35, 6, 0),
            7: (30, 7, 0),
            8: (26, 8, 0),
            9: (26, 7, 2),
            10: (26, 7, 3),
            25: (26, 7, 18),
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
        m56 = self.renderer.build_metrics(56)
        self.assertEqual((m56.task_font, m56.note_font), (26, 13))
        self.assertEqual(m56.checkbox_size, 22)
        self.assertEqual(m56.sep_y, 48)
        self.assertEqual(m56.task_x, 32)  # 無科目膠囊，文字緊接列首符號
        self.assertEqual(m56.check_path, "M5,28 L10,33 L17,24")

        m48 = self.renderer.build_metrics(48)
        self.assertEqual((m48.task_font, m48.note_font), (26, 13))
        self.assertEqual(m48.sep_y, 40)
        self.assertEqual(m48.task_x, 32)

        m43 = self.renderer.build_metrics(43)
        self.assertEqual((m43.task_font, m43.note_font), (23, 12))
        self.assertEqual((m43.checkbox_size, m43.task_x), (20, 29))

        m38 = self.renderer.build_metrics(38)
        self.assertEqual((m38.task_font, m38.note_font), (21, 12))
        self.assertEqual((m38.checkbox_size, m38.task_x), (17, 25))

        m34 = self.renderer.build_metrics(34)
        self.assertEqual((m34.task_font, m34.note_font), (18, 12))
        self.assertEqual((m34.checkbox_size, m34.task_x), (16, 24))

        m32 = self.renderer.build_metrics(32)
        self.assertEqual((m32.task_font, m32.note_font), (18, 12))
        self.assertEqual((m32.checkbox_size, m32.task_x), (16, 24))
        self.assertEqual(m32.sep_y, 26)

        # 字型、符號與文字起點只會隨列高縮小／靠左，不會放大或右移
        for prev, cur in ((m56, m43), (m43, m38), (m38, m34), (m34, m32)):
            self.assertLessEqual(cur.task_font, prev.task_font)
            self.assertLessEqual(cur.note_font, prev.note_font)
            self.assertLessEqual(cur.checkbox_size, prev.checkbox_size)
            self.assertLessEqual(cur.task_x, prev.task_x)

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
                self.assertEqual(plan.overflow_y, rb.TASKS_TOP + rb.VISIBLE_ROWS_MANY * rb.ROW_H_MANY)
                self.assertLessEqual(plan.overflow_y + plan.metrics.row_h, rb.TASKS_BOTTOM)

    def test_fixture_11_tasks_show_7_plus_overflow_row(self):
        display = rb.select_tasks(rb.parse_tasks_csv(TASKS_CSV.read_text(encoding="utf-8")), date(2026, 12, 21))
        self.assertEqual(len(display), 11)
        plan = self.renderer.plan_tasks(display)
        self.assertEqual(plan.metrics.row_h, 26)
        self.assertEqual(len(plan.layouts), 7)
        self.assertEqual(plan.hidden_count, 4)
        self.assertEqual(plan.overflow_y, rb.TASKS_TOP + rb.VISIBLE_ROWS_MANY * rb.ROW_H_MANY)
        self.assertEqual(plan.overflow_text, "...尚有 4 項未顯示")
        self.assertLessEqual(plan.overflow_y + plan.metrics.row_h, rb.TASKS_BOTTOM)

    def test_long_task_title_truncated_with_ellipsis(self):
        tasks = [_make_display("國語第 8 課生字造詞" * 12, category="國語")]
        plan = self.renderer.plan_tasks(tasks)
        layout = plan.layouts[0]
        self.assertTrue(layout.text.endswith("…"))
        font = self.renderer._font("bold", plan.metrics.task_font)
        max_w = self.renderer.lw - plan.metrics.task_x - 4
        self.assertLessEqual(font.getlength(layout.text), max_w + 0.01)

    def test_overdue_and_done_rows_formatting(self):
        tasks = [
            _make_display("Unit 4 單字訂正", category="英語", overdue=True, order=0),
            _make_display("第三課生字", category="國語", note="約 20 min", order=1),
            _make_display("帶吉他出門", category="音樂", note="已完成", done=True, order=2),
        ]
        plan = self.renderer.plan_tasks(tasks)
        overdue, normal, done = plan.layouts
        # 逾期以列首實心圓點表示，不再有「逾期」膠囊、[科目] 前綴或科目膠囊
        self.assertEqual(overdue.text, "Unit 4 單字訂正")
        self.assertFalse(normal.text.startswith("["))
        self.assertEqual(normal.note, "約 20 min")
        self.assertEqual(done.note, "已完成")

        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        svg = self.renderer.build_svg(tasks, None, "今日行程", now, schedule_weekday=1)
        self.assertIn(">Unit 4 單字訂正<", svg)
        # 科目不再以任何形式畫在看板上
        for category in ("英語", "國語", "音樂"):
            self.assertNotIn(f">{category}<", svg)
        # 圖例已精簡為「待辦」「完成」，列上與圖例都不再出現「逾期」
        self.assertNotIn(">逾期<", svg)
        self.assertNotIn('text-anchor="middle">逾期<', svg)
        self.assertIn('text-decoration="line-through"', svg)
        # 待辦完成度已移除（左欄不再顯示 已完成 1 / 3）；右欄無行程顯示行程完成度 0 / 0
        self.assertNotIn("已完成 1 / 3", svg)
        self.assertIn("已完成 0 / 0", svg)
        # 右欄標題（34 Bold）與左欄標題（30 Bold）；不再顯示「尚有 N 項未完成」副標題
        self.assertIn('x="446" y="64" font-size="34" class="bold" fill="#000000">今日行程<', svg)
        self.assertIn('x="64" y="380" font-size="30" class="bold" fill="#000000">待辦事項<', svg)
        self.assertNotIn("項未完成", svg)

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
        svg = self.renderer.build_svg(tasks, None, "今日行程", now, schedule_weekday=1)
        # 逾期列首為實心黑圓點（僅任務列 1 次；圖例已無逾期）
        self.assertEqual(svg.count('fill="#000000" stroke="#000000"'), 1)
        # 不再有「逾期」文字膠囊，也不顯示科目
        self.assertNotIn(">逾期<", svg)
        self.assertNotIn(">英語<", svg)
        self.assertNotIn('text-anchor="middle">逾期<', svg)
        # 例行空心愛心：1 個任務列（圖例已無例行）
        self.assertEqual(svg.count(rb.HEART_PATH), 1)
        # 一般待辦列首為空心小圓點
        self.assertEqual(svg.count('fill="#FFFFFF" stroke="#000000" stroke-width="2.8"'), 1)
        # 已完成的灰底白勾小圓點仍存在（任務列 + 圖例）
        self.assertIn('fill="#555555" stroke="#555555"', svg)

    def test_long_note_truncated_and_right_aligned(self):
        tasks = [_make_display("任務", note="備註" * 60)]
        plan = self.renderer.plan_tasks(tasks)
        layout = plan.layouts[0]
        note_font = self.renderer._font("medium", plan.metrics.note_font)
        self.assertTrue(layout.note.endswith("…"))
        self.assertLessEqual(note_font.getlength(layout.note), self.renderer.rw * 0.35 + 0.01)

    def test_category_not_rendered(self):
        tasks = [
            _make_display("任務", category="自然與生活科技"),
            _make_display("預設類別", order=1),
        ]
        plan = self.renderer.plan_tasks(tasks)
        self.assertEqual([l.text for l in plan.layouts], ["任務", "預設類別"])
        svg = self.renderer.build_svg(
            tasks, None, "今日行程", datetime(2026, 12, 21, 15, 59, tzinfo=TZ), schedule_weekday=1
        )
        for category in ("自然與生活科技", "其他"):
            self.assertNotIn(category, svg)
        # 任務文字緊接列首符號，不再預留 80px 科目膠囊欄位
        self.assertEqual(plan.metrics.task_x, 32)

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
        self.assertEqual(ctx["progress_fill_rx"], 5.0)
        self.assertTrue(ctx["has_tasks"])
        self.assertFalse(ctx["overflow"]["show"])

        empty_ctx = self.renderer._build_tasks_context([])
        self.assertEqual((empty_ctx["total"], empty_ctx["progress_fill_w"]), (0, 0))
        self.assertFalse(empty_ctx["has_tasks"])
        svg = self.renderer.build_svg([], None, "今日行程", datetime(2026, 12, 21, 9, 0, tzinfo=TZ), schedule_weekday=1)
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
        svg = self.renderer.build_svg([], None, "今日行程", now, status=_sample_status(), schedule_weekday=1)
        self.assertIn("Sync: 12/25 11:31", svg)
        self.assertIn(">88%<", svg)
        self.assertIn("Open-Meteo · Google Sheets", svg)
        svg_unknown = self.renderer.build_svg([], None, "今日行程", now, status=None, schedule_weekday=1)
        self.assertIn("Sync: --/-- --:--", svg_unknown)
        self.assertIn(">--%<", svg_unknown)

    def test_footer_legend_before_sync(self):
        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        svg = self.renderer.build_svg([], None, "今日行程", now, status=_sample_status(), schedule_weekday=1)
        footer_ctx = self.renderer._build_footer_context(_sample_status())
        legend = footer_ctx["legend"]
        self.assertTrue(legend["show"])
        self.assertEqual([e["kind"] for e in legend["entries"]], ["todo", "done"])
        self.assertEqual([e["label"] for e in legend["entries"]], ["待辦", "完成"])
        # 圖例在 Sync 文字前方，且不與左側資料來源重疊
        self.assertLess(legend["right"], legend["sync_start"])
        source_font = self.renderer._font("regular", rb.FOOTER_SOURCE_FONT)
        source_end = self.renderer.lx + source_font.getlength(rb.FOOTER_SOURCE_TEXT)
        self.assertGreater(legend["left"], source_end + 10)
        xs = [e["symbol_x"] for e in legend["entries"]]
        self.assertEqual(xs, sorted(xs))
        for text in ("待辦", "完成", "Sync: 12/25 11:31", "88%"):
            self.assertIn(text, svg)
        self.assertNotIn(">逾期<", svg)
        self.assertNotIn(">例行<", svg)
        # 文件順序：圖例在 Sync 之前
        self.assertLess(svg.index(">待辦<"), svg.index("Sync: 12/25 11:31"))
        self.assertLess(svg.index(">完成<"), svg.index("Sync: 12/25 11:31"))
        self.assertEqual((legend["text_y"], legend["symbol_y"]), (741, 730))
        self.assertAlmostEqual(legend["todo_r"], 4.4, places=1)
        self.assertAlmostEqual(legend["done_r"], 5.5, places=1)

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
        # 2026-12-21 22:29（週一）與 22:30：同一份 CSVs，用來驗證 22:30（含）切換
        cls.now_before = datetime(2026, 12, 21, 22, 29, tzinfo=TZ)
        cls.now_after = datetime(2026, 12, 21, 22, 30, tzinfo=TZ)
        cls.img_before = rb.generate_board_image(
            cls.tasks_csv, cls.schedule_csv, now=cls.now_before,
            weather=cls.weather, status=cls.status, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        cls.img_after = rb.generate_board_image(
            cls.tasks_csv, cls.schedule_csv, now=cls.now_after,
            weather=cls.weather, status=cls.status, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )

    def test_landscape_output_is_1024x758_8bit_grayscale_without_alpha(self):
        img = self.img_before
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
        k = rb.rotate_for_kindle(self.img_before, 270)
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
        img40 = self.img_before
        self.assertEqual(img40.crop((0, 0, 40, 758)).getextrema(), (255, 255))

        img20 = rb.generate_board_image(
            self.tasks_csv, self.schedule_csv, now=self.now_before,
            weather=self.weather, status=self.status, left_margin=20,
        )
        self.assertEqual(img20.size, (1024, 758))
        self.assertEqual(img20.crop((0, 0, 20, 758)).getextrema(), (255, 255))
        self.assertNotEqual(img40.tobytes(), img20.tobytes())

    def test_smart_day_switch_at_2230_changes_only_left_column(self):
        img_am, img_pm = self.img_before, self.img_after
        self.assertNotEqual(img_am.tobytes(), img_pm.tobytes())
        diff = ImageChops.difference(img_am, img_pm)
        bbox = diff.getbbox()
        self.assertIsNotNone(bbox)
        # 22:30 切換：左欄上方（日期/氣象）、右欄（今日行程→明日行程、星期徽章、行程清單）與
        # 左欄底部必帶物品框會變；左欄待辦清單區域與底部狀態列完全相同
        self.assertLess(bbox[1], 344)  # 氣象/分隔線以上有變
        self.assertLessEqual(bbox[3], rb.ITEMS_BOX_TOP + rb.ITEMS_BOX_H)
        left_tasks = (0, rb.LEFT_DIVIDER_Y, self.geo40.split_x, rb.TASKS_BOTTOM + 1)
        self.assertEqual(img_am.crop(left_tasks).tobytes(), img_pm.crop(left_tasks).tobytes())
        left_items_box = (0, rb.ITEMS_BOX_TOP, self.geo40.split_x, rb.ITEMS_BOX_TOP + rb.ITEMS_BOX_H)
        self.assertNotEqual(img_am.crop(left_items_box).tobytes(), img_pm.crop(left_items_box).tobytes())
        footer = (0, rb.FOOTER_TOP, 1024, 758)
        self.assertEqual(img_am.crop(footer).tobytes(), img_pm.crop(footer).tobytes())
        right_col = (self.geo40.split_x, 0, 1024, rb.FOOTER_TOP)
        self.assertNotEqual(img_am.crop(right_col).tobytes(), img_pm.crop(right_col).tobytes())

        svg_pm = self.renderer40.build_svg(
            rb.select_tasks(rb.parse_tasks_csv(self.tasks_csv), date(2026, 12, 21)),
            rb.parse_schedule_csv(self.schedule_csv).get(2),
            "明日行程",
            self.now_after,
            weather=self.weather,
            status=self.status,
            schedule_weekday=2,
        )
        self.assertIn("明日行程", svg_pm)
        self.assertIn(">週二<", svg_pm)
        self.assertIn("吉他課", svg_pm)
        self.assertIn(">教會<", self.renderer40.build_svg(
            [], rb.parse_schedule_csv(self.schedule_csv).get(7), "今日行程",
            datetime(2026, 12, 27, 10, 0, tzinfo=TZ), schedule_weekday=7,
        ))

    def test_weekend_switch_friday_saturday_sunday_nights(self):
        days = rb.parse_schedule_csv(self.schedule_csv)
        # 週五 22:30 → 週六 明日行程
        wd, title = rb.select_schedule(date(2026, 12, 25), time(22, 30))
        self.assertEqual((wd, title), (6, "明日行程"))
        svg_fri = self.renderer40.build_svg(
            [], days.get(6), title, datetime(2026, 12, 25, 22, 30, tzinfo=TZ), schedule_weekday=wd
        )
        self.assertIn("明日行程", svg_fri)
        self.assertIn(">週六<", svg_fri)
        self.assertIn("家族活動、圖書館", svg_fri)
        # 週六 22:30 → 週日 明日行程
        self.assertEqual(rb.select_schedule(date(2026, 12, 26), time(22, 30)), (7, "明日行程"))
        # 週日 22:29 → 週日 今日行程；22:30 → 下週一 下週一行程
        self.assertEqual(rb.select_schedule(date(2026, 12, 27), time(22, 29)), (7, "今日行程"))
        wd_sun, title_sun = rb.select_schedule(date(2026, 12, 27), time(22, 30))
        self.assertEqual((wd_sun, title_sun), (1, "下週一行程"))
        svg_sun = self.renderer40.build_svg(
            [], days.get(1), title_sun, datetime(2026, 12, 27, 22, 30, tzinfo=TZ), schedule_weekday=wd_sun
        )
        self.assertIn("下週一行程", svg_sun)
        self.assertIn(">週一<", svg_sun)
        self.assertIn("鋼琴課", svg_sun)
        self.assertIn("晚上英文課", svg_sun)

    def test_status_only_changes_footer_region(self):
        img_unknown = rb.generate_board_image(
            self.tasks_csv, self.schedule_csv, now=self.now_before,
            weather=self.weather, status=None, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        diff = ImageChops.difference(self.img_before, img_unknown)
        bbox = diff.getbbox()
        self.assertIsNotNone(bbox)
        self.assertGreaterEqual(bbox[1], rb.FOOTER_TOP)
        self.assertLess(bbox[1], 758)
        # 主內容區（y < 712）完全相同
        self.assertEqual(
            self.img_before.crop((0, 0, 1024, rb.FOOTER_TOP)).tobytes(),
            img_unknown.crop((0, 0, 1024, rb.FOOTER_TOP)).tobytes(),
        )

    def test_render_is_deterministic_for_same_inputs(self):
        again = rb.generate_board_image(
            self.tasks_csv, self.schedule_csv, now=self.now_before,
            weather=self.weather, status=self.status, left_margin=rb.DEFAULT_LEFT_MARGIN,
        )
        self.assertEqual(self.img_before.tobytes(), again.tobytes())
        with tempfile.TemporaryDirectory() as tmp:
            rotated = rb.rotate_for_kindle(self.img_before, 270)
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
        # 空白任務與無行程時仍應有內容（提示文字）
        self.assertLess(img.crop((self.geo40.rx, 40, self.geo40.rr, rb.RIGHT_AGENDA_BOTTOM)).getextrema()[0], 200)
        self.assertLess(img.crop((self.geo40.lx, 272, self.geo40.lr, rb.ITEMS_BOX_TOP)).getextrema()[0], 200)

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
        self.assertEqual((len(plan.layouts), plan.hidden_count), (7, 18))
        self.assertIsNotNone(plan.overflow_y)
        self.assertLessEqual(plan.overflow_y + plan.metrics.row_h, rb.TASKS_BOTTOM)

        long_items = "運動服、水壺、直笛、美勞用具（色紙、膠水、剪刀）、跳繩、餐具、口罩、悠遊卡、健保卡、閱讀書"
        day = rb.ScheduleDay(1, DAILY_PLAN, long_items)
        img = rb.render_board_image(
            display, day, "今日行程", self.now_before, weather=self.weather, status=self.status,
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
            self.assertIn("今日行程", stdout)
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
