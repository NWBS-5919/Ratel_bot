"""캡처 인박스: 스크린샷을 받을 때 한 번만 분석해서 글 기록으로 저장하고, 버튼으로 처리한다.

사진만 보내거나 설명("선물 후보")을 붙이면 캡처로 저장하고,
질문·요청("이거 어디야?", "일정 넣어줘")을 붙이면 저장하지 않고 바로 답한다 (is_question).

토큰 원칙
- 이미지는 받을 때 딱 한 번만 Claude에게 보낸다 (장당 약 1,000~1,500토큰).
- 그 뒤로는 저장한 글 기록(제목·요약·날짜 등)만 쓴다. 원본은 텔레그램 서버에 남아 있고 file_id로 다시 띄운다.
- 이유 버튼 처리는 Claude를 부르지 않는다 (토큰 0).
"""
import io
import json
import logging
from datetime import datetime

from ...core import config, storage
from ..schedule import gcal

log = logging.getLogger(__name__)

MAX_SIDE = 1280  # 원본 파일로 받은 이미지는 텔레그램 사진과 같은 크기로 줄여서 보낸다

KINDS = ["일정·행사", "할 일·마감", "장소·맛집", "쇼핑·상품", "정보·글", "대화·메시지", "기타"]

SCHEMA = {
    "type": "object",
    "properties": {
        "kind": {"type": "string", "enum": KINDS},
        "title": {"type": "string", "description": "20자 안쪽 제목. 일정이면 행사 이름"},
        "summary": {"type": "string", "description": "무슨 캡처인지 한 문장"},
        "text": {"type": "string", "description": "나중에 검색할 핵심 글자 발췌 (500자 이내)"},
        "date": {"type": "string", "description": "관련 날짜 YYYY-MM-DD, 없으면 빈 문자열"},
        "time": {"type": "string", "description": "관련 시각 HH:MM (24시간), 없으면 빈 문자열"},
        "place": {"type": "string", "description": "장소·주소, 없으면 빈 문자열"},
        "guess_reason": {"type": "string", "description": "사용자가 왜 캡처했을지 15자 안팎 짧은 구절. 예: '세션 일정 기억하려고'"},
        "suggested": {"type": "string", "enum": ["event", "todo", "later", "none"]},
    },
    "required": ["kind", "title", "summary", "text", "date", "time", "place", "guess_reason", "suggested"],
    "additionalProperties": False,
}

PROMPT = """{user}이(가) 휴대폰 화면을 캡처해서 보냈어. 나중에 '이걸 왜 캡처했지?' 하지 않도록 정리해 줘.
지금: {now} ({weekday}요일). "이번 주 금요일", "내일" 같은 표현은 이 날짜 기준으로 YYYY-MM-DD로 바꿔. 연도가 없으면 가장 가까운 미래로.
{caption_line}
- suggested: 날짜·시간이 있는 행사·약속이면 event, 해야 할 일·마감이면 todo, 나중에 다시 볼 정보(맛집·상품·글)면 later, 의미 없어 보이면 none.
- 화면에 없는 정보는 지어내지 마.
"""

WEEKDAYS = "월화수목금토일"

ACTIONS = {"event": "📅 일정 등록", "todo": "✅ 할 일", "later": "📌 나중에 볼 것", "dismiss": "🗑 별거 아님",
           "pain": "💡 불편 (창업 메모)"}


# 사진에 붙은 글이 '질문·요청'인지 '캡처 이유(설명)'인지 가르는 표현들 (Claude 호출 없이 판단)
_QUESTION_WORDS = (
    "뭐", "뭔", "무슨", "어디", "언제", "얼마", "몇", "누구", "왜", "어때", "어떻게", "어떤", "어느",
    "알려", "해줘", "해 줘", "해주", "해 주", "줘", "찾아", "넣어", "추가", "등록", "잡아", "번역", "읽어",
    "설명", "요약", "계산", "비교", "추천", "가능", "맞아", "맞나", "인가", "일까", "할까", "나요", "까요",
)


def is_question(caption: str | None) -> bool:
    """사진만 보냈거나 짧은 설명("선물 후보")이면 캡처, 질문·요청이면 바로 답할 사진."""
    text = (caption or "").strip()
    if not text:
        return False
    if text.endswith(("?", "？")):
        return True
    return any(w in text for w in _QUESTION_WORDS)


def shrink(data: bytes) -> tuple[bytes, str]:
    """긴 변을 MAX_SIDE로 줄이고 JPEG로 바꾼다. 원본 캡처(약 4,000토큰)를 약 1,000~1,500토큰으로."""
    from PIL import Image

    im = Image.open(io.BytesIO(data))
    im = im.convert("RGB")
    im.thumbnail((MAX_SIDE, MAX_SIDE))
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=85)
    return buf.getvalue(), "image/jpeg"


async def analyze(agent, image: bytes, media_type: str, caption: str | None, now: datetime | None = None) -> dict:
    """이미지를 한 번 보고 구조화된 기록(dict)을 돌려준다."""
    import base64

    now = now or datetime.now(config.TIMEZONE)
    prompt = PROMPT.format(
        user=config.USER_NAME,
        now=now.strftime("%Y-%m-%d %H:%M"),
        weekday=WEEKDAYS[now.weekday()],
        caption_line=f'- 캡처와 함께 보낸 말: "{caption}" (이게 캡처한 이유야. guess_reason에 반영해)' if caption else "",
    )
    resp = await agent.client.messages.create(
        model=config.CAPTURE_MODEL or agent.model,
        max_tokens=2048,
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{
            "role": "user",
            "content": [
                {"type": "image", "source": {"type": "base64", "media_type": media_type,
                                             "data": base64.standard_b64encode(image).decode()}},
                {"type": "text", "text": prompt},
            ],
        }],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("이 이미지는 분석할 수 없다고 해요.")
    text = next((b.text for b in resp.content if b.type == "text"), "")
    data = json.loads(text)
    # 형식이 어긋난 날짜·시간은 버튼 처리에서 오류가 나지 않게 비운다
    try:
        if data.get("date"):
            datetime.strptime(data["date"], "%Y-%m-%d")
    except ValueError:
        data["date"] = ""
    try:
        if data.get("time"):
            datetime.strptime(data["time"], "%H:%M")
    except ValueError:
        data["time"] = ""
    return data


def reply_text(cap: dict) -> str:
    lines = [f"📥 캡처 #{cap['id']} · {cap['kind']}", cap["title"], cap["summary"]]
    info = " ".join(x for x in (cap["date"], cap["time"], cap["place"]) if x)
    if info:
        lines.append(f"🗓 {info}")
    lines.append("")
    lines.append(f"왜 캡처했어? (내 추측: {cap['reason']})" if not cap.get("caption") else f"이유: {cap['reason']}")
    lines.append("이 메시지에 답장으로 이유를 적어도 돼요.")
    return "\n".join(lines)


def buttons(cap: dict) -> list[list[tuple[str, str]]]:
    """[(라벨, callback_data)] 2줄. 벌꿀오소리가 추천하는 버튼에 ⭐를 붙인다."""
    rec = {"event": "event", "todo": "todo", "later": "later", "none": "dismiss"}.get(cap["suggested"])
    def b(action):
        label = ACTIONS[action] + (" ⭐" if action == rec else "")
        return (label, f"cap:{cap['id']}:{action}")
    return [[b("event"), b("todo")], [b("later"), b("dismiss")], [b("pain")]]


def apply_action(cap_id: int, action: str) -> str:
    """버튼 처리 (Claude 호출 없음). 결과 메시지를 돌려준다."""
    cap = storage.get_capture(cap_id)
    if not cap:
        return "그 캡처를 찾지 못했어요."
    if action == "event":
        if not cap["date"]:
            return "날짜를 못 읽어서 일정으로 넣지 못했어요. 날짜를 알려 주면 넣어 줄게요."
        start = f"{cap['date']}T{cap['time']}" if cap["time"] else cap["date"]
        try:
            ev = gcal.create_event(cap["title"], start, location=cap["place"] or None,
                                   description=f"캡처 #{cap['id']}에서 등록: {cap['summary']}")
        except gcal.CalendarNotConfigured as e:
            return f"캘린더가 연결되지 않았어요: {e}"
        storage.update_capture(cap_id, status="event", reason=cap["reason"] if cap.get("caption") else "일정")
        return f"📅 일정 등록함: {ev['title']} ({ev['start'][:16].replace('T', ' ')})"
    if action == "todo":
        todo = storage.add_todo(cap["title"], cap["date"] or None)
        storage.update_capture(cap_id, status="todo", reason=cap["reason"] if cap.get("caption") else "할 일")
        return f"✅ 할 일 추가함: #{todo['id']} {todo['title']}" + (f" ~{todo['due']}" if todo["due"] else "")
    if action == "later":
        storage.update_capture(cap_id, status="later", reason=cap["reason"] if cap.get("caption") else "나중에 볼 것")
        return "📌 나중에 볼 것으로 저장했어요." + (" 그날 아침 브리핑에서 다시 알려 줄게요." if cap["date"] else "")
    if action == "pain":
        note = storage.add_pain(f"[캡처 #{cap['id']}] {cap['title']}: {cap['summary']}"
                                + (f" (이유: {cap['reason']})" if cap.get("caption") else ""), source="capture")
        storage.update_capture(cap_id, status="later", reason=cap["reason"] if cap.get("caption") else "불편 메모")
        return f"💡 창업 메모 #{note['id']}로 저장했어요. 일요일 리포트에 들어가요."
    if action == "dismiss":
        storage.update_capture(cap_id, status="dismissed", reason="별거 아님")
        return "🗑 별거 아닌 걸로 표시했어요."
    return "모르는 버튼이에요."
