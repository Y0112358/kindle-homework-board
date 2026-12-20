"""renderer/render_board.py 的單元測試（使用標準庫 unittest，可直接以 pytest 執行）。

執行方式：
    python -m unittest discover -s renderer/tests -p "test_*.py" -v
"""

from __future__ import annotations

import contextlib
import hashlib
import io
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


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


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
        self.assertEqual(rb.select_schedule(monday, time(8, 0)), (1, "今日課表 (週一)"))
        self.assertEqual(rb.select_schedule(monday, time(15, 59)), (1, "今日課表 (週一)"))

    def test_weekday_at_or_after_16_shows_tomorrow(self):
        monday = date(2026, 12, 21)
        self.assertEqual(rb.select_schedule(monday, time(16, 0)), (2, "明日課表 (週二)"))
        self.assertEqual(rb.select_schedule(monday, time(16, 1)), (2, "明日課表 (週二)"))
        # 接受 datetime 物件
        self.assertEqual(rb.select_schedule(monday, datetime(2026, 12, 21, 16, 1)), (2, "明日課表 (週二)"))
        # 週四 16:00 後顯示週五
        self.assertEqual(rb.select_schedule(date(2026, 12, 24), time(18, 30)), (5, "明日課表 (週五)"))

    def test_friday_after_16_weekend_shows_next_monday(self):
        friday = date(2026, 12, 25)
        self.assertEqual(friday.isoweekday(), 5)
        self.assertEqual(rb.select_schedule(friday, time(15, 59)), (5, "今日課表 (週五)"))
        self.assertEqual(rb.select_schedule(friday, time(16, 5)), (1, "下週一課表"))

        saturday = date(2026, 12, 26)
        sunday = date(2026, 12, 27)
        self.assertEqual(saturday.isoweekday(), 6)
        self.assertEqual(sunday.isoweekday(), 7)
        self.assertEqual(rb.select_schedule(saturday, time(9, 0)), (1, "下週一課表"))
        self.assertEqual(rb.select_schedule(sunday, time(20, 0)), (1, "下週一課表"))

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


class TextWrappingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.renderer = rb.BoardRenderer()

    def test_long_chinese_text_wraps_to_at_most_two_lines_with_ellipsis(self):
        long_text = "國語第 8 課生字造詞" * 12
        lines = rb.wrap_text(
            long_text, self.renderer.f_task, rb.TEXT_WIDTH, rb.MAX_TASK_LINES, initial_prefix="[國語] "
        )
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[0].startswith("[國語] "))
        self.assertTrue(lines[-1].endswith("…"))
        for line in lines:
            self.assertLessEqual(self.renderer.f_task.getlength(line), rb.TEXT_WIDTH + 0.01)

    def test_explicit_newlines_are_preserved(self):
        lines = rb.wrap_text("第一行\n第二行", self.renderer.f_task, rb.TEXT_WIDTH, 3)
        self.assertEqual(lines, ["第一行", "第二行"])

    def test_more_than_two_explicit_lines_get_truncated(self):
        lines = rb.wrap_text("一\n二\n三\n四", self.renderer.f_task, rb.TEXT_WIDTH, 2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[1].startswith("二"))
        self.assertTrue(lines[1].endswith("…"))

    def test_long_ascii_token_is_split_by_character(self):
        lines = rb.wrap_text("A" * 200, self.renderer.f_task, rb.TEXT_WIDTH, 2)
        self.assertEqual(len(lines), 2)
        self.assertTrue(lines[-1].endswith("…"))
        for line in lines:
            self.assertLessEqual(self.renderer.f_task.getlength(line), rb.TEXT_WIDTH + 0.01)

    def test_prefix_is_not_split_across_lines(self):
        lines = rb.wrap_text(
            "測" * 100, self.renderer.f_task, rb.TEXT_WIDTH, 2, initial_prefix="[逾期] [自然] "
        )
        self.assertTrue(lines[0].startswith("[逾期] [自然] "))

    def test_truncate_to_width(self):
        long_note = "需簽名" * 60
        short = rb.truncate_to_width(long_note, self.renderer.f_note, rb.TEXT_WIDTH)
        self.assertTrue(short.endswith("…"))
        self.assertLessEqual(self.renderer.f_note.getlength(short), rb.TEXT_WIDTH + 0.01)
        self.assertEqual(rb.truncate_to_width("20min", self.renderer.f_note, rb.TEXT_WIDTH), "20min")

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


class RenderOutputTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tasks_csv = TASKS_CSV.read_text(encoding="utf-8")
        cls.schedule_csv = SCHEDULE_CSV.read_text(encoding="utf-8")
        cls.renderer = rb.BoardRenderer()

    def _render_fixture(self, now: datetime) -> Image.Image:
        return rb.generate_board_image(
            self.tasks_csv, self.schedule_csv, now=now, bold_font_path=self.renderer.bold_path,
            regular_font_path=self.renderer.regular_path,
        )

    def test_output_is_758x1024_8bit_grayscale_without_alpha(self):
        img = self._render_fixture(datetime(2026, 12, 21, 15, 59, tzinfo=TZ))
        self.assertEqual(img.size, (758, 1024))
        self.assertEqual(img.mode, "L")
        self.assertNotIn("transparency", img.info)

        with tempfile.TemporaryDirectory() as tmp:
            out = rb.save_png(img, Path(tmp) / "board.png")
            with Image.open(out) as saved:
                self.assertEqual(saved.format, "PNG")
                self.assertEqual(saved.mode, "L")
                self.assertEqual(saved.size, (758, 1024))
                self.assertNotIn("transparency", saved.info)

    def test_footer_region_is_pure_white_for_eips_overlay(self):
        img = self._render_fixture(datetime(2026, 12, 21, 15, 59, tzinfo=TZ))
        footer = img.crop((0, rb.FOOTER_TOP, rb.WIDTH, rb.HEIGHT))
        self.assertEqual(footer.getextrema(), (255, 255))

        header = img.crop((0, rb.HEADER_TOP, rb.WIDTH, rb.HEADER_BOTTOM))
        self.assertEqual(header.getextrema(), (0, 255))  # 黑底白字

        schedule = img.crop((0, rb.SCHEDULE_TOP, rb.WIDTH, rb.FOOTER_TOP))
        self.assertLess(schedule.getextrema()[0], 128)  # 課表區有黑色內容

    def test_top_margin_reserved_for_kindle_status_bar(self):
        # Kindle 原生狀態列會被 framework 重繪在畫面最上方：預留約 20px 黑色區域，
        # 與黑底 Header 連成一條，日期／已完成文字則排在 TOP_MARGIN 以下避免被壓到。
        self.assertEqual(rb.TOP_MARGIN, 20)
        self.assertEqual(rb.HEADER_TOP, 0)
        self.assertEqual(rb.HEADER_BOTTOM, rb.TOP_MARGIN + rb.HEADER_BAR_HEIGHT)
        self.assertEqual(rb.HEADER_TEXT_CENTER_Y, rb.TOP_MARGIN + rb.HEADER_BAR_HEIGHT // 2)
        self.assertEqual(rb.TASKS_TOP, rb.HEADER_BOTTOM)
        self.assertGreater(rb.TASKS_BOTTOM - rb.TASKS_TOP, 400)  # 任務區仍有合理高度

        img = self._render_fixture(datetime(2026, 12, 21, 15, 59, tzinfo=TZ))
        top = img.crop((0, 0, rb.WIDTH, rb.TOP_MARGIN))
        self.assertEqual(top.getextrema(), (0, 0))  # 黑色
        # 狀態列預留區內不能有文字（整列都是純黑）
        self.assertEqual(
            img.crop((0, rb.TOP_MARGIN - 1, rb.WIDTH, rb.TOP_MARGIN)).getextrema(), (0, 0)
        )
        # Header 底部（y=HEADER_BOTTOM-1）仍是黑底，之後進入白色任務區
        self.assertEqual(img.getpixel((5, rb.HEADER_BOTTOM - 1)), 0)
        self.assertEqual(img.getpixel((5, rb.HEADER_BOTTOM + 2)), 255)

    def test_task_typography_is_larger_for_eink_readability(self):
        # 2026-12 需求：待辦字型約 +20%、行高與項目間距加大
        self.assertGreaterEqual(rb.TASK_FONT_SIZE, 33)
        self.assertGreaterEqual(rb.NOTE_FONT_SIZE, 24)
        self.assertGreaterEqual(rb.TASK_LINE_H, 44)
        self.assertGreaterEqual(rb.NOTE_LINE_H, 30)
        self.assertGreaterEqual(rb.ITEM_GAP, 10)
        self.assertGreaterEqual(rb.CHECKBOX_SIZE, 30)
        self.assertGreaterEqual(self.renderer.f_task.size, 33)
        self.assertGreaterEqual(self.renderer.f_note.size, 24)
        self.assertEqual(rb.TASK_LINE_H, 46)
        self.assertEqual(rb.ITEM_GAP, 12)

    def test_render_is_deterministic_for_same_inputs(self):
        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        img1 = self._render_fixture(now)
        img2 = self._render_fixture(now)
        self.assertEqual(img1.tobytes(), img2.tobytes())

        with tempfile.TemporaryDirectory() as tmp:
            p1 = rb.save_png(img1, Path(tmp) / "a.png")
            p2 = rb.save_png(img2, Path(tmp) / "b.png")
            self.assertEqual(_sha256(p1), _sha256(p2))

    def test_schedule_switches_between_1559_and_1601(self):
        img_1559 = self._render_fixture(datetime(2026, 12, 21, 15, 59, tzinfo=TZ))
        img_1601 = self._render_fixture(datetime(2026, 12, 21, 16, 1, tzinfo=TZ))
        self.assertNotEqual(img_1559.tobytes(), img_1601.tobytes())

        # 同一份任務、同一天，15:59 與 16:01 的差異只應出現在課表區（標題與節次切換）
        diff = ImageChops.difference(img_1559, img_1601)
        bbox = diff.getbbox()
        self.assertIsNotNone(bbox)
        self.assertGreaterEqual(bbox[1], rb.SCHEDULE_TOP)
        self.assertLess(bbox[3], rb.FOOTER_TOP)

        self.assertEqual(
            rb.select_schedule(date(2026, 12, 21), time(15, 59)), (1, "今日課表 (週一)")
        )
        self.assertEqual(
            rb.select_schedule(date(2026, 12, 21), time(16, 1)), (2, "明日課表 (週二)")
        )

    def test_friday_1605_shows_same_schedule_block_as_sunday(self):
        empty_tasks = "id,date,category,task,note,done\n"
        fri = rb.generate_board_image(
            empty_tasks, self.schedule_csv, now=datetime(2026, 12, 25, 16, 5, tzinfo=TZ)
        )
        sun = rb.generate_board_image(
            empty_tasks, self.schedule_csv, now=datetime(2026, 12, 27, 10, 0, tzinfo=TZ)
        )
        self.assertEqual(
            rb.select_schedule(date(2026, 12, 25), time(16, 5)), (1, "下週一課表")
        )
        self.assertEqual(
            rb.select_schedule(date(2026, 12, 27), time(10, 0)), (1, "下週一課表")
        )
        # 兩者都顯示「下週一課表」與週一課表內容 → 課表區像素完全相同
        box = (0, rb.SCHEDULE_TOP, rb.WIDTH, rb.FOOTER_TOP)
        self.assertEqual(fri.crop(box).tobytes(), sun.crop(box).tobytes())

    def test_naive_datetime_is_treated_as_taipei_time(self):
        self.assertEqual(rb.normalize_now(datetime(2026, 12, 21, 15, 59)).tzinfo, TZ)
        utc = datetime(2026, 12, 21, 7, 59, tzinfo=timezone.utc)
        self.assertEqual(rb.normalize_now(utc), datetime(2026, 12, 21, 15, 59, tzinfo=TZ))

    def test_task_layout_fits_region_without_overlap(self):
        tasks = rb.select_tasks(rb.parse_tasks_csv(self.tasks_csv), date(2026, 12, 21))
        plan = self.renderer.plan_tasks(tasks)

        self.assertGreater(len(plan.layouts), 0)
        self.assertLessEqual(len(plan.layouts), rb.MAX_VISIBLE_TASKS)
        self.assertEqual(len(plan.layouts) + plan.hidden_count, len(tasks))

        top_limit = rb.TASKS_TOP + rb.TASKS_TOP_PAD
        bottom_limit = rb.TASKS_BOTTOM - rb.TASKS_BOTTOM_PAD
        prev_y1 = None
        for layout in plan.layouts:
            self.assertLessEqual(len(layout.lines), rb.MAX_TASK_LINES)
            self.assertGreaterEqual(len(layout.lines), 1)
            if prev_y1 is None:
                self.assertGreaterEqual(layout.y0, top_limit)
            else:
                self.assertGreaterEqual(layout.y0, prev_y1 + rb.ITEM_GAP)
            self.assertGreater(layout.y1, layout.y0)
            self.assertLessEqual(layout.y1, bottom_limit)
            expected_h = len(layout.lines) * rb.TASK_LINE_H
            if layout.note and not layout.note_inline:
                expected_h += rb.NOTE_LINE_H
            self.assertEqual(layout.y1 - layout.y0, expected_h)
            for line in layout.lines:
                self.assertLessEqual(self.renderer.f_task.getlength(line), rb.TEXT_WIDTH + 0.01)
            if layout.note:
                self.assertLessEqual(
                    self.renderer.f_note.getlength(layout.note), rb.TEXT_WIDTH + 0.01
                )
            if layout.note_inline:
                self.assertEqual(len(layout.lines), 1)
                self.assertLessEqual(
                    self.renderer.f_task.getlength(layout.lines[0])
                    + rb.NOTE_INLINE_GAP
                    + self.renderer.f_note.getlength(layout.note),
                    rb.TEXT_WIDTH + 0.01,
                )
            prev_y1 = layout.y1

        if plan.hidden_count > 0:
            self.assertIsNotNone(plan.overflow_y)
            self.assertGreaterEqual(plan.overflow_y, prev_y1 + rb.ITEM_GAP)
            self.assertLessEqual(plan.overflow_y + rb.OVERFLOW_LINE_H, bottom_limit)
        else:
            self.assertIsNone(plan.overflow_y)

    def test_fixture_overflow_indicator_and_bounds(self):
        tasks = rb.select_tasks(rb.parse_tasks_csv(self.tasks_csv), date(2026, 12, 21))
        plan = self.renderer.plan_tasks(tasks)
        # 範例資料共 11 筆納入項目，超過 10 筆上限 → 必定顯示「...尚有 N 項未顯示」
        self.assertEqual(len(tasks), 11)
        self.assertGreater(plan.hidden_count, 0)
        self.assertEqual(len(plan.layouts) + plan.hidden_count, len(tasks))

        img = self._render_fixture(datetime(2026, 12, 21, 15, 59, tzinfo=TZ))
        # 作業區底部（課表分隔線以上）仍有留白，且 footer 不受影響
        self.assertEqual(
            img.crop((0, rb.FOOTER_TOP, rb.WIDTH, rb.HEIGHT)).getextrema(), (255, 255)
        )

    def test_many_tasks_never_overflow_the_tasks_region(self):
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
        plan = self.renderer.plan_tasks(display)
        self.assertLessEqual(len(plan.layouts), rb.MAX_VISIBLE_TASKS)
        self.assertGreater(plan.hidden_count, 0)
        self.assertEqual(len(plan.layouts) + plan.hidden_count, 25)
        self.assertIsNotNone(plan.overflow_y)
        self.assertLessEqual(
            plan.overflow_y + rb.OVERFLOW_LINE_H, rb.TASKS_BOTTOM - rb.TASKS_BOTTOM_PAD
        )

        now = datetime(2026, 12, 21, 15, 59, tzinfo=TZ)
        img = rb.render_board_image(
            display,
            rb.ScheduleDay(1, "國語/數學/英語/自然/體育/社團/自習", "運動服、水壺"),
            "今日課表 (週一)",
            now,
        )
        self.assertEqual(img.size, (758, 1024))
        self.assertEqual(img.mode, "L")
        self.assertEqual(img.crop((0, rb.FOOTER_TOP, rb.WIDTH, rb.HEIGHT)).getextrema(), (255, 255))

    def test_empty_tasks_and_missing_schedule(self):
        img = rb.generate_board_image(
            "id,date,category,task,note,done\n",
            "weekday,periods,items\n",
            now=datetime(2026, 12, 21, 9, 0, tzinfo=TZ),
        )
        self.assertEqual(img.size, (758, 1024))
        self.assertEqual(img.mode, "L")
        self.assertEqual(img.crop((0, rb.FOOTER_TOP, rb.WIDTH, rb.HEIGHT)).getextrema(), (255, 255))
        self.assertLess(img.crop((0, rb.SCHEDULE_TOP, rb.WIDTH, rb.FOOTER_TOP)).getextrema()[0], 128)

    def test_long_items_wrap_inside_highlight_box(self):
        long_items = "運動服、水壺、直笛、美勞用具（色紙、膠水、剪刀）、跳繩、餐具、口罩、悠遊卡、健保卡、閱讀書"
        day = rb.ScheduleDay(1, "國語/數學/英語/自然/體育/社團/自習", long_items)
        img = rb.render_board_image(
            [],
            day,
            "今日課表 (週一)",
            datetime(2026, 12, 21, 15, 59, tzinfo=TZ),
        )
        # 高亮框（黑底）範圍內應有內容，框外下方（至 footer）保持白底
        box_bottom_band = img.crop((0, rb.ITEMS_BOX_BOTTOM + 1, rb.WIDTH, rb.FOOTER_TOP))
        self.assertEqual(box_bottom_band.getextrema(), (255, 255))
        self.assertEqual(img.crop((0, rb.FOOTER_TOP, rb.WIDTH, rb.HEIGHT)).getextrema(), (255, 255))

    def test_save_png_converts_rgb_to_grayscale(self):
        rgb = Image.new("RGB", (16, 16), (255, 0, 0))
        with tempfile.TemporaryDirectory() as tmp:
            out = rb.save_png(rgb, Path(tmp) / "nested" / "sample.png")
            with Image.open(out) as saved:
                self.assertEqual(saved.mode, "L")

    def test_cli_main_writes_png_with_local_csv_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "dist" / "board.png"
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                rc = rb.main(
                    [
                        "--tasks-file", str(TASKS_CSV),
                        "--schedule-file", str(SCHEDULE_CSV),
                        "--output", str(out),
                        "--now", "2026-12-21T15:59",
                    ]
                )
            self.assertEqual(rc, 0)
            self.assertTrue(out.is_file())
            with Image.open(out) as img:
                self.assertEqual(img.size, (758, 1024))
                self.assertEqual(img.mode, "L")
            self.assertIn("今日課表 (週一)", buf.getvalue())

    def test_cli_main_requires_csv_sources(self):
        with mock.patch.dict(os.environ, {"TASKS_CSV_URL": "", "SCHEDULE_CSV_URL": ""}):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                rc = rb.main([])
            self.assertEqual(rc, 2)
            self.assertIn("TASKS_CSV_URL", err.getvalue())


if __name__ == "__main__":
    unittest.main()
