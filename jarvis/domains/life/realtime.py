"""실시간 도착 정보: 서울 버스, 경기 버스(공공데이터포털), 수도권 지하철(서울 열린데이터광장).

카카오 경로의 각 구간(탑승 정류장 좌표·이름, 다음 정류장, 노선 이름)을 받아서
그 정류장·그 방향·그 노선의 '다음 차 / 다다음 차' 도착 정보를 찾아 준다.
실시간 정보는 실패해도 길찾기 자체는 돼야 하므로, 여기서 나는 오류는 결과에 메모만 남긴다.
"""
import json
import re
import urllib.error
import urllib.parse
import urllib.request

from ...core import config

# 카카오 노선 이름 → 서울 지하철 실시간 API의 subwayId
SUBWAY_IDS = {
    "1호선": "1001", "2호선": "1002", "3호선": "1003", "4호선": "1004", "5호선": "1005",
    "6호선": "1006", "7호선": "1007", "8호선": "1008", "9호선": "1009",
    "중앙선": "1061", "경의중앙선": "1063", "공항철도": "1065", "경춘선": "1067",
    "수인분당선": "1075", "신분당선": "1077", "경강선": "1081", "우이신설선": "1092",
    "서해선": "1093", "GTX-A": "1032",
}


class RealtimeError(RuntimeError):
    pass


def _get_json(url: str, secret: str) -> dict:
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            text = r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        raise RealtimeError(f"HTTP {e.code}") from e
    except urllib.error.URLError as e:
        raise RealtimeError(f"연결 실패: {e.reason}") from e
    try:
        return json.loads(text)
    except json.JSONDecodeError as e:
        # 공공데이터포털은 키 오류를 XML로 돌려줄 때가 있다
        msg = re.search(r"<returnAuthMsg>(.*?)</returnAuthMsg>|<errMsg>(.*?)</errMsg>", text)
        detail = next((g for g in msg.groups() if g), "") if msg else text[:120].replace(secret, "***")
        raise RealtimeError(f"응답 해석 실패: {detail}") from e


def _data_go_kr(url: str, params: dict) -> dict:
    key = config.DATA_GO_KR_API_KEY
    return _get_json(f"{url}?{urllib.parse.urlencode({'serviceKey': key, **params})}", key)


def _base_name(name: str) -> str:
    """'왕십리(성동구청)' → '왕십리', 'N13(심야)' → 'N13'"""
    return re.sub(r"\(.*?\)", "", str(name)).strip()


# ---------- 서울 버스 ----------

def _seoul_bus(x: float, y: float, route_names: list[str], next_stop: str | None) -> dict | None:
    body = _data_go_kr(
        "http://ws.bus.go.kr/api/rest/stationinfo/getStationByPos",
        {"tmX": x, "tmY": y, "radius": 150, "resultType": "json"},
    ).get("msgBody") or {}
    stations = sorted(body.get("itemList") or [], key=lambda s: float(s.get("dist", 9e9)))
    wanted = {_base_name(n) for n in route_names}
    for st in stations[:4]:
        items = (_data_go_kr(
            "http://ws.bus.go.kr/api/rest/stationinfo/getStationByUid",
            {"arsId": st["arsId"], "resultType": "json"},
        ).get("msgBody") or {}).get("itemList") or []
        hits = [it for it in items if _base_name(it.get("rtNm", "")) in wanted]
        if not hits:
            continue
        # 같은 정류장에 양방향이 섞여 있으면 카카오가 알려 준 다음 정류장과 맞는 쪽을 쓴다
        if next_stop:
            same_dir = [it for it in hits if it.get("nxtStn") and _base_name(it["nxtStn"]) == _base_name(next_stop)]
            hits = same_dir or hits
        return {
            "source": "서울",
            "stop": f"{st['stationNm']} ({st['arsId']})",
            "buses": [
                {
                    "route": it["rtNm"],
                    "next": it.get("arrmsg1", ""),
                    "after": it.get("arrmsg2", ""),
                    "next_sec": _seoul_sec(it, 1),
                    "after_sec": _seoul_sec(it, 2),
                    "first_last": f"{_hhmm(it.get('firstTm'))}~{_hhmm(it.get('lastTm'))}",
                    **({"next_is_last_bus": True} if str(it.get("isLast1")) == "1" else {}),
                }
                for it in hits
            ],
        }
    return None


def _seoul_sec(item: dict, n: int) -> int | None:
    """서울 API의 남은 시간(초). '곧 도착'은 0, 정보 없음·운행종료는 None."""
    msg = item.get(f"arrmsg{n}", "")
    if "곧 도착" in msg:
        return 0
    m = re.match(r"(?:(\d+)분)?(?:(\d+)초)?후", msg.replace(" ", ""))
    if m and (m.group(1) or m.group(2)):
        return int(m.group(1) or 0) * 60 + int(m.group(2) or 0)
    return None


def _hhmm(raw) -> str:
    digits = re.sub(r"\D", "", str(raw or ""))[:4]
    return f"{digits[:2]}:{digits[2:]}" if len(digits) == 4 else "?"


# ---------- 경기 버스 ----------

def _gg_list(resp: dict, key: str) -> list:
    body = (resp.get("response") or {}).get("msgBody") or {}
    value = body.get(key) or []
    return value if isinstance(value, list) else [value]


def _gg_bus(x: float, y: float, route_names: list[str]) -> dict | None:
    stations = _gg_list(_data_go_kr(
        "https://apis.data.go.kr/6410000/busstationservice/v2/getBusStationAroundListv2",
        {"x": x, "y": y, "format": "json"},
    ), "busStationAroundList")
    stations = sorted(stations, key=lambda s: float(s.get("distance", 9e9)))
    wanted = {_base_name(n) for n in route_names}
    for st in stations[:4]:
        if float(st.get("distance", 0)) > 200:
            break
        arrivals = _gg_list(_data_go_kr(
            "https://apis.data.go.kr/6410000/busarrivalservice/v2/getBusArrivalListv2",
            {"stationId": st["stationId"], "format": "json"},
        ), "busArrivalList")
        hits = [a for a in arrivals if _base_name(a.get("routeName", "")) in wanted]
        if not hits:
            continue
        return {
            "source": "경기",
            "stop": f"{st['stationName']} ({str(st.get('mobileNo', '')).strip()})",
            "buses": [_gg_bus_info(a) for a in hits],
        }
    return None


def _gg_bus_info(a: dict) -> dict:
    def msg(n):
        t, loc = a.get(f"predictTime{n}"), a.get(f"locationNo{n}")
        return f"{t}분후[{loc}번째 전]" if t not in ("", None) else "도착 정보 없음"

    def sec(n):
        t = a.get(f"predictTime{n}")
        return int(t) * 60 if t not in ("", None) else None

    info = {"route": str(a.get("routeName")), "next": msg(1), "after": msg(2), "next_sec": sec(1), "after_sec": sec(2)}
    if a.get("remainSeatCnt1") not in ("", None, -1, "-1"):
        info["seats_next"] = a["remainSeatCnt1"]  # 광역버스 남은 좌석
    if a.get("flag") == "STOP":
        info["next"] = "운행 중지"
    return info


def bus_arrivals(x: float, y: float, route_names: list[str], next_stop: str | None = None) -> dict | None:
    """서울 정류장에서 먼저 찾고, 없으면 경기 정류장에서 찾는다 (서울 정류장에 서는 경기 버스도 여기서 잡힘)."""
    found = _seoul_bus(x, y, route_names, next_stop)
    if found:
        return found
    return _gg_bus(x, y, route_names)


# ---------- 지하철 ----------

SEC_PER_STATION = 120  # "[N]번째 전역"을 시간으로 바꿀 때 역 사이 평균 2분으로 본다


def _subway_rows(name: str) -> list[dict]:
    key = config.SEOUL_SUBWAY_API_KEY
    url = f"http://swopenapi.seoul.go.kr/api/subway/{key}/json/realtimeStationArrival/0/40/" + urllib.parse.quote(name)
    rows = _get_json(url, key).get("realtimeArrivalList") or []
    if not rows and name.endswith("역"):  # '서울역' → '서울'
        rows = _get_json(
            f"http://swopenapi.seoul.go.kr/api/subway/{key}/json/realtimeStationArrival/0/40/" + urllib.parse.quote(name[:-1]),
            key,
        ).get("realtimeArrivalList") or []
    return rows


def _subway_sec(row: dict) -> tuple[int | None, bool]:
    """(남은 초, 대략값 여부). barvlDt가 있으면 그대로, 없으면 안내 문구로 어림한다."""
    try:
        v = int(row.get("barvlDt") or 0)
    except ValueError:
        v = 0
    if v > 0:
        return v, False
    msg = (row.get("arvlMsg2") or "").replace(" ", "")
    m = re.match(r"(?:(\d+)분)?(?:(\d+)초)?후", msg)
    if m and (m.group(1) or m.group(2)):
        return int(m.group(1) or 0) * 60 + int(m.group(2) or 0), False
    m = re.match(r"\[(\d+)\]번째전역", msg)
    if m:
        return int(m.group(1)) * SEC_PER_STATION, True
    if msg.startswith("전역"):  # 전역 도착/진입/출발
        return {"전역출발": 60, "전역도착": 90}.get(msg[:4], 120), True
    if any(w in msg for w in ("도착", "진입", "출발")):  # 이 역에 도착·진입 중
        return 0, True
    return None, True


def _direction_rows(rows: list[dict], stops_ahead: list[str], end_station: str | None, line_id: str | None) -> list[dict]:
    """같은 역의 양방향 열차 중 우리가 갈 방향만 남긴다.
    1) '성수행 - 상왕십리방면'의 방면(=다음 역)이 카카오 경로의 다음 역들 중에 있으면 그 방향
    2) 급행 경로는 카카오가 안 서는 역을 빼서 1)이 안 맞을 수 있다 → 역 ID 순서로 판단
       (열차의 다음 역 ID statnTid가 현재 역 ID보다 큰지 작은지 = 도착역 쪽인지)"""
    ahead = {_base_name(n) for n in stops_ahead if n}
    by_name = [r for r in rows if r.get("trainLineNm", "").split("-")[-1].strip().removesuffix("방면") in ahead]
    if by_name:
        return by_name
    if not end_station:
        return rows
    try:
        dest = [r for r in _subway_rows(_base_name(end_station)) if not line_id or r.get("subwayId") == line_id]
        if not dest:
            return rows
        cur_id, dest_id = int(rows[0]["statnId"]), int(dest[0]["statnId"])
        want = (dest_id > cur_id) - (dest_id < cur_id)
        by_id = [r for r in rows if ((int(r["statnTid"]) > int(r["statnId"])) - (int(r["statnTid"]) < int(r["statnId"]))) == want]
        return by_id or rows
    except (KeyError, ValueError, RealtimeError):
        return rows


def subway_arrivals(station: str, line: str, stops_ahead: list[str], end_station: str | None = None) -> dict | None:
    if not config.SEOUL_SUBWAY_API_KEY:
        return None
    name = _base_name(station)
    line_id = SUBWAY_IDS.get(_base_name(line))
    rows = [r for r in _subway_rows(name) if not line_id or r.get("subwayId") == line_id]
    if not rows:
        return None
    rows = _direction_rows(rows, stops_ahead, end_station, line_id)

    timed = []
    for r in rows:
        sec, approx = _subway_sec(r)
        timed.append((r, sec, approx))
    timed.sort(key=lambda t: (t[1] is None, t[1] or 0))
    return {
        "source": "지하철",
        "stop": f"{name}역 {line}",
        "trains": [
            {
                "bound": r.get("trainLineNm", ""),
                "message": r.get("arvlMsg2", ""),
                "sec": sec,
                **({"approx": True} if approx and sec is not None else {}),
                **({"express": r["btrainSttus"]} if r.get("btrainSttus") not in ("일반", None, "") else {}),
                **({"last_train": True} if str(r.get("lstcarAt")) == "1" else {}),
            }
            for r, sec, approx in timed[:3]
        ],
        "updated": timed[0][0].get("recptnDt"),
    }


# ---------- 경로에 붙이기 ----------

def _bus_summary(b: dict, reach_min: int) -> str:
    """모델이 잘못 해석하지 않게 '어떤 차를 타게 되는지'를 문장으로 만들어 둔다."""
    r = f"{b['route']}번"
    if b.get("catchable") == "next":
        return f"{r}: 다음 차({b['next']}) 탈 수 있음"
    if b.get("catchable") == "after":
        return f"{r}: 다음 차({b['next']})는 놓침(정류장까지 {reach_min}분), 그다음 차({b['after']}) 탈 수 있음"
    if b.get("next_sec") is not None:
        return f"{r}: 다음 차({b['next']})는 놓침(정류장까지 {reach_min}분), 그다음 차는 도착 정보 없음({b['after']})"
    return f"{r}: 지금은 도착 예정 정보 없음({b['next']})"


def _train_summary(trains: list[dict], reach_min: int) -> str:
    ok = next((t for t in trains if t.get("catchable")), None)
    missed = [t for t in trains if t.get("catchable") is False]
    if ok:
        when = f"약 {round(ok['sec'] / 60)}분 후" + (" (어림값)" if ok.get("approx") else "")
        head = f"{len(missed)}대는 놓치고 " if missed else ""
        return f"역까지 {reach_min}분: {head}{ok['bound']} 열차({ok['message']}, {when}) 탈 수 있음"
    if missed:
        return f"역까지 {reach_min}분: 지금 보이는 열차는 다 놓침, 그다음 열차 정보는 아직 없음(보통 몇 분 간격으로 옴)"
    return "도착 예정 정보 없음"


def _catchable(arrival: dict, reach_sec: int) -> str | None:
    """정류장·역에 도착하는 시각(reach_sec) 이후에 오는 첫 차를 고른다."""
    for label, sec in (("next", arrival.get("next_sec")), ("after", arrival.get("after_sec"))):
        if sec is not None and sec >= reach_sec:
            return label
    return None


def annotate_legs(
    legs: list[dict], lead_min: int = 0,
    max_reach_min: int = 25, max_transfer_reach_min: int = 10,
) -> list[dict]:
    """각 버스·지하철 구간에 실시간 도착 정보를 붙인다.
    lead_min: 지금부터 출발까지 남은 분. 정류장에 닿을 때까지 max_reach_min분 넘게 남은 구간은
    지금의 실시간 정보가 의미 없어서 건너뛴다."""
    out = []
    for leg in legs:
        if leg["type"] not in ("BUS", "SUBWAY"):
            continue
        if leg.get("x") is None:
            out.append({"leg": leg["label"], "missing": "탑승 위치 좌표가 없어 실시간 정보 생략"})
            continue
        # offset_sec = 출발부터 이 구간을 타는 지점까지 걸리는 시간 (처음 걷는 시간 포함, kakao에서 계산)
        reach_min = lead_min + round(leg["offset_sec"] / 60)
        is_transfer = any(o.get("is_transfer") is not None for o in out)
        info = {"leg": leg["label"], "reach_in_min": reach_min, "is_transfer": is_transfer}
        if reach_min > (max_transfer_reach_min if is_transfer else max_reach_min):
            info["skipped"] = "도착까지 오래 남아 실시간 정보 생략"
            out.append(info)
            continue
        try:
            if leg["type"] == "BUS":
                found = bus_arrivals(leg["x"], leg["y"], leg["names"], leg.get("next_stop"))
                if found:
                    for b in found["buses"]:
                        b["catchable"] = _catchable(b, reach_min * 60)
                        b["summary"] = _bus_summary(b, reach_min)
            else:
                found = subway_arrivals(
                    leg["stop"], leg["names"][0] if leg["names"] else "", leg.get("stops_ahead", []), leg.get("end_stop")
                )
                if found:
                    for t in found["trains"]:
                        t["catchable"] = None if t["sec"] is None else t["sec"] >= reach_min * 60
                    found["summary"] = _train_summary(found["trains"], reach_min)
            info.update(found or {"missing": "이 정류장·역의 실시간 정보를 찾지 못함"})
        except RealtimeError as e:
            info["error"] = str(e)
        out.append(info)
    return out
