"""renderer/weather.py 的單元測試（Open-Meteo 抓取與正規化）。

執行方式：
    python -m unittest discover -s renderer/tests -p "test_*.py" -v
"""

from __future__ import annotations

import contextlib
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from datetime import date, datetime
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import weather  # noqa: E402

TZ = weather.TZ_TAIPEI


def _payload() -> dict:
    return {
        "latitude": 25.036,
        "longitude": 121.446,
        "timezone": "Asia/Taipei",
        "daily": {
            "time": ["2026-12-25", "2026-12-26", "2026-12-27"],
            "weather_code": [63, 0, 95],
            "temperature_2m_max": [24.4, 26.0, 21.2],
            "temperature_2m_min": [15.6, 17.2, 12.8],
            "apparent_temperature_max": [23.0, 27.0, 20.0],
            "apparent_temperature_min": [15.0, 16.0, 11.0],
            "precipitation_probability_max": [70, 10, 80],
        },
    }


class WmoCodeTests(unittest.TestCase):
    def test_known_codes_map_to_categories_and_descriptions(self):
        cases = {
            0: ("clear", "晴朗"),
            1: ("partly", "晴時多雲"),
            2: ("partly", "多雲"),
            3: ("overcast", "陰"),
            45: ("overcast", "有霧"),
            51: ("rain", "毛毛雨"),
            61: ("rain", "小雨"),
            63: ("rain", "陣雨"),
            65: ("rain", "大雨"),
            80: ("rain", "陣雨"),
            82: ("rain", "豪雨"),
            95: ("thunder", "雷雨"),
            99: ("thunder", "雷雨"),
        }
        for code, expected in cases.items():
            self.assertEqual(weather.classify_wmo(code), expected, code)

    def test_unknown_or_invalid_codes_fall_back_to_overcast(self):
        for code in (999, None, "abc", -1):
            category, description = weather.classify_wmo(code)
            self.assertEqual(category, "overcast")
            self.assertTrue(description)

    def test_all_categories_are_supported_by_renderer_icons(self):
        categories = {category for category, _ in weather.WMO_CODES.values()}
        self.assertEqual(categories, {"clear", "partly", "overcast", "rain", "thunder"})


class ParseOpenMeteoTests(unittest.TestCase):
    def test_parse_normalizes_values_to_integers(self):
        result = weather.parse_open_meteo(_payload(), "新北市新莊區")
        self.assertTrue(result["available"])
        self.assertEqual(result["source"], "Open-Meteo")
        self.assertEqual(result["place"], "新北市新莊區")
        self.assertIn("fetched_at", result)
        self.assertEqual(sorted(result["days"]), ["2026-12-25", "2026-12-26", "2026-12-27"])
        day1 = result["days"]["2026-12-25"]
        self.assertEqual(day1["code"], 63)
        self.assertEqual(day1["category"], "rain")
        self.assertEqual(day1["description"], "陣雨")
        self.assertEqual(day1["tmin"], 16)
        self.assertEqual(day1["tmax"], 24)
        self.assertEqual(day1["feels_min"], 15)
        self.assertEqual(day1["feels_max"], 23)
        self.assertEqual(day1["pop"], 70)
        self.assertEqual(result["days"]["2026-12-26"]["category"], "clear")
        self.assertEqual(result["days"]["2026-12-27"]["category"], "thunder")

    def test_parse_handles_empty_or_missing_fields(self):
        self.assertFalse(weather.parse_open_meteo({}, "X")["available"])
        self.assertFalse(weather.parse_open_meteo({"daily": {}}, "X")["available"])
        partial = {"daily": {"time": ["2026-12-25"], "weather_code": [0], "temperature_2m_max": [20]}}
        result = weather.parse_open_meteo(partial, "X")
        self.assertTrue(result["available"])
        day = result["days"]["2026-12-25"]
        self.assertEqual(day["tmax"], 20)
        self.assertIsNone(day["tmin"])
        self.assertIsNone(day["feels_min"])
        self.assertIsNone(day["pop"])

    def test_parse_truncates_timestamps_to_date_keys(self):
        payload = {"daily": {"time": ["2026-12-25T00:00"], "weather_code": [0]}}
        result = weather.parse_open_meteo(payload, "X")
        self.assertIn("2026-12-25", result["days"])

    def test_build_url_contains_expected_parameters(self):
        url = weather.build_open_meteo_url(25.036, 121.446)
        self.assertTrue(url.startswith(weather.OPEN_METEO_URL + "?"))
        self.assertIn("latitude=25.0360", url)
        self.assertIn("longitude=121.4460", url)
        self.assertIn("timezone=Asia%2FTaipei", url)
        self.assertIn("forecast_days=3", url)
        for field in weather.DAILY_FIELDS:
            self.assertIn(field, url)


class FetchOpenMeteoTests(unittest.TestCase):
    def test_success_returns_parsed_weather(self):
        body = json.dumps(_payload()).encode("utf-8")

        class _Resp:
            status = 200

            def read(self):
                return body

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(weather.urllib.request, "urlopen", return_value=_Resp()):
            result = weather.fetch_open_meteo(25.036, 121.446, "新北市新莊區")
        self.assertTrue(result["available"])
        self.assertEqual(result["place"], "新北市新莊區")
        self.assertEqual(result["days"]["2026-12-25"]["pop"], 70)

    def test_network_error_returns_fallback_without_raising(self):
        with mock.patch.object(
            weather.urllib.request, "urlopen", side_effect=urllib.error.URLError("boom")
        ):
            err = io.StringIO()
            with contextlib.redirect_stderr(err):
                result = weather.fetch_open_meteo(25.036, 121.446, "新北市新莊區", timeout=1)
        self.assertFalse(result["available"])
        self.assertEqual(result["place"], "新北市新莊區")
        self.assertEqual(result["days"], {})
        self.assertIn("boom", result["error"])
        self.assertIn("Open-Meteo", err.getvalue())

    def test_non_200_or_empty_daily_returns_fallback(self):
        class _Resp:
            status = 500

            def read(self):
                return b"{}"

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        with mock.patch.object(weather.urllib.request, "urlopen", return_value=_Resp()):
            with contextlib.redirect_stderr(io.StringIO()):
                result = weather.fetch_open_meteo(place="P")
        self.assertFalse(result["available"])
        self.assertEqual(result["place"], "P")


class PanelSelectionTests(unittest.TestCase):
    def setUp(self):
        self.weather = weather.parse_open_meteo(_payload(), "新北市新莊區")

    def test_before_2230_selects_today(self):
        panel = weather.select_weather_panel(self.weather, datetime(2026, 12, 25, 22, 29, tzinfo=TZ))
        self.assertEqual(panel["label"], "今日")
        self.assertFalse(panel["label_night"])
        self.assertEqual(panel["target_date"], "2026-12-25")
        self.assertTrue(panel["has_data"])
        self.assertEqual(panel["category"], "rain")
        self.assertEqual(panel["day"]["tmax"], 24)

    def test_at_or_after_2230_selects_tomorrow(self):
        for hh, mm in ((22, 30), (22, 31), (23, 59)):
            panel = weather.select_weather_panel(self.weather, datetime(2026, 12, 25, hh, mm, tzinfo=TZ))
            self.assertEqual(panel["label"], "明日")
            self.assertTrue(panel["label_night"])
            self.assertEqual(panel["target_date"], "2026-12-26")
            self.assertTrue(panel["has_data"])
            self.assertEqual(panel["category"], "clear")

    def test_missing_day_has_no_data(self):
        panel = weather.select_weather_panel(self.weather, datetime(2026, 12, 28, 9, 0, tzinfo=TZ))
        self.assertFalse(panel["has_data"])
        self.assertIsNone(panel["day"])
        self.assertEqual(panel["category"], "overcast")
        self.assertEqual(panel["place"], "新北市新莊區")

    def test_none_or_invalid_weather_uses_defaults(self):
        for w in (None, {}, {"days": "bad"}):
            panel = weather.select_weather_panel(w, datetime(2026, 12, 25, 9, 0, tzinfo=TZ))
            self.assertEqual(panel["place"], weather.DEFAULT_PLACE)
            self.assertEqual(panel["label"], "今日")
            self.assertFalse(panel["has_data"])


class AdviceTests(unittest.TestCase):
    def test_pop_at_least_40_recommends_umbrella(self):
        for pop in (40, 55, 100):
            advice = weather.weather_advice({"pop": pop, "tmin": 20})
            self.assertEqual(advice, {"text": "建議攜帶雨具", "emphasis": True})

    def test_low_pop_and_warm_weather_shows_low_rain(self):
        for pop in (0, 10, 39):
            advice = weather.weather_advice({"pop": pop, "tmin": 16})
            self.assertEqual(advice, {"text": "降雨機率低", "emphasis": False})

    def test_low_pop_and_cold_weather_warns_to_wear_jacket(self):
        advice = weather.weather_advice({"pop": 10, "tmin": 15})
        self.assertEqual(advice, {"text": "注意保暖外套", "emphasis": False})
        # 降雨機率高於門檻時仍以雨具為主
        self.assertEqual(weather.weather_advice({"pop": 60, "tmin": 10})["text"], "建議攜帶雨具")

    def test_missing_day_returns_empty_advice(self):
        self.assertEqual(weather.weather_advice(None), {"text": "", "emphasis": False})


class WeatherFileTests(unittest.TestCase):
    def test_load_weather_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            good = Path(tmp) / "weather.json"
            good.write_text(json.dumps(_payload(), ensure_ascii=False), encoding="utf-8")
            data = weather.load_weather_file(str(good))
            self.assertEqual(data["daily"]["weather_code"], [63, 0, 95])
            self.assertIsNone(weather.load_weather_file(str(Path(tmp) / "missing.json")))
            bad = Path(tmp) / "bad.json"
            bad.write_text("{not json", encoding="utf-8")
            with contextlib.redirect_stderr(io.StringIO()):
                self.assertIsNone(weather.load_weather_file(str(bad)))
            self.assertIsNone(weather.load_weather_file(None))
            self.assertIsNone(weather.load_weather_file(""))

    def test_main_writes_normalized_json(self):
        fake = weather.parse_open_meteo(_payload(), "新北市新莊區")
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "sub" / "weather.json"
            buf = io.StringIO()
            with mock.patch.object(weather, "fetch_open_meteo", return_value=fake) as fetch:
                with contextlib.redirect_stdout(buf):
                    rc = weather.main(["--output", str(out), "--place", "新北市新莊區", "--lat", "25", "--lon", "121"])
            self.assertEqual(rc, 0)
            fetch.assert_called_once()
            args = fetch.call_args.args
            self.assertEqual(args[:3], (25.0, 121.0, "新北市新莊區"))
            saved = json.loads(out.read_text(encoding="utf-8"))
            self.assertTrue(saved["available"])
            self.assertIn("2026-12-25", saved["days"])
            self.assertIn("available=True", buf.getvalue())

    def test_main_defaults_place_and_coordinates(self):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "weather.json"
            with mock.patch.dict("os.environ", {"WEATHER_PLACE": "", "WEATHER_LAT": "", "WEATHER_LON": ""}):
                with mock.patch.object(weather, "fetch_open_meteo", return_value=weather.fallback_weather("X")) as fetch:
                    with contextlib.redirect_stdout(io.StringIO()):
                        rc = weather.main(["--output", str(out)])
            self.assertEqual(rc, 0)
            self.assertEqual(fetch.call_args.args[:3], (weather.DEFAULT_LAT, weather.DEFAULT_LON, weather.DEFAULT_PLACE))


if __name__ == "__main__":
    unittest.main()
