"""schedule 분야: 구글 캘린더 일정 + 할 일."""
from datetime import date, datetime, time, timedelta

from ...core import approval, config, storage
from . import gcal

DESCRIPTION = "캘린더 일정 조회·등록·삭제·시간 변경, 할 일 추가·완료·삭제·조회, 마감"

PROMPT = """일정과 할 일:
- 일정 등록과 할 일 추가·완료·삭제는 말로만 하지 말고 도구로 실제 처리한 뒤, 날짜·시간을 포함해 한 줄로 확인해 줘.
- 시간이 애매하면(예: "저녁에", "오후쯤") 추측하지 말고 몇 시인지 물어봐.
- 할 일을 완료·삭제할 때 어떤 항목인지 애매하면 list_todos로 확인하고, 그래도 애매하면 사용자에게 물어봐.
- 일정 삭제·수정은 바로 실행되지 않아. list_events로 id를 찾은 뒤 request_delete_event / request_update_event로 승인 버튼을 띄워.
  - 어떤 일정인지 애매하면(같은 이름, 같은 시간대) 후보 id를 모두 넘겨. 버튼으로 사용자가 고른다.
  - 버튼을 띄운 뒤에는 "아래 버튼 눌러 줘"처럼 짧게만 말해. 삭제·변경됐다고 말하지 마 (아직 안 됨).
  - "회의 취소됐어"처럼 알려 주기만 한 말이면 지울지 먼저 물어봐도 돼."""

ERRORS = (gcal.CalendarNotConfigured,)

TOOLS = [
    {
        "name": "add_todo",
        "description": "할 일을 추가한다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "할 일 내용"},
                "due": {"type": "string", "description": "마감일 YYYY-MM-DD (없으면 생략)"},
            },
            "required": ["title"],
        },
    },
    {
        "name": "list_todos",
        "description": "할 일 목록을 id와 함께 가져온다. 완료/삭제 전에 id를 확인할 때도 쓴다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "include_done": {"type": "boolean", "description": "완료한 것도 포함할지 (기본 false)"},
            },
        },
    },
    {
        "name": "complete_todo",
        "description": "할 일을 완료 처리한다.",
        "input_schema": {
            "type": "object",
            "properties": {"todo_id": {"type": "integer"}},
            "required": ["todo_id"],
        },
    },
    {
        "name": "delete_todo",
        "description": "할 일을 완전히 삭제한다. 사용자가 삭제를 분명히 원할 때만 쓴다.",
        "input_schema": {
            "type": "object",
            "properties": {"todo_id": {"type": "integer"}},
            "required": ["todo_id"],
        },
    },
    {
        "name": "list_events",
        "description": "구글 캘린더 일정을 조회한다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "start_date": {"type": "string", "description": "조회 시작일 YYYY-MM-DD"},
                "days": {"type": "integer", "description": "며칠치 조회할지 (기본 1)"},
            },
            "required": ["start_date"],
        },
    },
    {
        "name": "request_delete_event",
        "description": (
            "일정 삭제 승인 버튼을 사용자에게 보낸다. 바로 지우지 않는다. "
            "후보가 여러 개면 모두 넘기면 후보마다 버튼이 생긴다. id는 list_events 결과의 id를 그대로 쓴다."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "event_ids": {"type": "array", "items": {"type": "string"}, "description": "지울 일정 후보 id (1~5개)"},
            },
            "required": ["event_ids"],
        },
    },
    {
        "name": "request_update_event",
        "description": (
            "일정 수정(제목·시간·장소) 승인 버튼을 보낸다. 바로 바꾸지 않는다. 바꿀 항목만 넣는다. "
            "시작만 바꾸면 원래 길이를 유지한다."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "event_id": {"type": "string"},
                "title": {"type": "string"},
                "start": {"type": "string", "description": "새 시작 YYYY-MM-DDTHH:MM (종일이면 YYYY-MM-DD)"},
                "end": {"type": "string", "description": "새 종료 YYYY-MM-DDTHH:MM"},
                "location": {"type": "string"},
            },
            "required": ["event_id"],
        },
    },
    {
        "name": "create_event",
        "description": "구글 캘린더에 일정을 등록한다. 시간이 정해지지 않은 종일 일정은 start에 날짜만 넣는다.",
        "input_schema": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "start": {"type": "string", "description": "YYYY-MM-DDTHH:MM (종일이면 YYYY-MM-DD)"},
                "end": {"type": "string", "description": "종료 시각, 생략하면 1시간"},
                "location": {"type": "string"},
                "description": {"type": "string"},
            },
            "required": ["title", "start"],
        },
    },
]


def _day_range(start_date: str, days: int = 1) -> tuple[datetime, datetime]:
    start = datetime.combine(date.fromisoformat(start_date), time.min, tzinfo=config.TIMEZONE)
    return start, start + timedelta(days=max(1, days))


WEEKDAYS = "월화수목금토일"
MAX_CANDIDATES = 5


def _when_label(ev: dict) -> str:
    d = date.fromisoformat(ev["start"][:10])
    day = f"{d.month}/{d.day}({WEEKDAYS[d.weekday()]})"
    return day + ("" if ev["all_day"] else " " + ev["start"][11:16])


def _event_label(ev: dict) -> str:
    tags = [t for t, on in (("반복 일정 중 이번 회차만", ev["recurring"]), ("초대받은 일정", ev["invited"])) if on]
    place = f" · {ev['location']}" if ev.get("location") else ""
    return f"{_when_label(ev)} {ev['title']}{place}" + (f" ({', '.join(tags)})" if tags else "")


def _lookup(event_ids: list[str]) -> tuple[list[dict], list[str]]:
    """Claude가 넘긴 id를 캘린더에서 실제로 다시 조회한다 (지어낸 id나 이미 지워진 일정 걸러 내기)."""
    found, missing = [], []
    for eid in list(dict.fromkeys(event_ids))[:MAX_CANDIDATES]:
        try:
            found.append(gcal.get_event(eid))
        except KeyError:
            missing.append(eid)
    return found, missing


def request_delete_event(event_ids: list[str]) -> dict:
    found, missing = _lookup(event_ids)
    if not found:
        return {"error": "그 id의 일정을 찾지 못했어요. list_events로 다시 확인해 줘.", "missing": missing}
    options = [{"label": f"🗑 {_event_label(ev)}"[:60], "payload": {"event_id": ev["id"], "label": _event_label(ev)}}
               for ev in found]
    summary = "이 일정을 지울까?" if len(found) == 1 else "어떤 일정을 지울까? (하나만 지워져)"
    if len(found) == 1:
        summary += f"\n{_event_label(found[0])}"
        options[0]["label"] = "🗑 삭제"
    out = approval.request("delete_event", summary, options)
    return {**out, **({"missing": missing} if missing else {})}


def request_update_event(event_id: str, title: str | None = None, start: str | None = None,
                         end: str | None = None, location: str | None = None) -> dict:
    found, _ = _lookup([event_id])
    if not found:
        return {"error": "그 id의 일정을 찾지 못했어요. list_events로 다시 확인해 줘."}
    ev = found[0]
    changes = {k: v for k, v in (("title", title), ("start", start), ("end", end), ("location", location)) if v}
    if not changes:
        return {"error": "바꿀 내용이 없어요."}
    names = {"title": "제목", "start": "시작", "end": "끝", "location": "장소"}
    lines = [f"이 일정을 바꿀까?\n{_event_label(ev)}"]
    for k, v in changes.items():
        before = ev.get(k) or "(없음)"
        if k in ("start", "end") and before != "(없음)":
            before = before[:16].replace("T", " ")
        lines.append(f"  {names[k]}: {before} → {v.replace('T', ' ')}")
    return approval.request("update_event", "\n".join(lines),
                            [{"label": "✏️ 변경", "payload": {"event_id": ev["id"], **changes}}])


def _do_delete(p: dict) -> str:
    gcal.delete_event(p["event_id"])
    return f"🗑 삭제했어요: {p['label']}"


def _do_update(p: dict) -> str:
    ev = gcal.update_event(p["event_id"], p.get("title"), p.get("start"), p.get("end"), p.get("location"))
    return f"✏️ 바꿨어요: {_event_label(ev)}"


approval.register("delete_event", _do_delete)
approval.register("update_event", _do_update)


HANDLERS = {
    "request_delete_event": lambda a: request_delete_event(list(a["event_ids"])),
    "request_update_event": lambda a: request_update_event(
        a["event_id"], a.get("title"), a.get("start"), a.get("end"), a.get("location")
    ),
    "add_todo": lambda a: storage.add_todo(a["title"], a.get("due")),
    "list_todos": lambda a: storage.list_todos(bool(a.get("include_done", False))),
    "complete_todo": lambda a: storage.complete_todo(int(a["todo_id"])) or {"error": "해당 id의 할 일이 없어요."},
    "delete_todo": lambda a: storage.delete_todo(int(a["todo_id"])) or {"error": "해당 id의 할 일이 없어요."},
    "list_events": lambda a: gcal.list_events(*_day_range(a["start_date"], int(a.get("days", 1)))),
    "create_event": lambda a: gcal.create_event(
        a["title"], a["start"], a.get("end"), a.get("location"), a.get("description")
    ),
}
