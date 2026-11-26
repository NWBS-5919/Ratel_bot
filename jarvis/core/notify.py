"""텔레그램 전송 공통: 긴 글 나누기 + 알림 금지 시간.

알림 금지 시간(QUIET_HOURS)에는 메시지를 버리지 않고 '소리 없이' 보낸다.
아침 일찍 일정이 있으면 미리 알림이 새벽에 와야 할 때도 있어서다. 급한 알림(urgent)은 그래도 소리를 낸다.
"""
from datetime import datetime

from . import config

TELEGRAM_LIMIT = 4000  # 텔레그램 메시지 최대 4096자


def _quiet_range() -> tuple[int, int] | None:
    raw = config.QUIET_HOURS
    if not raw:
        return None
    try:
        a, b = (int(x) for x in raw.split("-"))
    except ValueError:
        return None
    return a, b


def in_quiet_hours(now: datetime | None = None) -> bool:
    rng = _quiet_range()
    if not rng:
        return False
    h = (now or datetime.now(config.TIMEZONE)).hour
    a, b = rng
    return a <= h < b if a < b else (h >= a or h < b)  # 23-07처럼 자정을 넘는 경우


async def send(bot, text: str, chat_id: int | None = None, urgent: bool = False, reply_markup=None) -> None:
    chat_id = chat_id or config.ALLOWED_CHAT_ID
    silent = in_quiet_hours() and not urgent
    chunks = [text[i: i + TELEGRAM_LIMIT] for i in range(0, len(text), TELEGRAM_LIMIT)] or [""]
    for i, chunk in enumerate(chunks):
        last = i == len(chunks) - 1
        await bot.send_message(chat_id, chunk, disable_notification=silent,
                               reply_markup=reply_markup if last else None)
