"""달러/원 환율 (Frankfurter: 유럽중앙은행 기준, 하루 한 번 갱신, 키 필요 없음). 1시간 캐시.
Finnhub 환율은 유료라 쓰지 않는다. 증권사 환율과 조금 다를 수 있다.
"""
import json
import time as _time
import urllib.error
import urllib.request

from .finnhub import StockError

URL = "https://api.frankfurter.dev/v1/latest?base=USD&symbols=KRW"
CACHE_SEC = 3600
_cache: dict = {}


def usd_krw() -> float:
    hit = _cache.get("rate")
    if hit and _time.time() - hit[0] < CACHE_SEC:
        return hit[1]
    try:
        with urllib.request.urlopen(URL, timeout=10) as r:
            rate = float(json.loads(r.read().decode("utf-8"))["rates"]["KRW"])
    except (urllib.error.URLError, TimeoutError, KeyError, ValueError) as e:
        if hit:  # 실패하면 오래된 값이라도 쓴다
            return hit[1]
        raise StockError(f"환율을 가져오지 못했어요: {e}") from e
    _cache["rate"] = (_time.time(), rate)
    return rate
