"""Finnhub (미국 주식 시세·뉴스). 무료 키: finnhub.io 가입 → Dashboard의 API key → .env FINNHUB_API_KEY
무료 요금제는 분당 60회, 미국 주식 위주. 같은 요청은 잠깐 캐시해서 호출을 아낀다.
"""
import json
import time as _time
import urllib.error
import urllib.parse
import urllib.request
from datetime import date, datetime

from ...core import config

BASE = "https://finnhub.io/api/v1"
QUOTE_CACHE_SEC = 60     # 시세는 1분
NEWS_CACHE_SEC = 900     # 뉴스는 15분


class StockNotConfigured(Exception):
    pass


class StockError(Exception):
    pass


_cache: dict = {}


def _get(path: str, params: dict):
    if not config.FINNHUB_API_KEY:
        raise StockNotConfigured("주식 시세가 꺼져 있어요. finnhub.io에서 무료 키를 받아 .env의 FINNHUB_API_KEY에 넣어 주세요.")
    key = (path, tuple(sorted(params.items())))
    ttl = QUOTE_CACHE_SEC if path == "/quote" else NEWS_CACHE_SEC
    hit = _cache.get(key)
    if hit and _time.time() - hit[0] < ttl:
        return hit[1]
    url = f"{BASE}{path}?{urllib.parse.urlencode(params)}"
    req = urllib.request.Request(url, headers={"X-Finnhub-Token": config.FINNHUB_API_KEY})
    try:
        with urllib.request.urlopen(req, timeout=10) as r:
            data = json.loads(r.read().decode("utf-8"))
    except urllib.error.HTTPError as e:
        if e.code == 401:
            raise StockNotConfigured("Finnhub 키가 맞지 않아요. .env의 FINNHUB_API_KEY를 확인해 주세요.") from e
        if e.code == 403:
            raise StockError("이 정보는 Finnhub 무료 요금제로 볼 수 없어요.") from e
        if e.code == 429:
            raise StockError("Finnhub 호출 한도(분당 60회)를 넘었어요. 잠시 뒤에 다시 물어봐 주세요.") from e
        raise StockError(f"Finnhub 오류 HTTP {e.code}") from e
    except (urllib.error.URLError, TimeoutError) as e:
        raise StockError(f"Finnhub 연결 실패: {e}") from e
    _cache[key] = (_time.time(), data)
    return data


def quote(symbol: str) -> dict:
    """현재가·전일 대비. 장이 닫혀 있으면 마지막 거래일 기준."""
    q = _get("/quote", {"symbol": symbol.upper()})
    if not q or not q.get("c"):  # 없는 종목이면 0으로 온다
        raise StockError(f"'{symbol}' 시세를 찾지 못했어요. 미국 종목 티커(예: NVDA)인지 확인해 주세요.")
    return {
        "symbol": symbol.upper(),
        "price": q["c"],
        "change": q.get("d"),
        "pct": q.get("dp"),
        "prev_close": q.get("pc"),
        "high": q.get("h"),
        "low": q.get("l"),
        "as_of": datetime.fromtimestamp(q.get("t") or 0, tz=config.TIMEZONE).strftime("%Y-%m-%d %H:%M"),
    }


def _news_items(rows: list, limit: int) -> list[dict]:
    out, seen = [], set()
    for n in sorted(rows or [], key=lambda x: x.get("datetime", 0), reverse=True):
        head = (n.get("headline") or "").strip()
        if not head or head in seen:
            continue
        seen.add(head)
        out.append({
            "headline": head,
            "summary": (n.get("summary") or "")[:300],
            "source": n.get("source", ""),
            "time": datetime.fromtimestamp(n.get("datetime", 0), tz=config.TIMEZONE).strftime("%m/%d %H:%M"),
            "url": n.get("url", ""),
        })
        if len(out) >= limit:
            break
    return out


def company_news(symbol: str, start: date, end: date, limit: int = 5) -> list[dict]:
    rows = _get("/company-news", {"symbol": symbol.upper(), "from": start.isoformat(), "to": end.isoformat()})
    return _news_items(rows, limit)


def market_news(limit: int = 8) -> list[dict]:
    return _news_items(_get("/news", {"category": "general"}), limit)
