"""기상청 날씨: 위경도 → 격자 → 시간별 예보 + 우산 판단.

- 초단기예보(getUltraSrtFcst): 앞으로 6시간, 매시 30분 발표(45분쯤 나옴). 가까운 시간은 이게 더 정확하다.
- 단기예보(getVilageFcst): 약 3일, 02·05·08·11·14·17·20·23시 발표(10분쯤 뒤 나옴). 강수확률(POP)은 여기만 있다.
- 두 예보를 시간별로 합치되, 겹치는 시간은 초단기 값을 우선한다.
키: 공공데이터포털 '기상청_단기예보 ((구)_동네예보) 조회서비스' 활용신청 (DATA_GO_KR_API_KEY 그대로 사용).
"""
import json
import logging
import math
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timedelta

from ...core import config

log = logging.getLogger(__name__)

BASE = "https://apis.data.go.kr/1360000/VilageFcstInfoService_2.0"
VILAGE_HOURS = (2, 5, 8, 11, 14, 17, 20, 23)
CACHE_SEC = 600  # 같은 격자·같은 발표분은 10분 동안 다시 부르지 않는다

PTY = {"0": "", "1": "비", "2": "비/눈", "3": "눈", "4": "소나기", "5": "빗방울", "6": "빗방울눈날림", "7": "눈날림"}
SKY = {"1": "맑음", "3": "구름많음", "4": "흐림"}

UMBRELLA_POP = 60   # 강수확률 이 이상이면 우산
FOLDING_POP = 40    # 이 이상이면 접이식 우산 권장 (30%는 흐린 날 흔한 값이라 제외)


class WeatherNotConfigured(Exception):
    pass


class WeatherError(Exception):
    pass


# ---------- 위경도 → 기상청 격자 (Lambert Conformal Conic, 기상청 공식 변환식) ----------

def to_grid(lat: float, lon: float) -> tuple[int, int]:
    re, grid = 6371.00877, 5.0
    slat1, slat2, olon, olat, xo, yo = 30.0, 60.0, 126.0, 38.0, 43, 136
    d = math.pi / 180.0
    re /= grid
    slat1, slat2, olon, olat = slat1 * d, slat2 * d, olon * d, olat * d
    sn = math.log(math.cos(slat1) / math.cos(slat2)) / math.log(
        math.tan(math.pi * 0.25 + slat2 * 0.5) / math.tan(math.pi * 0.25 + slat1 * 0.5))
    sf = math.tan(math.pi * 0.25 + slat1 * 0.5) ** sn * math.cos(slat1) / sn
    ro = re * sf / math.tan(math.pi * 0.25 + olat * 0.5) ** sn
    ra = re * sf / math.tan(math.pi * 0.25 + lat * d * 0.5) ** sn
    theta = lon * d - olon
    if theta > math.pi:
        theta -= 2 * math.pi
    if theta < -math.pi:
        theta += 2 * math.pi
    theta *= sn
    return int(ra * math.sin(theta) + xo + 0.5), int(ro - ra * math.cos(theta) + yo + 0.5)


# ---------- 발표 시각 ----------

def ultra_base(now: datetime) -> datetime:
    """초단기예보: 매시 30분 발표, 45분부터 조회 가능."""
    t = now - timedelta(minutes=45)
    return t.replace(minute=30, second=0, microsecond=0)


def vilage_base(now: datetime) -> datetime:
    """단기예보: 02·05·…·23시 발표, 10분 뒤부터 조회 가능."""
    t = now - timedelta(minutes=10)
    for h in reversed(VILAGE_HOURS):
        if t.hour >= h:
            return t.replace(hour=h, minute=0, second=0, microsecond=0)
    prev = t - timedelta(days=1)
    return prev.replace(hour=23, minute=0, second=0, microsecond=0)


# ---------- 호출 ----------

_cache: dict = {}


def _get(op: str, base: datetime, nx: int, ny: int, rows: int) -> list[dict]:
    if not config.DATA_GO_KR_API_KEY:
        raise WeatherNotConfigured("날씨 기능이 꺼져 있어요. .env에 DATA_GO_KR_API_KEY를 넣어 주세요.")
    key = (op, base.strftime("%Y%m%d%H%M"), nx, ny)
    hit = _cache.get(key)
    if hit and _time.time() - hit[0] < CACHE_SEC:
        return hit[1]
    params = {
        "serviceKey": config.DATA_GO_KR_API_KEY, "pageNo": 1, "numOfRows": rows, "dataType": "JSON",
        "base_date": base.strftime("%Y%m%d"), "base_time": base.strftime("%H%M"), "nx": nx, "ny": ny,
    }
    url = f"{BASE}/{op}?{urllib.parse.urlencode(params)}"
    try:
        with urllib.request.urlopen(url, timeout=10) as r:
            raw = r.read().decode("utf-8")
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")
        if "NOT_REGISTERED" in body:
            raise WeatherNotConfigured(
                "기상청 날씨 API가 이 키로 활용신청되지 않았어요. data.go.kr에서 "
                "'기상청_단기예보 ((구)_동네예보) 조회서비스'를 활용신청해 주세요."
            ) from e
        raise WeatherError(f"기상청 API 오류 HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise WeatherError(f"기상청 API 연결 실패: {e}") from e
    try:
        data = json.loads(raw)
    except json.JSONDecodeError as e:  # 키 오류 등은 XML로 올 때가 있다
        raise WeatherError(f"기상청 응답을 읽지 못했어요: {raw[:120]}") from e
    header = data.get("response", {}).get("header", {})
    if header.get("resultCode") != "00":
        raise WeatherError(f"기상청 API 오류: {header.get('resultMsg', '알 수 없음')}")
    items = data["response"]["body"]["items"]["item"]
    _cache[key] = (_time.time(), items)
    return items


def _rain_mm(value: str) -> float:
    """'강수없음' → 0, '1mm 미만' → 0.5, '1.0mm' → 1.0, '30.0~50.0mm' → 30.0, '50.0mm 이상' → 50.0"""
    if not value or "없음" in value or value == "0":
        return 0.0
    if "미만" in value:
        return 0.5
    num = value.replace("mm", "").replace("이상", "").split("~")[0].strip()
    try:
        return float(num)
    except ValueError:
        return 0.0


def hourly(lat: float, lon: float, now: datetime | None = None) -> list[dict]:
    """[{time, temp, sky, rain_type, rain_mm, pop}] 시간순. pop은 단기예보에만 있어서 가까운 시간도 단기 값으로 채운다."""
    now = now or datetime.now(config.TIMEZONE)
    nx, ny = to_grid(lat, lon)
    by_time: dict[str, dict] = {}

    def put(item, field, value):
        t = f"{item['fcstDate']}{item['fcstTime']}"
        by_time.setdefault(t, {})[field] = value

    for it in _get("getVilageFcst", vilage_base(now), nx, ny, 1500):  # 발표당 약 1,050개라 넉넉히
        cat, v = it["category"], it["fcstValue"]
        if cat == "TMP":
            put(it, "temp", float(v))
        elif cat == "SKY":
            put(it, "sky", SKY.get(v, v))
        elif cat == "PTY":
            put(it, "rain_type", PTY.get(v, v))
        elif cat == "PCP":
            put(it, "rain_mm", _rain_mm(v))
        elif cat == "POP":
            put(it, "pop", int(v))
    try:  # 초단기는 실패해도 단기만으로 충분하다
        for it in _get("getUltraSrtFcst", ultra_base(now), nx, ny, 60):
            cat, v = it["category"], it["fcstValue"]
            if cat == "T1H":
                put(it, "temp", float(v))
            elif cat == "SKY":
                put(it, "sky", SKY.get(v, v))
            elif cat == "PTY":
                put(it, "rain_type", PTY.get(v, v))
            elif cat == "RN1":
                put(it, "rain_mm", _rain_mm(v))
    except (WeatherError, WeatherNotConfigured):
        log.warning("초단기예보 조회 실패 → 단기예보만 사용", exc_info=True)

    out = []
    for t in sorted(by_time):
        when = datetime.strptime(t, "%Y%m%d%H%M").replace(tzinfo=config.TIMEZONE)
        row = by_time[t]
        out.append({
            "time": when.strftime("%Y-%m-%d %H:%M"),
            "temp": row.get("temp"),
            "sky": row.get("sky", ""),
            "rain_type": row.get("rain_type", ""),
            "rain_mm": row.get("rain_mm", 0.0),
            "pop": row.get("pop"),
        })
    return out


def summarize(rows: list[dict], start: datetime, end: datetime) -> dict:
    """start~end 사이(시작 시각이 걸친 시간 포함) 예보를 요약하고 우산이 필요한지 판단한다."""
    lo = start.replace(minute=0, second=0, microsecond=0)
    picked = [r for r in rows if lo.strftime("%Y-%m-%d %H:%M") <= r["time"] <= end.strftime("%Y-%m-%d %H:%M")]
    if not picked:
        return {"error": "그 시간대 예보가 없어요. 기상청 예보는 약 3일 뒤까지만 있어요."}
    temps = [r["temp"] for r in picked if r["temp"] is not None]
    pops = [r["pop"] for r in picked if r["pop"] is not None]
    wet = [r for r in picked if r["rain_type"]]
    max_pop = max(pops) if pops else None
    if wet or (max_pop is not None and max_pop >= UMBRELLA_POP):
        umbrella = "필요"
    elif max_pop is not None and max_pop >= FOLDING_POP:
        umbrella = "접이식 권장"
    else:
        umbrella = "필요 없음"
    return {
        "from": picked[0]["time"],
        "to": picked[-1]["time"],
        "temp_min": min(temps) if temps else None,
        "temp_max": max(temps) if temps else None,
        "max_pop": max_pop,
        "rain_hours": [f"{r['time'][11:16]} {r['rain_type']}" + (f" {r['rain_mm']}mm" if r["rain_mm"] else "") for r in wet],
        "sky": max((r["sky"] for r in picked if r["sky"]), key=[r["sky"] for r in picked].count, default=""),
        "umbrella": umbrella,
        "hourly": [
            f"{r['time'][11:16]} {r['temp']}° {r['rain_type'] or r['sky']}" + (f" 강수확률 {r['pop']}%" if r["pop"] is not None else "")
            for r in picked
        ],
    }


def forecast(lat: float, lon: float, start: datetime, end: datetime) -> dict:
    return summarize(hourly(lat, lon), start, end)
