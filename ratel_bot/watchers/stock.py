"""보유 종목 급변 알림 (감시형): 미국 정규장 동안 몇 분마다 시세를 보고, 전일 종가 대비 등락이
STOCK_ALERT_PCT 단계(기본 ±5%, ±10%)를 넘으면 알린다. 단계·방향마다 하루 한 번.

감시는 코드가 하고, Claude는 뉴스를 보고 '왜 움직였는지'를 두세 줄로 쓰는 데만 쓴다 (알림 1건에 1번).
미국장은 한국 시간 밤~새벽이라 알림 금지 시간이면 소리 없이 온다.
"""
import asyncio
import json
import logging
from datetime import datetime, timedelta

from ..core import config, storage
from ..domains.stock import finnhub
from ..domains.stock import tools as stock

log = logging.getLogger(__name__)

PROMPT = """{user}의 보유 종목이 크게 움직였어. 텔레그램 알림을 짧게 써 줘 (마크다운 없이, 4~6줄).
네가 쓴 글이 그대로 전송되니 본문만 써.
순서: 종목·등락률·현재가 한 줄 → 왜 움직였는지 뉴스 근거로 한두 줄 (뉴스에 근거가 없으면 "뚜렷한 뉴스는 아직 안 보여") → 내 평가손익 한 줄.
뉴스는 영어라도 한국어로 풀어 써. 사라·팔라는 말하지 마.

데이터:
{data}
"""


def level_for(pct: float | None) -> float | None:
    """등락률이 넘은 가장 큰 단계 (방향 포함). 예: -6.2% → -5.0"""
    if pct is None:
        return None
    hit = [t for t in config.STOCK_ALERT_PCT if abs(pct) >= t]
    if not hit:
        return None
    return max(hit) * (1 if pct > 0 else -1)


class StockWatcher:
    def __init__(self, agent, send):
        self.agent = agent
        self.send = send

    async def check(self, now: datetime | None = None) -> list[str]:
        if not config.FINNHUB_API_KEY or not stock.us_market_open(now):
            return []
        day = stock.ny_now(now).date().isoformat()
        alerted = []
        for h in storage.list_holdings():
            if h["market"] != "US":
                continue
            try:
                q = await asyncio.to_thread(finnhub.quote, h["symbol"])
            except finnhub.StockError as e:
                log.warning("시세 조회 실패 %s: %s", h["symbol"], e)
                continue
            level = level_for(q["pct"])
            if level is None or storage.stock_alert_sent(h["symbol"], day, level):
                continue
            text = await self.compose(h, q, now)
            await self.send(text, False)
            # 더 낮은 단계도 보낸 걸로 기록 (10% 알림 뒤에 5% 알림이 또 오지 않게)
            for t in config.STOCK_ALERT_PCT:
                if t <= abs(level):
                    storage.mark_stock_alert(h["symbol"], day, t * (1 if level > 0 else -1))
            alerted.append(f"{h['symbol']}:{level:+g}")
            log.info("급변 알림: %s %+.2f%%", h["symbol"], q["pct"])
        return alerted

    async def compose(self, h: dict, q: dict, now: datetime | None = None) -> str:
        today = stock.ny_now(now).date()
        try:
            news = await asyncio.to_thread(finnhub.company_news, h["symbol"], today - timedelta(days=2), today, 5)
        except finnhub.StockError:
            news = []
        data = {"holding": {k: h[k] for k in ("symbol", "name", "quantity")}, "quote": q, "news": news,
                "my_profit": stock._profit(h, q["price"], stock._fx_or_none() if h.get("cost_krw") else None)}
        try:
            text = await self.agent.write(PROMPT.format(
                user=config.USER_NAME, data=json.dumps(data, ensure_ascii=False, indent=2)), max_tokens=800)
            if text:
                return text
        except Exception:
            log.exception("급변 알림 문장 생성 실패 → 기본 형식")
        return fallback_text(h, q, news)


def fallback_text(h: dict, q: dict, news: list[dict]) -> str:
    arrow = "📈" if (q["pct"] or 0) > 0 else "📉"
    lines = [f"{arrow} {h['name']} ({h['symbol']}) {q['pct']:+.2f}% · ${q['price']:,.2f}"]
    if news:
        lines.append(f"최근 뉴스: {news[0]['headline']}")
    p = stock._profit(h, q["price"], stock._fx_or_none() if h.get("cost_krw") else None)
    if "profit_krw" in p:
        lines.append(f"내 손익: {p['profit_pct']:+.1f}% (₩{p['profit_krw']:+,}, {h['quantity']:g}주)")
    elif "profit_pct" in p:
        lines.append(f"내 손익: {p['profit_pct']:+.1f}% ({h['quantity']:g}주)")
    return "\n".join(lines)
