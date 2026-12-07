"""地理编码与驾车路线的确定性三级降级服务。"""

import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
from typing import Any

import requests

from agents.mcp_services import call_mcp_tool, get_amap_api_key


AMAP_GEOCODE_URL = "https://restapi.amap.com/v3/geocode/geo"
AMAP_DRIVING_URL = "https://restapi.amap.com/v3/direction/driving"
_REST_MIN_INTERVAL_SECONDS = 0.55
_REST_RATE_LOCK = threading.Lock()
_REST_LAST_REQUEST_AT = 0.0


def _unavailable_geocode(address: str, attempts: list[str]) -> dict[str, Any]:
    """构造不含推测坐标的地理编码失败结果。"""
    return {
        "original": address,
        "standardized": address,
        "lng": 0,
        "lat": 0,
        "location": "",
        "adcode": "",
        "status": "amap_unavailable",
        "source": "none",
        "attempts": attempts,
        "error": "高德服务未配置或所有数据源均不可用",
    }


@lru_cache(maxsize=512)
def geocode_address_data(address: str) -> dict[str, Any]:
    """按本地 LRU、REST、MCP 顺序返回可追溯的地址编码结果。"""
    normalized_address = (address or "").strip()
    if not normalized_address:
        return _unavailable_geocode(address, ["local_lru"])

    attempts = ["local_lru"]
    api_key = get_amap_api_key().strip()
    if api_key:
        attempts.append("amap_rest")
        rest_result = _geocode_via_rest(normalized_address, api_key)
        if rest_result:
            rest_result["attempts"] = attempts
            return rest_result

        attempts.append("amap_mcp")
        mcp_result = _geocode_via_mcp(normalized_address)
        if mcp_result:
            mcp_result["attempts"] = attempts
            return mcp_result

    return _unavailable_geocode(normalized_address, attempts)


def geocode_pair(origin: str, destination: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """并行编码起点和终点，避免重复串行等待。"""
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="geo-code") as executor:
        origin_future = executor.submit(geocode_address_data, origin)
        destination_future = executor.submit(geocode_address_data, destination)
        return origin_future.result(), destination_future.result()


@lru_cache(maxsize=512)
def route_mileage_data(
    origin: str,
    destination: str,
    origin_location: str = "",
    destination_location: str = "",
) -> dict[str, Any]:
    """按本地 LRU、REST、MCP 顺序计算真实驾车里程。"""
    attempts = ["local_lru"]
    api_key = get_amap_api_key().strip()
    if not api_key:
        return _unavailable_route(origin, destination, attempts)

    if not origin_location or not destination_location:
        origin_geo, destination_geo = geocode_pair(origin, destination)
        origin_location = origin_geo.get("location", "")
        destination_location = destination_geo.get("location", "")

    attempts.append("amap_rest")
    if origin_location and destination_location:
        rest_result = _route_via_rest(
            origin,
            destination,
            origin_location,
            destination_location,
            api_key,
        )
        if rest_result:
            rest_result["attempts"] = attempts
            return rest_result

    if not (origin_location and destination_location):
        # 缺少有效坐标时 MCP 必然返回参数缺失，直接按不可用处理。
        return _unavailable_route(origin, destination, attempts)

    attempts.append("amap_mcp")
    mcp_result = _route_via_mcp(origin, destination, origin_location, destination_location)
    if mcp_result:
        mcp_result["attempts"] = attempts
        return mcp_result
    return _unavailable_route(origin, destination, attempts)


def clear_geo_cache() -> None:
    """清空地理查询缓存，供配置更新和测试使用。"""
    geocode_address_data.cache_clear()
    route_mileage_data.cache_clear()


def _geocode_via_rest(address: str, api_key: str) -> dict[str, Any] | None:
    """调用高德 REST 地理编码接口。"""
    try:
        payload = _rest_json(
            AMAP_GEOCODE_URL,
            params={"key": api_key, "address": address, "output": "JSON"},
            timeout=10,
        )
        if payload.get("status") != "1" or not payload.get("geocodes"):
            return None
        geocode = payload["geocodes"][0]
        location = geocode.get("location", "")
        coordinates = location.split(",") if location else []
        return {
            "original": address,
            "standardized": geocode.get("formatted_address") or address,
            "lng": float(coordinates[0]) if len(coordinates) == 2 else 0,
            "lat": float(coordinates[1]) if len(coordinates) == 2 else 0,
            "location": location,
            "adcode": geocode.get("adcode", ""),
            "status": "success",
            "source": "amap_rest",
        }
    except (requests.RequestException, ValueError, TypeError):
        return None


def _geocode_via_mcp(address: str) -> dict[str, Any] | None:
    """REST 失败后调用高德 MCP 地理编码工具。"""
    payload = _coerce_mapping(call_mcp_tool("maps-geocode", address=address))
    if not payload:
        return None
    geocodes = payload.get("geocodes") or payload.get("results")
    if isinstance(geocodes, list) and geocodes:
        payload = geocodes[0]
    location_value = payload.get("location", "")
    if isinstance(location_value, dict):
        lng = location_value.get("lng", 0)
        lat = location_value.get("lat", 0)
        location = f"{lng},{lat}" if lng and lat else ""
    else:
        location = str(location_value or "")
        coordinates = location.split(",")
        lng = coordinates[0] if len(coordinates) == 2 else payload.get("lng", 0)
        lat = coordinates[1] if len(coordinates) == 2 else payload.get("lat", 0)
    if not location and not (lng and lat):
        return None
    return {
        "original": address,
        "standardized": payload.get("formatted_address") or payload.get("address") or address,
        "lng": float(lng),
        "lat": float(lat),
        "location": location,
        "adcode": payload.get("adcode", ""),
        "status": "success",
        "source": "amap_mcp",
    }


def _route_via_rest(
    origin: str,
    destination: str,
    origin_location: str,
    destination_location: str,
    api_key: str,
) -> dict[str, Any] | None:
    """调用高德 REST 驾车路线接口。"""
    try:
        payload = _rest_json(
            AMAP_DRIVING_URL,
            params={
                "key": api_key,
                "origin": origin_location,
                "destination": destination_location,
                "strategy": 0,
                "output": "JSON",
            },
            timeout=15,
        )
        paths = (payload.get("route") or {}).get("paths") or []
        if payload.get("status") != "1" or not paths:
            return None
        path = paths[0]
        return {
            "origin": origin,
            "destination": destination,
            "distance_km": round(float(path.get("distance", 0)) / 1000, 1),
            "duration_min": round(float(path.get("duration", 0)) / 60, 1),
            "route_summary": "高德推荐驾车路线",
            "status": "success",
            "source": "amap_rest",
        }
    except (requests.RequestException, ValueError, TypeError):
        return None


def _rest_json(url: str, params: dict[str, Any], timeout: int) -> dict[str, Any]:
    """按账号 QPS 限制调度 REST 请求，并对并发限流响应重试一次。"""
    for attempt in range(2):
        _wait_for_rest_slot()
        try:
            response = requests.get(url, params=params, timeout=timeout)
            response.raise_for_status()
            payload = response.json()
        except (requests.RequestException, ValueError, TypeError):
            return {}
        if payload.get("infocode") != "10021" or attempt == 1:
            return payload if isinstance(payload, dict) else {}
    return {}


def _wait_for_rest_slot() -> None:
    """串行控制请求起始间隔，同时保留上层并行任务结构。"""
    global _REST_LAST_REQUEST_AT
    with _REST_RATE_LOCK:
        elapsed = time.monotonic() - _REST_LAST_REQUEST_AT
        remaining = _REST_MIN_INTERVAL_SECONDS - elapsed
        if remaining > 0:
            time.sleep(remaining)
        _REST_LAST_REQUEST_AT = time.monotonic()


def _route_via_mcp(
    origin: str,
    destination: str,
    origin_location: str = "",
    destination_location: str = "",
) -> dict[str, Any] | None:
    """REST 失败后调用高德 MCP 驾车路线工具。"""
    mcp_origin = origin_location or origin
    mcp_destination = destination_location or destination
    payload = _coerce_mapping(
        call_mcp_tool("maps-direction-driving", origin=mcp_origin, destination=mcp_destination)
    )
    if not payload:
        return None
    paths = (payload.get("route") or {}).get("paths") or payload.get("paths") or []
    if not paths:
        return None
    path = paths[0]
    try:
        distance_km = round(float(path.get("distance", 0)) / 1000, 1)
        duration_min = round(float(path.get("duration", 0)) / 60, 1)
    except (ValueError, TypeError):
        return None
    if distance_km <= 0:
        return None
    return {
        "origin": origin,
        "destination": destination,
        "distance_km": distance_km,
        "duration_min": duration_min,
        "route_summary": "高德 MCP 推荐驾车路线",
        "status": "success",
        "source": "amap_mcp",
    }


def _unavailable_route(origin: str, destination: str, attempts: list[str]) -> dict[str, Any]:
    """构造不含估算里程的路线失败结果。"""
    return {
        "origin": origin,
        "destination": destination,
        "distance_km": 0,
        "duration_min": 0,
        "route_summary": "",
        "status": "amap_unavailable",
        "source": "none",
        "attempts": attempts,
        "error": "高德服务未配置或所有数据源均不可用",
    }


def _coerce_mapping(value: Any) -> dict[str, Any] | None:
    """从 MCP 常见返回包装中提取字典。"""
    if isinstance(value, dict):
        if isinstance(value.get("content"), list):
            for item in value["content"]:
                mapping = _coerce_mapping(item)
                if mapping:
                    return mapping
        text = value.get("text")
        if isinstance(text, str):
            mapping = _coerce_mapping(text)
            if mapping:
                return mapping
        return value
    if isinstance(value, list):
        for item in value:
            mapping = _coerce_mapping(item)
            if mapping:
                return mapping
        return None
    if not isinstance(value, str):
        return None
    try:
        parsed = json.loads(value)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        match = re_search_json(value)
        if not match:
            return None
        try:
            parsed = json.loads(match)
            return parsed if isinstance(parsed, dict) else None
        except json.JSONDecodeError:
            return None


def re_search_json(text: str) -> str | None:
    """截取文本中最外层 JSON 对象。"""
    start = text.find("{")
    end = text.rfind("}")
    return text[start:end + 1] if start >= 0 and end > start else None
