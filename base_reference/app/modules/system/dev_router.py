# 导入用途说明
# fastapi.APIRouter、Depends、Query：注册测试用路由与城市查询参数。
# core.responses.ok：成功信封。
# scheme.dev_weather.DevWeatherData：天气 data。
# service.weather_service.WeatherService、weather_service：Open-Meteo 查询。

"""开发/测试辅助接口。登录即可调用，不要求单独权限码。"""

from fastapi import APIRouter, Depends, Query

from app.core.responses.responses import ok
from app.ai.tools.weather.schemas import DevWeatherData
from app.ai.tools.weather.service import WeatherService, weather_service

router = APIRouter(prefix="/dev", tags=["测试页"])


@router.get("/weather", summary="查询城市天气（Open-Meteo）")
async def dev_weather(
    city: str = Query(..., min_length=1, max_length=64, description="城市名，如 北京、Shanghai"),
    service: WeatherService = Depends(weather_service),
):
    """通过免费 Open-Meteo 接口解析城市并返回当前气温与天气描述。"""
    data: DevWeatherData = await service.get_city_weather(city)
    return ok(data)
