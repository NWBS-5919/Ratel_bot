"""아침 브리핑: 오늘 일정 + 남은 할 일을 모아 벌꿀오소리가 정리해 준다."""
import asyncio
import json
import logging
from datetime import datetime, time, timedelta

from ..core import config, storage
from ..core.plan import load_plan
from ..domains.life import tools as life
from ..domains.life import weather
from ..domains.schedule import gcal
from ..domains.stock import finnhub
from ..domains.stock import tools as stock
from . import digest

log = logging.getLogger(__name__)

PROMPT = """아래 데이터로 오늘 아침 브리핑을 써 줘. 네가 쓴 글이 그대로 전송되니 브리핑 본문만 써 (머리말·메모 없이).
순서: 인사 한 줄 → 오늘 날씨(우산 필요하면 꼭) → 오늘 일정(시간순) → 어제부터 온 중요 메일(mails: 보낸 사람·요약·할 일, 마감 가까운 것 먼저) → 마감 임박 공모전·대외활동(opportunities: 3일 안 마감, 제목·D-day·링크, 자격 확인 필요면 표시) → 간밤 미국장(stocks: 지수 ETF 등락 한 줄, 보유 종목 중 크게 움직인 것과 전체 손익, 관련 뉴스는 한국어로 한 줄씩 — 영어 제목을 그대로 쓰지 마) → 할 일(마감 지난 것, 오늘 마감 먼저) → 자기개발 → 오늘 날짜가 적힌 캡처 → 오늘을 위한 한 줄 조언.
captures는 사용자가 예전에 캡처해 둔 것 중 오늘 날짜가 적힌 것이야. "11/20에 캡처해 둔 ○○ 오늘이야"처럼 왜 캡처했는지(reason)와 함께 알려 줘.
같은 내용이 이미 일정에 있으면 캡처는 한 번만 짧게 언급해.
자기개발: plan_connected가 true면 시스템 프롬프트의 [계획](노션에서 읽은 휴학 계획)을 보고 '자기개발' 칸을 써.
  - 오늘 할 일 1~3개: 오늘 날짜(today)나 이번 주에 해당하는 일, 지금 단계·레벨에서 아직 체크 안 된 할 일·공부 중 오늘 할 것. 노션에 적힌 표현 그대로 짧게.
  - 다음 마감 한 줄: 노션에 적힌 가장 가까운 날짜까지 D-day (예: "Lv.2 스위프 합류까지 D-11").
  - 노션 계획에 없는 일은 지어내지 마. 오늘 할 게 안 보이면 "지금 단계: ○○"만 한 줄로. plan_connected가 false면 이 칸은 통째로 빼.
데이터에 없는 일정이나 할 일은 절대 지어내지 마. 일정이 없으면 없다고 말해.
캘린더 오류 메모가 있으면 마지막에 짧게 알려 줘. weather에 error가 있으면 날씨는 한 줄로 '못 가져왔다'고만 말해.

데이터:
{data}
"""


async def gather(now: datetime | None = None) -> dict:
    now = now or datetime.now(config.TIMEZONE)
    start = datetime.combine(now.date(), time.min, tzinfo=config.TIMEZONE)
    calendar_note = None
    try:
        events = await asyncio.to_thread(gcal.list_events, start, start + timedelta(days=1))
    except gcal.CalendarNotConfigured as e:
        events, calendar_note = [], str(e)
    except Exception as e:
        log.exception("캘린더 조회 실패")
        events, calendar_note = [], f"캘린더 조회 실패: {e}"

    today = now.date().isoformat()
    todos = await asyncio.to_thread(storage.list_todos)
    for t in todos:
        t["overdue"] = bool(t["due"] and t["due"] < today)
        t["due_today"] = t["due"] == today
    captures = await asyncio.to_thread(storage.captures_for_date, today)
    weather_today = await asyncio.to_thread(_today_weather, now)
    since = (now - timedelta(hours=24)).isoformat(timespec="minutes")
    mails = [
        {k: m[k] for k in ("account", "sender", "subject", "summary", "action", "deadline")}
        for m in await asyncio.to_thread(storage.recent_mails, since, True)
    ]
    stocks = await asyncio.to_thread(_stocks)
    opportunities = [
        {k: o[k] for k in ("kind", "title", "org", "deadline", "eligible", "eligibility", "url")}
        for o in await asyncio.to_thread(digest.due_soon, now)
    ]
    return {"today": today, "weather": weather_today, "events": events, "todos": todos, "captures": captures,
            "mails": mails, "opportunities": opportunities, "stocks": stocks, "calendar_note": calendar_note,
            "plan_connected": bool(load_plan())}   # 노션 계획을 읽어 왔는지 (내용은 시스템 프롬프트의 [계획]에 있다)


NEWS_PER_HOLDING = 2


def _stocks() -> dict | None:
    """간밤 미국장: 지수 ETF + 보유 종목 손익 + 종목 뉴스(종목당 2개) + 시장 뉴스. 키나 보유 종목이 없으면 None."""
    if not config.FINNHUB_API_KEY:
        return None
    try:
        out = {"index_etfs": stock.stock_quote(config.STOCK_INDEX_SYMBOLS)["quotes"]}
        if storage.list_holdings():
            pf = stock.portfolio()
            out["holdings"] = pf.get("holdings", [])
            out["total"] = pf.get("total")
            day = stock.ny_now().date()
            news = {}
            for h in pf.get("holdings", []):
                if h.get("market") == "US":
                    items = finnhub.company_news(h["symbol"], day - timedelta(days=1), day, NEWS_PER_HOLDING)
                    if items:
                        news[h["symbol"]] = [n["headline"] for n in items]
            out["holding_news"] = news
        out["market_news"] = [n["headline"] for n in finnhub.market_news(limit=5)]
        return out
    except Exception as e:
        log.warning("브리핑 주식 정보 실패: %s", e)
        return {"error": str(e)}


def _today_weather(now: datetime) -> dict:
    """오늘 07~23시 날씨 (최근 위치 → 집 기준). 실패해도 브리핑은 나가야 해서 오류는 글로만 남긴다."""
    try:
        picked = life.current_or_home(life.WEATHER_LOCATION_MAX_AGE_MIN)
        if not picked:
            return {"error": "기준 위치가 없어요 (.env에 HOME_ADDRESS를 넣어 주세요)"}
        spot, label = picked
        day = now.replace(hour=7, minute=0, second=0, microsecond=0)
        w = weather.forecast(spot["y"], spot["x"], max(now, day), now.replace(hour=23, minute=0, second=0, microsecond=0))
        w.pop("hourly", None)
        return {"place": label, **w}
    except Exception as e:
        log.warning("브리핑 날씨 조회 실패: %s", e)
        return {"error": str(e)}


def fallback_text(data: dict) -> str:
    """모델 호출이 실패해도 브리핑은 나가도록 하는 단순 버전."""
    lines = [f"좋은 아침이에요. 오늘은 {data['today']}이에요."]
    w = data.get("weather") or {}
    if w and "error" not in w:
        lines.append(f"날씨: {w.get('sky', '')} {w.get('temp_min')}~{w.get('temp_max')}° · 강수확률 최대 {w.get('max_pop')}% · 우산 {w['umbrella']}")
    lines += ["", "[오늘 일정]"]
    if data["events"]:
        for ev in data["events"]:
            when = "종일" if ev["all_day"] else ev["start"][11:16]
            lines.append(f"- {when} {ev['title']}")
    else:
        lines.append("- 없음")
    lines += ["", "[할 일]"]
    if data["todos"]:
        for t in data["todos"]:
            tag = " (마감 지남!)" if t["overdue"] else " (오늘 마감)" if t["due_today"] else ""
            due = f" ~{t['due']}" if t["due"] else ""
            lines.append(f"- #{t['id']} {t['title']}{due}{tag}")
    else:
        lines.append("- 없음")
    if data.get("captures"):
        lines += ["", "[오늘 날짜가 적힌 캡처]"]
        for c in data["captures"]:
            lines.append(f"- 캡처 #{c['id']} {c['time'] + ' ' if c['time'] else ''}{c['title']} ({c['reason']})")
    if data.get("mails"):
        lines += ["", "[어제부터 온 중요 메일]"]
        for m in data["mails"]:
            due = f" (~{m['deadline']})" if m["deadline"] else ""
            lines.append(f"- [{m['account']}] {m['sender'].split('<')[0].strip()}: {m['summary']}{due}")
    if data.get("opportunities"):
        lines += ["", "[마감 임박 공모전·대외활동]"]
        for o in data["opportunities"]:
            lines.append(f"- ~{o['deadline']} [{o['kind']}] {o['title']} {o['url']}")
    st = data.get("stocks") or {}
    if st.get("holdings"):
        lines += ["", "[간밤 미국장 · 보유 종목]"]
        for h in st["holdings"]:
            if h.get("day_pct") is not None:
                lines.append(f"- {h['name']} ({h['symbol']}) {h['day_pct']:+.2f}%")
        if st.get("total"):
            lines.append(f"전체 손익: {st['total']['profit_pct']:+.2f}% (₩{st['total']['profit']:+,})")
    if data["calendar_note"]:
        lines += ["", f"참고: {data['calendar_note']}"]
    return "\n".join(lines)


async def build_briefing(agent) -> str:
    data = await gather()
    try:
        text = await agent.write(PROMPT.format(data=json.dumps(data, ensure_ascii=False, indent=2)))
        return text or fallback_text(data)
    except Exception:
        log.exception("브리핑 생성 실패 → 기본 형식으로 전송")
        return fallback_text(data)
