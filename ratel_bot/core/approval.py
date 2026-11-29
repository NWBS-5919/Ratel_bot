"""승인 버튼 공통 처리: 되돌릴 수 없는 행동(일정 삭제·수정, 나중에 메일 보내기)은 사용자가 눌러야 실행된다.

흐름
1. Claude가 request_* 도구를 부름 → 분야 코드가 request(kind, summary, options)로 '요청'만 저장
2. 봇이 답장을 보낸 뒤 send_pending()으로 아직 안 보낸 요청에 버튼을 달아 보냄
3. 사용자가 버튼을 누름 → decide()가 등록된 실행기(EXECUTORS[kind])로 실제 실행 (Claude 호출 없음, 토큰 0)

선택지(options)가 여러 개면 버튼도 여러 개다. 예: 같은 이름 일정 두 개 중 지울 것 고르기.
"""
import asyncio
import logging
from datetime import datetime, timedelta
from typing import Callable

from . import config, storage

log = logging.getLogger(__name__)

EXPIRE_MIN = 60          # 이보다 오래된 요청은 눌러도 실행하지 않는다 (상황이 바뀌었을 수 있어서)
CANCEL = "x"

# kind → (payload → 결과 문장). 분야 모듈이 register()로 등록한다.
EXECUTORS: dict[str, Callable[[dict], str]] = {}


def register(kind: str, executor: Callable[[dict], str]) -> None:
    EXECUTORS[kind] = executor


def request(kind: str, summary: str, options: list[dict]) -> dict:
    """options: [{"label": 버튼 글자, "payload": 실행기에 넘길 dict}]. 도구 결과로 돌려줄 dict를 반환."""
    if kind not in EXECUTORS:
        raise ValueError(f"등록되지 않은 승인 종류: {kind}")
    if not options:
        raise ValueError("선택지가 없어요.")
    approval_id = storage.add_approval(kind, summary, options)
    return {
        "approval_id": approval_id,
        "status": "승인 버튼을 보냈어. 아직 실행 안 됨. 사용자가 버튼을 눌러야 실행돼.",
        "choices": [o["label"] for o in options],
    }


def buttons(ap: dict) -> list[list[tuple[str, str]]]:
    """[(라벨, callback_data)] 줄 목록. 선택지 하나면 [실행][취소], 여러 개면 선택지마다 한 줄 + [취소]."""
    opts = ap["options"]
    if len(opts) == 1:
        return [[(opts[0]["label"], f"apv:{ap['id']}:0"), ("취소", f"apv:{ap['id']}:{CANCEL}")]]
    return [[(o["label"], f"apv:{ap['id']}:{i}")] for i, o in enumerate(opts)] + [[("취소", f"apv:{ap['id']}:{CANCEL}")]]


def _expired(ap: dict, now: datetime | None = None) -> bool:
    now = now or datetime.now(config.TIMEZONE)
    return now - datetime.fromisoformat(ap["created_at"]) > timedelta(minutes=EXPIRE_MIN)


def decide(approval_id: int, choice: str, now: datetime | None = None) -> str:
    """버튼 처리 (동기). 결과 문장을 돌려준다."""
    ap = storage.get_approval(approval_id)
    if not ap:
        return "그 요청을 찾지 못했어요."
    if ap["status"] != "pending":
        return "이미 처리된 요청이에요."
    if choice == CANCEL:
        storage.update_approval(approval_id, status="rejected", result="취소")
        return "취소했어요. 아무것도 바뀌지 않았어요."
    if _expired(ap, now):
        storage.update_approval(approval_id, status="expired")
        return f"요청한 지 {EXPIRE_MIN}분이 지나서 실행하지 않았어요. 필요하면 다시 말해 주세요."
    try:
        option = ap["options"][int(choice)]
    except (ValueError, IndexError):
        return "모르는 버튼이에요."
    if not storage.claim_approval(approval_id):  # 두 번 눌러도 한 번만
        return "이미 처리 중이에요."
    try:
        result = EXECUTORS[ap["kind"]](option["payload"])
    except Exception as e:
        log.exception("승인된 작업 실행 실패")
        result = f"실행하다 오류가 났어요: {type(e).__name__}: {e}"
        storage.update_approval(approval_id, status="failed", result=result)
        return result
    storage.update_approval(approval_id, status="done", result=result)
    return result


async def send_pending(bot, chat_id: int) -> int:
    """아직 안 보낸 승인 요청에 버튼을 달아 보낸다. 보낸 개수."""
    from telegram import InlineKeyboardButton, InlineKeyboardMarkup

    sent = 0
    for ap in storage.unsent_approvals():
        keyboard = InlineKeyboardMarkup(
            [[InlineKeyboardButton(label, callback_data=cb) for label, cb in row] for row in buttons(ap)]
        )
        msg = await bot.send_message(chat_id, f"🔐 확인 필요\n{ap['summary']}", reply_markup=keyboard)
        storage.update_approval(ap["id"], message_id=msg.message_id)
        sent += 1
    return sent


async def decide_async(approval_id: int, choice: str) -> str:
    return await asyncio.to_thread(decide, approval_id, choice)
