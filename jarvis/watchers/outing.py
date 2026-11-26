"""나가기 전 알림 (감시형): 장소가 있는 캘린더 일정 → 출발 시각 + 날씨 + 우산.

몇 분마다(OUTING_CHECK_MIN) 앞으로 LOOKAHEAD 안의 일정을 보고, 일정마다 두 번 알린다.
- notice: 출발 OUTING_NOTICE_MIN분 전. 출발 시각, 추천 경로, 이동하는 동안 날씨, 우산.
- go:     출발 OUTING_GO_MIN분 전. 버스·지하철 실시간 도착 정보로 "지금 나가".
감시·계산은 코드가 하고, Claude는 마지막에 문장만 쓴다. Claude가 실패해도 기본 형식으로 보낸다.

출발지: 최근 위치(OUTING_ORIGIN_MAX_AGE_MIN분 이내) → 없으면 집(HOME_ADDRESS).
둘 다 없으면 출발 시각 계산 없이 일정 OUTING_NOTICE_MIN + NO_ROUTE_EXTRA_MIN분 전에 날씨만 알린다.
"""
import asyncio
import json
import logging
import time as _time
from datetime import datetime, timedelta

from ..core import config, storage
from ..domains.life import tools as life
from ..domains.life import weather
from ..domains.schedule import gcal

log = logging.getLogger(__name__)

LOOKAHEAD = timedelta(hours=5)   # 이 안에 시작하는 일정만 본다 (이동 2시간 + 알림 1시간 + 여유)
PLAN_TTL_SEC = 30 * 60           # 경로 계산 결과를 이 시간 동안 재사용 (카카오 호출 아끼기)
NO_ROUTE_EXTRA_MIN = 30          # 출발지를 모를 때는 이만큼 더 일찍 알린다
WALK_LEAVE_MIN = 15              # 대중교통 경로가 없을 만큼 가까우면 이만큼 전에 나간다고 본다
LATE_GRACE_MIN = 5               # 출발 시각이 이만큼 지나도 아직 'go' 알림을 보낸다

PROMPT = """{user}에게 보낼 '나가기 전 알림'을 써 줘. 텔레그램 메시지라 짧게, 마크다운 없이.
네가 쓴 글이 그대로 {user}에게 전송돼. 메시지 본문만 써. "아래가 메시지야" 같은 머리말이나 데이터에 대한 메모는 쓰지 마.
데이터가 서로 안 맞아 보이면 메시지 끝에 "(시각 정보가 이상하면 캘린더를 확인해 줘)"라고 한 줄만 붙여.
단계: {stage_desc}
순서: 일정(제목·시각·장소) → 몇 시에 나가야 하는지(남은 시간) → 추천 경로 한 줄 → 날씨와 우산 → (있으면) 주의할 점.
- 우산은 weather.umbrella를 그대로 따르고, 비 오는 시간(rain_hours)이 있으면 같이 말해.
- route.realtime의 summary가 있으면 "몇 분 후 오는 몇 번 타면 돼"처럼 써. 다시 계산하지 마.
- route가 없거나 error면 그 이유(route_note)를 한 줄로 말하고 날씨 위주로 써.
- minutes_until_leave가 0 이하면 이미 나갈 시간이 지났다고 먼저 말해.
- 데이터에 없는 건 지어내지 마.

데이터:
{data}
"""

STAGE_DESC = {
    "notice": "출발 약 1시간 전 미리 알림. route가 있으면 마지막에 '출발 10분 전에 실시간 버스·지하철 정보로 다시 알려 줄게'라고 한 줄 붙여 (물어볼 필요 없음)",
    "go": "출발 직전 알림. 실시간 도착 정보로 지금 나가야 하는지 분명하게",
    "late": "알림 시각을 이미 지나서 처음 보내는 알림. 늦었으면 늦었다고 먼저",
}


def _event_key(ev: dict) -> str:
    return f"{ev.get('id') or ev['title']}|{ev['start']}"


def _when(value: str) -> datetime:
    """항상 내 시간대로. UTC('Z')로 온 시각을 그대로 두면 출발 시각 글자가 9시간 어긋난다."""
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return t.astimezone(config.TIMEZONE) if t.tzinfo else t.replace(tzinfo=config.TIMEZONE)


class OutingWatcher:
    def __init__(self, agent, send):
        """send: async (text, urgent) -> None"""
        self.agent = agent
        self.send = send
        self._plans: dict[str, tuple[float, dict]] = {}

    # ---------- 계산 (동기, 스레드에서 실행) ----------

    def plan(self, ev: dict, now: datetime, fresh: bool = False) -> dict:
        """{leave, route, route_note, weather, origin} — leave는 출발해야 하는 시각."""
        key = _event_key(ev)
        cached = self._plans.get(key)
        if cached and not fresh and _time.time() - cached[0] < PLAN_TTL_SEC:
            return cached[1]

        start, end = _when(ev["start"]), _when(ev["end"])
        out: dict = {"route": None, "route_note": None, "origin": None}
        weather_spot = None
        picked = life.current_or_home(config.OUTING_ORIGIN_MAX_AGE_MIN)
        if not picked:
            out["route_note"] = "출발지를 몰라서 출발 시각은 계산하지 못했어요 (위치를 보내거나 .env에 HOME_ADDRESS를 넣어 주세요)"
            out["leave"] = start - timedelta(minutes=config.TRANSIT_BUFFER_MIN + NO_ROUTE_EXTRA_MIN)
            out["no_origin"] = True
        else:
            origin, label = picked
            out["origin"] = label
            try:
                r = life.route_between(origin, label, ev["location"], deadline=start)
            except Exception as e:  # 카카오 오류여도 날씨 알림은 나가야 한다
                log.warning("나가기 전 알림 경로 계산 실패: %s", e)
                r = {"error": f"경로 계산 실패: {e}"}
            weather_spot = r.pop("_end", None)
            if r.get("routes"):
                best = r["routes"][0]
                out["route"] = {k: best.get(k) for k in
                                ("leave_at", "arrive_at", "total_min", "transfers", "fare", "steps",
                                 "minutes_until_leave", "realtime", "warning")}
                out["route"]["destination"] = r.get("destination")
                out["route"]["map_url"] = r.get("map_url")
                out["leave"] = _when(best["leave_at"].replace(" ", "T"))
            else:
                out["route_note"] = r.get("error", "경로를 찾지 못했어요")
                out["leave"] = start - timedelta(minutes=config.TRANSIT_BUFFER_MIN + WALK_LEAVE_MIN)

        # 날씨: 도착지 기준, 나가는 시각부터 일정이 끝날 때까지
        try:
            spot = weather_spot or (picked[0] if picked else None)
            if not spot:
                found = life.kakao.search_place(ev["location"], size=1)
                spot = found[0] if found else None
            if spot:
                w_end = max(end, start + timedelta(hours=1))
                w = weather.forecast(spot["y"], spot["x"], min(out["leave"], start), w_end)
                if len(w.get("hourly", [])) > 8:  # 긴 일정은 시간별 목록을 빼서 프롬프트를 줄인다
                    w.pop("hourly")
                out["weather"] = w
            else:
                out["weather"] = {"error": "장소를 찾지 못해 날씨를 못 봤어요"}
        except Exception as e:
            log.warning("나가기 전 알림 날씨 조회 실패: %s", e)
            out["weather"] = {"error": str(e)}

        self._plans[key] = (_time.time(), out)
        return out

    # ---------- 판단 ----------

    def due_stage(self, ev: dict, plan: dict, sent: set[str], now: datetime) -> str | None:
        """지금 보낼 알림 단계. 없으면 None."""
        start, leave = _when(ev["start"]), plan["leave"]
        if now >= start:
            return None
        go_ok = not plan.get("no_origin") and plan.get("route") is not None
        if go_ok and "go" not in sent and leave - timedelta(minutes=config.OUTING_GO_MIN) <= now <= leave + timedelta(minutes=LATE_GRACE_MIN):
            return "go"
        if "notice" not in sent and "go" not in sent:
            if now >= leave - timedelta(minutes=config.OUTING_NOTICE_MIN):
                return "late" if now > leave else "notice"
        return None

    # ---------- 실행 ----------

    async def check(self, now: datetime | None = None) -> list[str]:
        """한 번 확인. 보낸 알림의 '일정 제목:단계' 목록을 돌려준다 (테스트·로그용)."""
        now = now or datetime.now(config.TIMEZONE)
        try:
            events = await asyncio.to_thread(gcal.list_events, now, now + LOOKAHEAD)
        except gcal.CalendarNotConfigured:
            return []
        sent_log = []
        for ev in events:
            if ev["all_day"] or not (ev.get("location") or "").strip():
                continue
            if _when(ev["start"]) <= now:
                continue
            key = _event_key(ev)
            sent = storage.outing_stages(key)
            if "go" in sent:  # 이 일정 알림은 끝남
                continue
            plan = await asyncio.to_thread(self.plan, ev, now)
            stage = self.due_stage(ev, plan, sent, now)
            if not stage:
                continue
            if stage == "go":  # 실시간 도착 정보를 붙이려고 지금 기준으로 다시 계산
                plan = await asyncio.to_thread(self.plan, ev, now, True)
            text = await self.compose(ev, plan, stage, now)
            await self.send(text, stage == "go")
            # go까지 갈 수 없는 일정(출발지 모름·도보·이미 늦음)은 이 알림으로 끝낸다
            final = stage in ("go", "late") or plan.get("no_origin") or plan.get("route") is None
            storage.mark_outing(key, "notice" if stage == "late" else stage, *(["go"] if final else []))
            sent_log.append(f"{ev['title']}:{stage}")
            log.info("나가기 전 알림 보냄: %s (%s)", ev["title"], stage)
        return sent_log

    async def compose(self, ev: dict, plan: dict, stage: str, now: datetime) -> str:
        data = {
            "now": now.strftime("%Y-%m-%d %H:%M"),
            "event": {"title": ev.get("title"), "location": ev.get("location"),
                  "start": _when(ev["start"]).strftime("%Y-%m-%d %H:%M"),
                  "end": _when(ev["end"]).strftime("%Y-%m-%d %H:%M")},
            "leave_at": plan["leave"].strftime("%Y-%m-%d %H:%M"),
            "minutes_until_leave": int((plan["leave"] - now).total_seconds() // 60),
            "origin": plan.get("origin"),
            "route": plan.get("route"),
            "route_note": plan.get("route_note"),
            "weather": plan.get("weather"),
        }
        try:
            text = await self.agent.write(PROMPT.format(
                user=config.USER_NAME, stage_desc=STAGE_DESC[stage],
                data=json.dumps(data, ensure_ascii=False, indent=2, default=str),
            ), max_tokens=1500)
            if text:
                return text
        except Exception:
            log.exception("나가기 전 알림 문장 생성 실패 → 기본 형식")
        return fallback_text(data, stage)


def fallback_text(data: dict, stage: str) -> str:
    ev = data["event"]
    head = "🚶 지금 나갈 시간이에요" if stage == "go" else "⏰ 나가기 전 알림"
    lines = [head, f"{ev['title']} · {ev['start'][11:16]} · {ev['location']}"]
    mins = data["minutes_until_leave"]
    if data.get("route"):
        r = data["route"]
        lines.append(f"출발 {data['leave_at'][11:16]}" + (f" ({mins}분 남음)" if mins > 0 else " (출발 시각 지남!)"))
        lines.append(f"경로: {r['total_min']}분, 환승 {r['transfers']}번 · " + " → ".join(r.get("steps") or [])[:200])
    elif data.get("route_note"):
        lines.append(data["route_note"])
    w = data.get("weather") or {}
    if w and "error" not in w:
        lines.append(f"날씨: {w.get('sky', '')} {w.get('temp_min')}~{w.get('temp_max')}° · 강수확률 최대 {w.get('max_pop')}% · 우산 {w['umbrella']}")
        if w.get("rain_hours"):
            lines.append("비: " + ", ".join(w["rain_hours"]))
    elif w.get("error"):
        lines.append(f"날씨 정보 없음: {w['error']}")
    return "\n".join(lines)
