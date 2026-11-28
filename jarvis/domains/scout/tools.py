"""scout 분야: 매일 밤 모아 둔 공모전·대외활동·인턴·교육 찾기, 할 일로 넣기.

수집은 collectors/(매일 밤), 추천 다이제스트는 watchers/digest.py(일요일 저녁). 여기는 대화용.
"""
from datetime import datetime, timedelta

from ...core import config, storage

DESCRIPTION = ("공모전, 대외활동, 해커톤, 인턴, 교육·부트캠프, 장학 정보 찾기·추천 (벌꿀오소리가 매일 모아 둔 것), "
               "창업 아이디어·불편 메모 남기기, 창업 검증 미션 결과")

PROMPT = """공모전·대외활동 (scout):
- 벌꿀오소리가 매일 밤 위비티·링커리어에서 모아서 관심도(score 1~5)와 지원 자격(eligible)을 평가해 둔 목록이 있어. find_opportunities로 찾아.
- 관심 분야: {interests}. 사용자가 분야를 말하면 keyword로 좁혀.
- 답할 때: 제목, 주최, 마감(며칠 남았는지), 왜 맞는지(reason) 한 줄, 링크. 마감 가까운 순으로 3~5개.
- eligible이 unknown이면 "자격 확인 필요: (eligibility)"를 붙여. 지원 불가(ineligible)는 기본으로 빠져 있어.
- 하고 싶다고 하면 add_opportunity_todo로 마감일을 붙여 할 일에 넣어.
- 목록에 없으면 "아직 수집된 게 없어"라고 하고 지어내지 마.

창업 기회 (현장 메모 → 일요일 리포트 → 검증 미션):
- "이거 불편해", "이런 거 왜 없지" 같은 말을 메모해 달라고 하면 add_pain_note로 그 불편을 한 줄로 저장해 (상황·금액·사람이 있으면 같이).
- "검증 미션 했어, ~였어"처럼 미션 결과를 말하면 record_mission_result로 저장해.
- 메모를 보여 달라면 list_pain_notes. 창업 판단을 물으면 근거와 반론을 같이 말하고 비판적으로."""

KINDS = ["공모전", "대외활동", "인턴", "교육"]


def prompt() -> str:
    return PROMPT.format(interests=", ".join(config.SCOUT_INTERESTS))


def _view(o: dict, today: str) -> dict:
    days = (datetime.fromisoformat(o["deadline"]).date() - datetime.fromisoformat(today).date()).days if o["deadline"] else None
    return {
        "id": o["id"], "kind": o["kind"], "title": o["title"], "org": o["org"], "deadline": o["deadline"],
        "days_left": days, "score": o["score"], "reason": o["reason"], "eligible": o["eligible"] or "확인 전",
        "eligibility": o["eligibility"], "url": o["url"],
    }


def find_opportunities(keyword: str | None = None, kind: str | None = None, days_left_max: int | None = None,
                       min_score: int | None = None, include_ineligible: bool = False) -> dict:
    today = datetime.now(config.TIMEZONE).date().isoformat()
    statuses = ("new", "ineligible") if include_ineligible else ("new",)
    rows = storage.find_opportunities(
        min_score=min_score or config.SCOUT_MIN_SCORE, deadline_from=today,
        deadline_to=(datetime.fromisoformat(today) + timedelta(days=days_left_max)).date().isoformat() if days_left_max else None,
        keyword=keyword, statuses=statuses, limit=40,
    )
    if kind:
        rows = [r for r in rows if r["kind"] == kind]
    rows.sort(key=lambda r: (r["deadline"] or "9999", -(r["score"] or 0)))
    return {"count": len(rows), "items": [_view(r, today) for r in rows[:15]],
            **({} if rows else {"note": "조건에 맞는 수집 항목이 없어요 (매일 새벽에 새로 모아요)."})}


def add_pain_note(text: str) -> dict:
    return storage.add_pain(text, source="chat")


def list_pain_notes(days: int = 30) -> dict:
    since = (datetime.now(config.TIMEZONE) - timedelta(days=max(1, days))).isoformat(timespec="seconds")
    rows = storage.list_pains(since=since)
    return {"count": len(rows), "notes": [{"id": r["id"], "date": r["created_at"][:10], "text": r["text"]} for r in rows]}


def record_mission_result(result: str) -> dict:
    from . import ideas

    exps = storage.recent_experiments(1)
    if not exps:
        return {"error": "아직 낸 검증 미션이 없어요."}
    return {"mission": exps[0]["mission"], "saved": ideas.record_result(exps[0]["id"], result)}


def add_opportunity_todo(opp_id: int) -> dict:
    o = storage.get_opportunity(int(opp_id))
    if not o:
        return {"error": "그 id의 항목이 없어요."}
    todo = storage.add_todo(f"[{o['kind']}] {o['title']}"[:80], o["deadline"] or None)
    storage.set_opportunity_status(o["id"], "todo")
    return {"todo": todo, "url": o["url"]}


TOOLS = [
    {
        "name": "find_opportunities",
        "description": "벌꿀오소리가 모아 둔 공모전·대외활동·인턴·교육 중 관심도 높은 것 (마감 지난 것·지원 불가 제외).",
        "input_schema": {
            "type": "object",
            "properties": {
                "keyword": {"type": "string", "description": "제목·주최·분야 검색어, 예: 'AI', '창업', '해커톤'"},
                "kind": {"type": "string", "enum": KINDS},
                "days_left_max": {"type": "integer", "description": "마감까지 며칠 이내만"},
                "min_score": {"type": "integer", "description": "관심도 최소 (기본 설정값, 1~5)"},
                "include_ineligible": {"type": "boolean", "description": "지원 불가로 판정된 것도 보기"},
            },
        },
    },
    {
        "name": "add_opportunity_todo",
        "description": "공모전·대외활동을 마감일이 붙은 할 일로 추가한다.",
        "input_schema": {"type": "object", "properties": {"opp_id": {"type": "integer"}}, "required": ["opp_id"]},
    },
]

TOOLS += [
    {
        "name": "add_pain_note",
        "description": "창업 기회 탐지용 현장 메모: 사용자가 겪거나 본 불편을 한 줄로 저장한다.",
        "input_schema": {"type": "object", "properties": {"text": {"type": "string", "description": "불편 한 줄 (누가·언제·얼마)"}},
                         "required": ["text"]},
    },
    {
        "name": "list_pain_notes",
        "description": "최근 현장 메모(불편) 목록.",
        "input_schema": {"type": "object", "properties": {"days": {"type": "integer", "description": "최근 며칠 (기본 30)"}}},
    },
    {
        "name": "record_mission_result",
        "description": "가장 최근 검증 미션의 결과(알게 된 것)를 저장하고 완료 처리한다.",
        "input_schema": {"type": "object", "properties": {"result": {"type": "string"}}, "required": ["result"]},
    },
]

HANDLERS = {
    "add_pain_note": lambda a: add_pain_note(a["text"]),
    "list_pain_notes": lambda a: list_pain_notes(int(a.get("days", 30))),
    "record_mission_result": lambda a: record_mission_result(a["result"]),
    "find_opportunities": lambda a: find_opportunities(
        a.get("keyword"), a.get("kind"), a.get("days_left_max"), a.get("min_score"), bool(a.get("include_ineligible", False))
    ),
    "add_opportunity_todo": lambda a: add_opportunity_todo(a["opp_id"]),
}

ERRORS = ()
