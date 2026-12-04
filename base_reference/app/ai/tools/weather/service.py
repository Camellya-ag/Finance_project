# 导入用途说明
# asyncio：在线程池执行同步 requests。
# logging：记录上游失败。
# requests：调用 Open-Meteo 地理编码与预报接口（免费、无需 API Key）。
# core.errors.BusinessError：城市无效、上游失败。
# scheme.dev_weather.DevWeatherData：成功 data。

"""Open-Meteo 城市天气查询，供测试页联调外部 HTTP。"""

import asyncio
import logging

import requests

from app.core.exceptions.errors import BusinessError
from app.ai.tools.weather.schemas import DevWeatherData

logger = logging.getLogger("app")

_GEO_URL = "https://geocoding-api.open-meteo.com/v1/search"
_FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
_TIMEOUT = 15.0

_WMO_ZH: dict[int, str] = {
    0: "晴",
    1: "大部晴朗",
    2: "局部多云",
    3: "多云",
    45: "雾",
    48: "雾凇",
    51: "小毛毛雨",
    53: "毛毛雨",
    55: "大毛毛雨",
    61: "小雨",
    63: "中雨",
    65: "大雨",
    71: "小雪",
    73: "中雪",
    75: "大雪",
    80: "小阵雨",
    81: "阵雨",
    82: "大阵雨",
    95: "雷暴",
    96: "雷暴伴小冰雹",
    99: "雷暴伴大冰雹",
}


def _wmo_description(code: int | None) -> str:
    if code is None:
        return "未知"
    return _WMO_ZH.get(code, f"天气码 {code}")


def _fetch_weather_sync(city: str) -> DevWeatherData:
    name = city.strip()
    if not name:
        raise BusinessError("城市不能为空", status_code=422)
    if len(name) > 64:
        raise BusinessError("城市名称过长", status_code=422)

    try:
        geo_res = requests.get(
            _GEO_URL,
            params={"name": name, "count": 1, "language": "zh", "format": "json"},
            timeout=_TIMEOUT,
        )
        geo_res.raise_for_status()
        geo_body = geo_res.json()
    except requests.RequestException as exc:
        logger.warning("Open-Meteo 地理编码失败 city=%s err=%s", name, exc)
        raise BusinessError("天气服务暂不可用", status_code=502) from exc

    results = geo_body.get("results") if isinstance(geo_body, dict) else None
    if not results:
        raise BusinessError("未找到该城市", status_code=404)

    place = results[0]
    try:
        lat = float(place["latitude"])
        lon = float(place["longitude"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BusinessError("天气服务返回异常", status_code=502) from exc

    resolved_name = str(place.get("name") or name)
    region = place.get("admin1")
    country = place.get("country")

    try:
        wx_res = requests.get(
            _FORECAST_URL,
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,relative_humidity_2m,weather_code,wind_speed_10m",
                "timezone": "auto",
            },
            timeout=_TIMEOUT,
        )
        wx_res.raise_for_status()
        wx_body = wx_res.json()
    except requests.RequestException as exc:
        logger.warning("Open-Meteo 预报失败 city=%s err=%s", name, exc)
        raise BusinessError("天气服务暂不可用", status_code=502) from exc

    current = wx_body.get("current") if isinstance(wx_body, dict) else None
    if not isinstance(current, dict):
        raise BusinessError("天气服务返回异常", status_code=502)

    try:
        temperature = float(current["temperature_2m"])
    except (KeyError, TypeError, ValueError) as exc:
        raise BusinessError("天气服务返回异常", status_code=502) from exc

    humidity_raw = current.get("relative_humidity_2m")
    humidity: int | None
    try:
        humidity = int(humidity_raw) if humidity_raw is not None else None
    except (TypeError, ValueError):
        humidity = None

    wind_raw = current.get("wind_speed_10m")
    try:
        wind = float(wind_raw) if wind_raw is not None else None
    except (TypeError, ValueError):
        wind = None

    code_raw = current.get("weather_code")
    try:
        code = int(code_raw) if code_raw is not None else None
    except (TypeError, ValueError):
        code = None

    observed = current.get("time")
    observed_at = str(observed) if observed is not None else None

    return DevWeatherData(
        city=resolved_name,
        region=str(region) if region is not None else None,
        country=str(country) if country is not None else None,
        latitude=lat,
        longitude=lon,
        temperature_c=temperature,
        humidity_percent=humidity,
        wind_speed_kmh=wind,
        weather_description=_wmo_description(code),
        observed_at=observed_at,
    )


class WeatherService:
    async def get_city_weather(self, city: str) -> DevWeatherData:
        return await asyncio.to_thread(_fetch_weather_sync, city)


def weather_service() -> WeatherService:
    return WeatherService()
