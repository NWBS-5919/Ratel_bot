"""새 메일 감시 (감시형): 몇 분마다 계정별 받은편지함을 보고, 새 메일을 Haiku로 분류해 중요한 것만 바로 알린다.

- 감시 범위: MAIL_QUERY (기본: 받은편지함 '기본' 탭, 내가 보낸 것 제외) + 최근 2일
- 분류 결과(중요 여부·요약·할 일·마감)는 DB mails에 남겨서 아침 브리핑과 대화(recent_mails)에서 다시 쓴다.
- 계정을 처음 연결했을 때는 이미 와 있던 메일로 알림이 쏟아지지 않게 조용히 분류만 한다.
- 알림 문장은 Haiku 요약을 코드로 조립한다 (본 모델 호출 없음).
"""
import asyncio
import logging
import re

from ..core import config, storage
from ..domains.mail import gmail, triage

log = logging.getLogger(__name__)

WINDOW = "newer_than:2d"
MAX_PER_CHECK = 15   # 한 번에 분류할 새 메일 수 (나머지는 다음 확인 때)


def sender_name(raw: str) -> str:
    """'홍길동 <hong@khu.ac.kr>' → '홍길동', 이름이 없으면 주소."""
    m = re.match(r'\s*"?([^"<]+?)"?\s*<([^>]+)>', raw or "")
    if m:
        return m.group(1).strip()
    return (raw or "").strip() or "(알 수 없음)"


def alert_text(m: dict, t: dict) -> str:
    lines = [f"📧 [{m['account']}] {sender_name(m['from'])}", f"제목: {m['subject']}", t["summary"]]
    if t.get("action"):
        due = f" (~{t['deadline'][5:].replace('-', '/')})" if t.get("deadline") else ""
        lines.append(f"할 일: {t['action']}{due}")
    elif t.get("deadline"):
        lines.append(f"마감: {t['deadline']}")
    if m.get("attachments"):
        lines.append(f"첨부: {', '.join(m['attachments'][:3])}")
    lines.append(m["link"])
    return "\n".join(lines)


class MailWatcher:
    def __init__(self, client, send):
        """client: Anthropic 클라이언트, send: async (text, urgent) -> None"""
        self.client = client
        self.send = send
        self._warned: set[str] = set()

    async def check(self) -> list[str]:
        """한 번 확인. 알림 보낸 메일의 '계정:제목' 목록 (테스트·로그용)."""
        alerted = []
        for account in gmail.accounts():
            try:
                alerted += await self._check_account(account)
            except gmail.MailNotConfigured as e:
                if account not in self._warned:  # 연결 안 된 계정은 한 번만 로그
                    log.warning("%s", e)
                    self._warned.add(account)
        return alerted

    async def _check_account(self, account: str) -> list[str]:
        ids = await asyncio.to_thread(gmail.list_ids, account, f"{config.MAIL_QUERY} {WINDOW}", 30)
        first_run = not storage.has_mail(account)
        known = storage.known_mail_ids(account, ids)
        new_ids = [i for i in ids if i not in known][:MAX_PER_CHECK]
        alerted = []
        for mid in reversed(new_ids):  # 오래된 것부터
            m = await asyncio.to_thread(gmail.get_message, account, mid)
            try:
                t = await triage.classify(self.client, m)
            except Exception:
                log.exception("메일 분류 실패 → 중요하지 않음으로 저장: %s", m["subject"])
                t = {"important": False, "category": "기타", "summary": m["snippet"][:80], "action": "", "deadline": ""}
            notify = bool(t["important"]) and not first_run
            storage.save_mail({**m, **t, "notified": notify})
            if notify:
                await self.send(alert_text(m, t), False)
                alerted.append(f"{account}:{m['subject']}")
                log.info("중요 메일 알림: [%s] %s", account, m["subject"])
        if first_run and new_ids:
            log.info("메일 '%s' 첫 확인: 기존 메일 %d통은 알림 없이 분류만 함", account, len(new_ids))
        return alerted
