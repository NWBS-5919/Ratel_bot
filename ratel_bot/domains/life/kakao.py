"""카카오 API: 장소 검색(로컬)과 대중교통 길찾기(카카오맵 경로 조회).

좌표는 카카오 규칙대로 x = 경도(longitude), y = 위도(latitude).
"""
import json
import math
import re
import urllib.error
import urllib.parse
import urllib.request

from datetime import date, datetime, timedelta
from functools import lru_cache

import holidays

from ...core import config

BASE = "https://dapi.kakao.com"


class KakaoNotConfigured(RuntimeError):
    pass


class KakaoError(RuntimeError):
    pass


def _get(path: str, params: dict) -> dict:
    if not config.KAKAO_REST_API_KEY:
        raise KakaoNotConfigured(".env에 KAKAO_REST_API_KEY가 없어서 길찾기를 쓸 수 없어요.")
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"Authorization": f"KakaoAK {config.KAKAO_REST_API_KEY}"})
    try:
        with urllib.request.urlopen(req, timeout=15) as r:
            return json.load(r)
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        if e.code in (401, 403):
            raise KakaoError(f"카카오 인증 실패({e.code}): 키가 맞는지, 카카오맵 API가 활성화됐는지 확인해 주세요.") from e
        if e.code == 429:
            raise KakaoError("카카오 API 하루 사용량을 넘었어요.") from e
        raise KakaoError(f"카카오 API 오류 {e.code}: {body}") from e
    except urllib.error.URLError as e:
        raise KakaoError(f"카카오 API에 연결하지 못했어요: {e.reason}") from e


def search_place(query: str, near: tuple[float, float] | None = None, size: int = 3) -> list[dict]:
    """키워드로 장소를 찾는다. near=(x, y)를 주면 그 근처 결과에 거리(m)가 붙는다."""
    params = {"query": query, "size": size}
    if near:
        params.update(x=near[0], y=near[1])
    docs = _get("/v2/local/search/keyword.json", params).get("documents", [])
    if not docs:  # 가게·건물 이름이 없는 주소(주택 등)는 키워드 검색에 안 나와서 주소 검색으로 다시 찾는다
        return [
            {"name": d["address_name"], "address": d["address_name"], "x": float(d["x"]), "y": float(d["y"])}
            for d in _get("/v2/local/search/address.json", {"query": query, "size": size}).get("documents", [])
        ]
    return [
        {
            "name": d["place_name"],
            "address": d.get("road_address_name") or d.get("address_name", ""),
            "x": float(d["x"]),
            "y": float(d["y"]),
            **({"distance_m": int(d["distance"])} if d.get("distance") else {}),
        }
        for d in docs
    ]


def _fare(fare: dict) -> str:
    if "value" in fare:
        return f"{fare['value']:,}원"
    if "min" in fare:
        return f"{fare['min']:,}~{fare['max']:,}원"
    return "알 수 없음"


# 대략의 운행 시간 (시 단위, 수도권 기준). 정확한 첫차·막차는 노선·역마다 달라서
# 경계 시간대에는 걸러 내지 않고 "막차/첫차 확인" 경고만 붙인다.
SUBWAY_OFF = (1, 5)     # 01:00~04:59 지하철 운행 안 함
BUS_OFF = (1, 4)        # 01:00~03:59 일반 버스 운행 안 함
EDGE_HOURS = {0, 5}     # 00시대(막차), 05시대(첫차)는 경고


@lru_cache(maxsize=8)
def _kr_holidays(year: int) -> dict:
    # 노동절(근로자의 날)은 관공서 휴일이 아니라 대중교통은 평일 시간표로 다닌다
    return {d: n for d, n in holidays.country_holidays("KR", years=year).items() if "노동절" not in n and "근로자" not in n}


def is_day_off(d: date) -> bool:
    """주말 또는 공휴일(대체 휴일 포함). 대중교통은 이런 날 '휴일 시간표'로 다닌다."""
    return d.weekday() >= 5 or d in _kr_holidays(d.year)


def _runs_at(vehicle_name: str, when: datetime, kind: str = "BUS") -> bool:
    """노선 이름과 종류로 그 시각에 다니는지 대략 판단한다. 카카오 응답은 시간대를 고려하지 않아서
    낮에도 심야버스가, 새벽에도 지하철이, 주말·공휴일에도 평일 전용 버스가 섞여 온다."""
    h = when.hour
    weekend = is_day_off(when.date())  # 공휴일도 주말과 똑같이 취급
    if "심야" in vehicle_name:
        return h >= 23 or h < 5
    if "평일" in vehicle_name and weekend:
        return False
    if re.search(r"주말|휴일", vehicle_name) and not weekend:
        return False
    off = SUBWAY_OFF if kind == "SUBWAY" else BUS_OFF
    return not (off[0] <= h < off[1])


def _usable_names(step: dict, when: datetime) -> list[str]:
    names = [v["name"] for v in (step["properties"].get("vehicles") or [])]
    names = list(dict.fromkeys(names))  # 중복 제거, 순서 유지
    kind = step["properties"].get("type", "BUS")
    return [n for n in names if _runs_at(n, when, kind)]


def _step_times(route: dict, depart: datetime) -> list[datetime]:
    """각 구간을 타기 시작하는 대략의 시각 (출발 시각 + 앞 구간들의 소요 시간)."""
    times, t = [], depart
    for step in route.get("steps", []):
        times.append(t)
        t += timedelta(seconds=step["properties"].get("time", 0))
    return times


def _route_usable(route: dict, depart: datetime) -> bool:
    """버스·지하철 구간마다, 그 구간을 탈 시각에 다니는 노선이 하나라도 있어야 쓸 수 있는 경로다."""
    for step, at in zip(route.get("steps", []), _step_times(route, depart)):
        p = step["properties"]
        if p.get("type") != "WALKING" and p.get("vehicles") and not _usable_names(step, at):
            return False
    return True


def _step_text(step: dict, when: datetime) -> str:
    p = step["properties"]
    minutes = max(1, round(p.get("time", 0) / 60))
    kind = p.get("type")
    stops = p.get("stops") or []
    if kind == "WALKING":
        return f"도보 {minutes}분: {p.get('guidance', '')}"
    names = _usable_names(step, when)
    label = "지하철" if kind == "SUBWAY" else "버스" if kind == "BUS" else kind
    if kind == "BUS" and names:
        line = "/".join(names[:4]) + ("번 등" if len(names) > 4 else "번")
    else:
        line = names[0] if names else ""
    ride = f"{stops[0]['name']} → {stops[-1]['name']}, {len(stops) - 1}정거장" if len(stops) >= 2 else ""
    return f"{label} {line} ({ride}, {minutes}분)".replace("(, ", "(")


def _walk_split(route: dict, start, end) -> tuple[int, int]:
    """카카오 totalTime에는 들어 있지만 구간 목록에는 없는 '처음·마지막 도보' 시간(초).
    빠진 시간 전체를 출발지→첫 탑승 지점, 마지막 하차 지점→목적지 직선거리 비율로 나눈다."""
    steps = route.get("steps", [])
    gap = route["properties"].get("totalTime", 0) - sum(s["properties"].get("time", 0) for s in steps)
    if gap <= 0 or not steps:
        return 0, 0
    first_pts = (steps[0].get("path") or {}).get("points") or []
    last_pts = (steps[-1].get("path") or {}).get("points") or []
    if not first_pts or not last_pts:
        return gap // 2, gap - gap // 2
    a = _meters(start, tuple(first_pts[0]))
    b = _meters(tuple(last_pts[-1]), end)
    first = round(gap * a / (a + b)) if a + b > 0 else gap // 2
    return first, gap - first


def _meters(p: tuple[float, float], q: tuple[float, float]) -> float:
    dy = (q[1] - p[1]) * 111_000
    dx = (q[0] - p[0]) * 111_000 * math.cos(math.radians((p[1] + q[1]) / 2))
    return math.hypot(dx, dy)


def _depart_time(route: dict, depart_at, arrive_by, buffer_min: int, now: datetime) -> datetime:
    """경로별 출발 시각: 출발 시각을 정했으면 그대로, 도착 시각을 정했으면 거꾸로 계산, 둘 다 없으면 지금."""
    if arrive_by:
        total = timedelta(seconds=route["properties"].get("totalTime", 0))
        return arrive_by - total - timedelta(minutes=buffer_min)
    return depart_at or now


def transit_routes(
    start: tuple[float, float],
    end: tuple[float, float],
    depart_at: datetime | None = None,
    arrive_by: datetime | None = None,
    buffer_min: int = 0,
    limit: int = 3,
) -> dict:
    """대중교통 경로를 빠른 순으로 limit개 돌려준다. 시간은 분 단위.
    - 카카오 응답은 시간대를 고려하지 않으므로, 경로마다 실제로 탈 시각을 계산해서
      그 시각에 안 다니는 노선(낮의 심야버스, 주말의 평일 전용 버스 등)이 끼면 뺀다.
    - 빠른 경로만 고르면 환승이 다 많을 수 있어서, 환승이 가장 적은 경로는 항상 포함한다."""
    now = datetime.now(config.TIMEZONE)
    # 다른 시간대(UTC 등)로 온 시각이면 strftime 글자가 어긋나므로 내 시간대로 맞춘다
    depart_at = depart_at.astimezone(config.TIMEZONE) if depart_at else None
    arrive_by = arrive_by.astimezone(config.TIMEZONE) if arrive_by else None
    data = _get(
        "/v2/routing/publictraffic",
        {"start_x": start[0], "start_y": start[1], "end_x": end[0], "end_y": end[1]},
    )
    usable = []
    for r in data.get("routes", []):
        depart = _depart_time(r, depart_at, arrive_by, buffer_min, now)
        walk_first, _ = _walk_split(r, start, end)
        # 첫 탑승은 걸어간 뒤라서, 노선 운행 여부도 그 시각 기준으로 본다
        if _route_usable(r, depart + timedelta(seconds=walk_first)):
            usable.append((r, depart))
    usable.sort(key=lambda rd: rd[0]["properties"].get("totalTime", 0))

    picked = usable[:limit]
    if usable and limit > 0:
        fewest = min(usable, key=lambda rd: (rd[0]["properties"].get("transfers", 0), rd[0]["properties"].get("totalTime", 0)))
        if fewest not in picked:
            picked = picked[: limit - 1] + [fewest]

    out = []
    for r, depart in picked:
        p = r["properties"]
        arrive = depart + timedelta(seconds=p.get("totalTime", 0))
        walk_first, walk_last = _walk_split(r, start, end)
        timed = list(zip(r.get("steps", []), _step_times(r, depart + timedelta(seconds=walk_first))))
        steps = [_step_text(s, at) for s, at in timed]
        all_stops = [st["properties"].get("stops") or [] for st, _ in timed]
        if walk_first >= 30 and all_stops and all_stops[0]:
            steps.insert(0, f"도보 약 {max(1, round(walk_first / 60))}분: 출발지 → {all_stops[0][0]['name']}")
        if walk_last >= 30 and all_stops and all_stops[-1]:
            steps.append(f"도보 약 {max(1, round(walk_last / 60))}분: {all_stops[-1][-1]['name']}에서 내려 목적지까지")
        edge = any(
            at.hour in EDGE_HOURS and not all("심야" in n for n in _usable_names(s, at))
            for s, at in timed
            if s["properties"].get("type") != "WALKING" and s["properties"].get("vehicles")
        )
        legs = []
        for st, at in timed:
            sp = st["properties"]
            stops = sp.get("stops") or []
            points = (st.get("path") or {}).get("points") or []
            legs.append({
                "type": sp.get("type"),
                "label": _step_text(st, at),
                "names": _usable_names(st, at),
                "stop": stops[0]["name"] if stops else "",
                "next_stop": stops[1]["name"] if len(stops) > 1 else None,
                "stops_ahead": [x["name"] for x in stops[1:4]],
                "end_stop": stops[-1]["name"] if len(stops) > 1 else None,
                "x": points[0][0] if points else None,
                "y": points[0][1] if points else None,
                "offset_sec": int((at - depart).total_seconds()),
            })
        out.append({
            "type": p.get("type"),
            "total_min": round(p.get("totalTime", 0) / 60),
            "transfers": p.get("transfers", 0),
            "fare": _fare(p.get("fare", {})),
            "leave_at": depart.strftime("%Y-%m-%d %H:%M"),
            "arrive_at": arrive.strftime("%Y-%m-%d %H:%M"),
            "minutes_until_leave": int((depart - now).total_seconds() // 60),  # 음수면 이미 늦음
            "steps": steps,
            **({"warning": "첫차·막차 시간대라 실제로 다니는지 카카오맵에서 확인 필요"} if edge else {}),
            "_legs": legs,  # 실시간 정보 조회용 (tools에서 쓰고 지움)
        })
    return {"map_url": data.get("properties", {}).get("landingURL"), "routes": out}
