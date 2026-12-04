# 导入用途说明
# scheme.base.ResponseModel：出参进 ok() 信封。

"""测试页天气查询成功响应 data 结构。"""

from app.shared.types.base import ResponseModel


class DevWeatherData(ResponseModel):
    """GET /api/v1/dev/weather 的 data。"""

    city: str
    region: str | None = None
    country: str | None = None
    latitude: float
    longitude: float
    temperature_c: float
    humidity_percent: int | None = None
    wind_speed_kmh: float | None = None
    weather_description: str
    observed_at: str | None = None
