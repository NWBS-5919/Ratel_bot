"""life 분야: 길찾기(카카오) + 버스·지하철 실시간 도착."""
from datetime import datetime, timedelta

from ...core import config, storage
from . import kakao, realtime, weather

DESCRIPTION = "길찾기, 대중교통 경로, 몇 시에 나가야 하는지, 장소·가게 찾기, 현재 위치, 날씨·비·우산"

PROMPT = """길찾기:
- "어디에 몇 시까지 가야 해", "어떻게 가?" 같은 질문은 plan_transit으로 실제 경로를 찾아서 답해.
- 시각 표현을 꼭 넘겨: "~까지", "~시 약속", "~시에 거기서 만나"는 arrive_by, "~시에 나갈 거야", "~시 출발"은 depart_at. 시각 말이 없으면 둘 다 생략(지금 출발). "7시"처럼 오전/오후가 애매하면 지금 시각과 상황으로 판단하고, 그래도 애매하면 물어봐.
- 출발지를 말하지 않았으면 origin 없이 호출해 (최근 보낸 위치 사용). 위치가 없다는 오류가 오면 📎 → 위치로 보내 달라고 하거나 출발지를 물어봐.
- 답은 이렇게: 몇 시까지 출발해야 하는지 먼저, 그다음 추천 경로 1개를 단계별로(노선 번호, 타는 곳 → 내리는 곳, 환승), 마지막에 더 빠르거나 환승이 적은 대안 1개를 한 줄로. 총 소요 시간·요금·카카오맵 링크(map_url)도 붙여.
- 각 경로의 leave_at(출발)·arrive_at(도착)을 그대로 써. minutes_until_leave가 음수면 이미 늦었다고 먼저 알려 주고, 시각 없이 다시 조회해서 지금 출발하면 언제 도착하는지 말해.
- 도착지가 사용자가 말한 곳과 다르거나 애매해 보이면 other_destination_candidates를 보여 주고 확인해.
- "강남역 근처 이자카야", "회기역 카페"처럼 가게 종류만 말했으면 고른 가게 이름을 분명히 밝히고, 다른 후보도 같이 보여 주면서 바꿀지 물어봐.
- 주소가 검색되지 않으면 근처 건물 이름이나 정확한 도로명 주소를 물어봐.
- steps의 처음·마지막 도보(출발지 → 정류장, 내려서 목적지까지)도 빠뜨리지 말고 말해. 목적지가 역·정류장이 아닐 때 특히 중요해.
- 경로에 warning이 있으면 그 경로를 추천할 때 막차·첫차를 확인하라고 꼭 말해. warning 없는 경로가 있으면 그쪽을 우선 추천해도 돼.
- 경로에 realtime(실시간 도착 정보)이 있으면 꼭 활용해:
  - 각 버스·열차의 summary 문장이 '실제로 어떤 차를 타게 되는지'의 정답이야. 네가 다시 계산하지 말고 summary를 기준으로 말해.
  - 첫 탑승은 "떡전교앞에서 420번, 걸어서 4분인데 3분 후 차는 놓치고 15분 후 차 타면 돼"처럼 알려 줘. 탈 수 있는 차가 곧 오면 "지금 바로 나가"라고 해. (어림값)이면 "쯤"을 붙여.
  - 버스 여러 노선이 같은 구간에 있으면 가장 빨리 탈 수 있는 노선을 골라 줘.
  - is_transfer인 구간은 시간이 지나면 바뀌니 "참고로"라고 붙여 짧게만.
  - next_is_last_bus, last_train이 있으면 막차라고 꼭 말해. 좌석(seats_next)이 있으면 같이 알려 줘.
  - error나 missing이 있으면 실시간 정보가 없다고만 짧게 말하고 예상 시간으로 안내해.
- 예상 소요 시간이라 실제와 다를 수 있다는 점은 짧게 한 번만 말해.

날씨:
- "비 와?", "내일 날씨", "우산 챙겨야 돼?" 같은 질문은 get_weather로 기상청 예보를 보고 답해. 시간대를 넘겨: "내일 오후"면 내일 12:00~18:00, "저녁"이면 18:00~22:00, 말이 없으면 생략(지금부터 12시간).
- 장소를 말하지 않았으면 place 없이 호출해 (최근 위치 → 집 순서로 씀).
- 답은 결론 먼저: 우산 필요 여부(umbrella) → 비 오는 시간(rain_hours) → 기온 범위. 시간별 목록(hourly)은 물어볼 때만 자세히.
- 길찾기와 같이 물으면 이동하는 시간대의 날씨를 같이 알려 줘."""

ERRORS = (kakao.KakaoNotConfigured, kakao.KakaoError, weather.WeatherNotConfigured, weather.WeatherError)

TOOLS = [
    {
        "name": "plan_transit",
        "description": (
            "대중교통(버스·지하철) 경로와 출발 시각을 찾는다. 빠른 순으로 최대 3개 경로를 준다. "
            "origin을 생략하면 사용자가 텔레그램으로 보낸 최근 위치를 출발지로 쓴다. "
            "시각을 주면 그 시각에 다니는 노선만 고른다(심야·평일 전용 버스 등 걸러 냄). 둘 다 없으면 지금 출발 기준."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "destination": {"type": "string", "description": "도착지 장소명이나 주소, 예: '강남역', '경희대 국제캠퍼스'"},
                "origin": {"type": "string", "description": "출발지 장소명이나 주소. 현재 위치에서 출발이면 생략"},
                "arrive_by": {
                    "type": "string",
                    "description": "이 시각까지 도착해야 함 YYYY-MM-DDTHH:MM. '7시까지', '7시 약속', '7시에 강남역에서 만나' 등",
                },
                "depart_at": {
                    "type": "string",
                    "description": "이 시각에 출발함 YYYY-MM-DDTHH:MM. '7시에 나갈 거야', '7시 출발' 등. arrive_by와 함께 쓰지 않는다",
                },
            },
            "required": ["destination"],
        },
    },
    {
        "name": "get_weather",
        "description": (
            "기상청 예보로 시간대 날씨를 본다: 시간별 기온·하늘·강수형태·강수확률, 비 오는 시간, 우산 필요 여부. "
            "약 3일 뒤까지만 예보가 있다. place를 생략하면 최근 보낸 위치, 없으면 집 주소 기준."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "place": {"type": "string", "description": "장소명이나 주소, 예: '강남역'. 현재 위치·집이면 생략"},
                "start": {"type": "string", "description": "시작 YYYY-MM-DDTHH:MM (생략하면 지금)"},
                "end": {"type": "string", "description": "끝 YYYY-MM-DDTHH:MM (생략하면 시작부터 12시간)"},
            },
        },
    },
]

REALTIME_WINDOW_MIN = 20  # 출발까지 이 시간 안쪽일 때만 실시간 도착 정보를 붙인다
WEATHER_LOCATION_MAX_AGE_MIN = 12 * 60  # 날씨는 격자(5km)가 넓어서 좀 오래된 위치도 쓸 만하다


def _parse_time(value: str | None) -> datetime | None:
    if not value:
        return None
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return t.astimezone(config.TIMEZONE) if t.tzinfo else t.replace(tzinfo=config.TIMEZONE)


def current_or_home(max_age_min: int) -> tuple[dict, str] | None:
    """최근 위치(max_age_min분 이내) → 없으면 .env의 집 주소. ({x, y}, 설명) 또는 None."""
    loc = storage.recent_location(max_age_min)
    if loc:
        return {"x": loc["lon"], "y": loc["lat"]}, f"보내 준 현재 위치 ({loc['age_min']}분 전)"
    if config.HOME_ADDRESS:
        found = kakao.search_place(config.HOME_ADDRESS, size=1)
        if found:
            return found[0], f"집 ({config.HOME_ADDRESS})"
    return None


def route_between(start: dict, start_label: str, destination: str,
                  deadline: datetime | None = None, leave: datetime | None = None) -> dict:
    """출발 좌표가 정해진 뒤의 길찾기. 대화(plan_transit)와 나가기 전 알림(watchers/outing)이 같이 쓴다."""
    # 도착지: 출발지 근처 기준으로 검색 (거리가 같이 나와 엉뚱한 지점을 걸러 내기 쉬움)
    candidates = kakao.search_place(destination, near=(start["x"], start["y"]), size=3)
    if not candidates:
        return {"error": f"도착지 '{destination}'를 찾지 못했어요."}
    end = candidates[0]
    if deadline:
        leave = None  # 도착 시각이 우선

    # 경로: 경로마다 실제로 탈 시각 기준으로 그때 안 다니는 노선을 거른다
    result = kakao.transit_routes(
        (start["x"], start["y"]), (end["x"], end["y"]),
        depart_at=leave, arrive_by=deadline, buffer_min=config.TRANSIT_BUFFER_MIN,
    )
    base = {
        "origin": start_label,
        "destination": f"{end['name']} ({end['address']})",
        "_end": {"x": end["x"], "y": end["y"]},  # 날씨 조회용 (대화 응답에서는 지움)
    }
    if not result["routes"]:
        return {**base, "error": "대중교통 경로가 없어요. 너무 가깝거나(도보 거리) 그 시간대에 다니는 노선이 없을 수 있어요."}

    # 실시간 도착 정보: 곧 출발하는 경우만 (먼 미래의 '지금 도착 정보'는 의미 없음)
    has_realtime = bool(config.DATA_GO_KR_API_KEY or config.SEOUL_SUBWAY_API_KEY)
    for r in result["routes"]:
        legs = r.pop("_legs", [])
        if not has_realtime:
            continue
        if r["minutes_until_leave"] > REALTIME_WINDOW_MIN:
            r["realtime"] = f"출발까지 {r['minutes_until_leave']}분 남아 생략 (출발 직전에 다시 물어보면 실시간 정보를 줄 수 있음)"
            continue
        r["realtime"] = realtime.annotate_legs(legs, lead_min=max(0, r["minutes_until_leave"]))

    return {
        **base,
        "other_destination_candidates": [f"{c['name']} ({c['address']})" for c in candidates[1:]],
        "time_basis": (
            f"{deadline:%m/%d %H:%M}까지 도착 ({config.TRANSIT_BUFFER_MIN}분 여유)" if deadline
            else f"{leave:%m/%d %H:%M} 출발" if leave else "지금 출발"
        ),
        "note": "소요 시간은 카카오 기준 예상치라 실제 배차·대기 시간에 따라 달라질 수 있어요.",
        **result,
    }


def plan_transit(
    destination: str, origin: str | None = None, arrive_by: str | None = None, depart_at: str | None = None
) -> dict:
    # 출발지: 말로 준 장소 > 최근에 보낸 위치
    if origin:
        found = kakao.search_place(origin, size=1)
        if not found:
            return {"error": f"출발지 '{origin}'를 찾지 못했어요."}
        start = found[0]
        start_label = f"{start['name']} ({start['address']})"
    else:
        loc = storage.recent_location(config.LOCATION_MAX_AGE_MIN)
        if not loc:
            return {
                "error": "출발지를 몰라요. 최근 위치가 없거나 오래됐어요.",
                "hint": "사용자에게 텔레그램 📎 → 위치로 현재 위치를 보내 달라고 하거나, 출발지를 물어봐. "
                        "프로필에 집·학교가 있으면 그걸 origin으로 써도 되는지 물어봐도 돼.",
            }
        start = {"x": loc["lon"], "y": loc["lat"]}
        start_label = f"보내 준 현재 위치 ({loc['age_min']}분 전)"

    out = route_between(start, start_label, destination, _parse_time(arrive_by), _parse_time(depart_at))
    out.pop("_end", None)
    return out


def get_weather(place: str | None = None, start: str | None = None, end: str | None = None) -> dict:
    if place:
        found = kakao.search_place(place, size=1)
        if not found:
            return {"error": f"'{place}'를 찾지 못했어요."}
        spot, label = found[0], f"{found[0]['name']} ({found[0]['address']})"
    else:
        picked = current_or_home(WEATHER_LOCATION_MAX_AGE_MIN)
        if not picked:
            return {
                "error": "어디 날씨인지 몰라요. 최근 위치도 집 주소(.env HOME_ADDRESS)도 없어요.",
                "hint": "장소를 물어보거나 📎 → 위치를 보내 달라고 해.",
            }
        spot, label = picked
    t0 = _parse_time(start) or datetime.now(config.TIMEZONE)
    t1 = _parse_time(end) or t0 + timedelta(hours=12)
    return {"place": label, **weather.forecast(spot["y"], spot["x"], t0, t1)}


HANDLERS = {
    "plan_transit": lambda a: plan_transit(a["destination"], a.get("origin"), a.get("arrive_by"), a.get("depart_at")),
    "get_weather": lambda a: get_weather(a.get("place"), a.get("start"), a.get("end")),
}
