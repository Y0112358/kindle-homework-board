#!/usr/bin/env python3
"""Open-Meteo 天氣抓取與正規化（Kindle 看板氣象區使用）。

用法：
    python renderer/weather.py --output /tmp/weather.json
    python renderer/weather.py --lat 25.036 --lon 121.446 --place 新北市新莊區

環境變數（CLI 參數優先）：
    WEATHER_PLACE   地區名稱，預設 新北市新莊區
    WEATHER_LAT     緯度，預設 25.036
    WEATHER_LON     經度，預設 121.446

輸出 JSON：
    {
      "available": true,
      "source": "Open-Meteo",
      "place": "新北市新莊區",
      "fetched_at": "2026-12-25T11:30:00+08:00",
      "days": {
        "2026-12-25": {
          "code": 61, "category": "rain", "description": "陣雨",
          "tmin": 16, "tmax": 24, "feels_min": 15, "feels_max": 23, "pop": 70
        }, ...
      }
    }
抓取失敗時仍輸出 JSON（available=false、error=...），讓產圖流程可顯示佔位訊息而不中斷。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Optional
from zoneinfo import ZoneInfo

TZ_TAIPEI = ZoneInfo("Asia/Taipei")

DEFAULT_PLACE = "新北市新莊區"
DEFAULT_LAT = 25.036
DEFAULT_LON = 121.446
DEFAULT_TIMEOUT = 15.0
OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
DAILY_FIELDS = [
    "weather_code",
    "temperature_2m_max",
    "temperature_2m_min",
    "apparent_temperature_max",
    "apparent_temperature_min",
    "precipitation_probability_max",
]

# WMO weather code → (icon category, 中文描述)
# category 對應向量圖示：clear(晴) / partly(多雲) / overcast(陰) / rain(陣雨) / thunder(雷雨)
WMO_CODES: dict[int, tuple[str, str]] = {
    0: ("clear", "晴朗"),
    1: ("partly", "晴時多雲"),
    2: ("partly", "多雲"),
    3: ("overcast", "陰"),
    45: ("overcast", "有霧"),
    48: ("overcast", "霧凇"),
    51: ("rain", "毛毛雨"),
    53: ("rain", "毛毛雨"),
    55: ("rain", "毛毛雨"),
    56: ("rain", "凍雨"),
    57: ("rain", "凍雨"),
    61: ("rain", "小雨"),
    63: ("rain", "陣雨"),
    65: ("rain", "大雨"),
    66: ("rain", "凍雨"),
    67: ("rain", "凍雨"),
    71: ("rain", "降雪"),
    73: ("rain", "降雪"),
    75: ("rain", "降雪"),
    77: ("rain", "降雪"),
    80: ("rain", "陣雨"),
    81: ("rain", "陣雨"),
    82: ("rain", "豪雨"),
    85: ("rain", "陣雪"),
    86: ("rain", "陣雪"),
    95: ("thunder", "雷雨"),
    96: ("thunder", "雷雨"),
    99: ("thunder", "雷雨"),
}

SWITCH_HOUR = 22  # 22:30 前顯示今日預報，22:30（含）起切換為明日
SWITCH_MINUTE = 30
SWITCH_TIME_MINUTES = SWITCH_HOUR * 60 + SWITCH_MINUTE
RAIN_UMBRELLA_POP = 40  # 降雨機率 >= 40% → 建議攜帶雨具
COLD_WARM_TMIN = 16  # 最低溫 < 16°C → 注意保暖外套


def classify_wmo(code: Any) -> tuple[str, str]:
    """WMO weather code → (icon category, 中文描述)。未知代碼回 ('overcast', '多雲')。"""
    try:
        return WMO_CODES.get(int(code), ("overcast", "多雲"))
    except (TypeError, ValueError):
        return ("overcast", "多雲")


def _to_int_or_none(value: Any) -> Optional[int]:
    if value is None:
        return None
    try:
        return int(round(float(value)))
    except (TypeError, ValueError):
        return None


def parse_open_meteo(payload: dict, place: str) -> dict:
    """把 Open-Meteo forecast JSON 正規化成看板用的天氣 JSON。"""
    daily = payload.get("daily") or {}
    times = daily.get("time") or []
    codes = daily.get("weather_code") or []
    tmaxs = daily.get("temperature_2m_max") or []
    tmins = daily.get("temperature_2m_min") or []
    fmaxs = daily.get("apparent_temperature_max") or []
    fmins = daily.get("apparent_temperature_min") or []
    pops = daily.get("precipitation_probability_max") or []

    def at(seq: list, idx: int) -> Any:
        return seq[idx] if idx < len(seq) else None

    days: dict[str, dict] = {}
    for i, raw_date in enumerate(times):
        date_key = str(raw_date)[:10]
        category, description = classify_wmo(at(codes, i))
        days[date_key] = {
            "code": _to_int_or_none(at(codes, i)),
            "category": category,
            "description": description,
            "tmin": _to_int_or_none(at(tmins, i)),
            "tmax": _to_int_or_none(at(tmaxs, i)),
            "feels_min": _to_int_or_none(at(fmins, i)),
            "feels_max": _to_int_or_none(at(fmaxs, i)),
            "pop": _to_int_or_none(at(pops, i)),
        }
    return {
        "available": bool(days),
        "source": "Open-Meteo",
        "place": place,
        "fetched_at": datetime.now(TZ_TAIPEI).isoformat(timespec="seconds"),
        "days": days,
    }


def build_open_meteo_url(lat: float, lon: float) -> str:
    params = {
        "latitude": f"{float(lat):.4f}",
        "longitude": f"{float(lon):.4f}",
        "daily": ",".join(DAILY_FIELDS),
        "timezone": "Asia/Taipei",
        "forecast_days": "3",
    }
    return OPEN_METEO_URL + "?" + urllib.parse.urlencode(params)


def fallback_weather(place: str, error: str = "") -> dict:
    return {
        "available": False,
        "source": "Open-Meteo",
        "place": place,
        "fetched_at": datetime.now(TZ_TAIPEI).isoformat(timespec="seconds"),
        "error": error,
        "days": {},
    }


def fetch_open_meteo(
    lat: float = DEFAULT_LAT,
    lon: float = DEFAULT_LON,
    place: str = DEFAULT_PLACE,
    timeout: float = DEFAULT_TIMEOUT,
) -> dict:
    """向 Open-Meteo 抓預報；任何錯誤都回傳 available=false 的 fallback（不丟例外）。"""
    url = build_open_meteo_url(lat, lon)
    try:
        req = urllib.request.Request(
            url, headers={"User-Agent": "kindle-homework-board-renderer/2.0"}
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            status = getattr(resp, "status", 200)
            if status != 200:
                raise RuntimeError(f"HTTP {status}")
            payload = json.loads(resp.read().decode("utf-8"))
        result = parse_open_meteo(payload, place)
        if not result["available"]:
            raise RuntimeError("Open-Meteo 回應沒有 daily 預報資料")
        return result
    except Exception as exc:  # noqa: BLE001 - 氣象失敗不可影響看板產出
        print(f"[weather] Open-Meteo 抓取失敗：{exc}", file=sys.stderr)
        return fallback_weather(place, str(exc))


def select_weather_panel(weather: Optional[dict], now: datetime) -> dict:
    """依時間（<22:30 今日、>=22:30（含 22:30）明日）挑選要顯示的氣象，回傳給渲染器用的 panel dict。"""
    w = weather if isinstance(weather, dict) else {}
    place = str(w.get("place") or DEFAULT_PLACE)
    days = w.get("days") if isinstance(w.get("days"), dict) else {}

    if now.hour * 60 + now.minute < SWITCH_TIME_MINUTES:
        label, is_night, target = "今日", False, now.date()
    else:
        label, is_night, target = "明日", True, now.date() + timedelta(days=1)

    day = days.get(target.isoformat()) if isinstance(days, dict) else None
    if not isinstance(day, dict):
        day = None
    return {
        "place": place,
        "label": label,
        "label_night": is_night,
        "target_date": target.isoformat(),
        "day": day,
        "has_data": day is not None,
        "category": (day or {}).get("category") or "overcast",
    }


def weather_advice(day: Optional[dict]) -> dict:
    """雨具／保暖膠囊文字與樣式。回傳 {text, emphasis}；emphasis=True 為黑底白字。"""
    if not isinstance(day, dict):
        return {"text": "", "emphasis": False}
    pop = day.get("pop")
    tmin = day.get("tmin")
    if isinstance(pop, (int, float)) and pop >= RAIN_UMBRELLA_POP:
        return {"text": "建議攜帶雨具", "emphasis": True}
    if isinstance(tmin, (int, float)) and tmin < COLD_WARM_TMIN:
        return {"text": "注意保暖外套", "emphasis": False}
    return {"text": "降雨機率低", "emphasis": False}


def load_weather_file(path: Optional[str]) -> Optional[dict]:
    """讀取本機 weather JSON；檔案不存在或格式錯誤時回 None（渲染器會顯示佔位）。"""
    if not path:
        return None
    p = Path(path)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        print(f"[weather] 無法讀取天氣檔 {path}：{exc}", file=sys.stderr)
        return None
    return data if isinstance(data, dict) else None


def _env_float(name: str, default: float) -> float:
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return float(raw)
    except ValueError:
        print(f"[weather] 環境變數 {name}={raw!r} 不是數字，改用預設 {default}", file=sys.stderr)
        return default


def main(argv: Optional[list[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Fetch Open-Meteo daily forecast for the Kindle board.")
    parser.add_argument("--output", default="weather.json", help="輸出 JSON 路徑")
    parser.add_argument("--place", default=os.environ.get("WEATHER_PLACE", "").strip() or DEFAULT_PLACE)
    parser.add_argument("--lat", type=float, default=_env_float("WEATHER_LAT", DEFAULT_LAT))
    parser.add_argument("--lon", type=float, default=_env_float("WEATHER_LON", DEFAULT_LON))
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    args = parser.parse_args(argv)

    data = fetch_open_meteo(args.lat, args.lon, args.place, args.timeout)
    out = Path(args.output)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    print(
        f"[weather] {out} | available={data['available']} place={data['place']} days={len(data.get('days', {}))}"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
