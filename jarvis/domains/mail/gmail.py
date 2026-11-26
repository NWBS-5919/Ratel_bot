"""Gmail 읽기 전용 연동. 계정마다 토큰이 따로 있다: python setup_google.py mail <계정이름>

권한은 gmail.readonly 하나뿐이라 보내기·삭제·라벨 변경은 코드로도 불가능하다.
"""
import base64
import html
import re
from datetime import datetime

from ...core import config

SCOPES = ["https://www.googleapis.com/auth/gmail.readonly"]
BODY_MAX = 4000   # 본문은 이 글자 수까지만 (긴 뉴스레터 대비)


class MailNotConfigured(Exception):
    pass


def accounts() -> list[str]:
    return list(config.MAIL_ACCOUNTS)


def authorize(account: str) -> str:
    """브라우저 로그인 → token_mail_<계정>.json 저장. 로그인한 메일 주소를 돌려준다."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not config.GOOGLE_CREDENTIALS.exists():
        raise SystemExit("credentials.json이 없어요. README의 '구글 캘린더 연결' 순서를 먼저 따라 주세요.")
    expected = config.MAIL_ADDRESSES.get(account, "")
    flow = InstalledAppFlow.from_client_secrets_file(str(config.GOOGLE_CREDENTIALS), SCOPES)
    extra = {"login_hint": expected} if expected else {}
    creds = flow.run_local_server(port=0, prompt="select_account", **extra)  # 계정이 여럿이라 매번 계정 선택

    from googleapiclient.discovery import build
    got = build("gmail", "v1", credentials=creds, cache_discovery=False).users().getProfile(userId="me").execute()["emailAddress"]
    if expected and got.lower() != expected:
        raise SystemExit(f"'{account}'은 {expected}로 설정돼 있는데 {got}로 로그인했어요. 저장하지 않았어요. 다시 실행해서 맞는 계정을 고르세요.")
    config.mail_token_path(account).write_text(creds.to_json())
    _addresses[account] = got
    return got


_services: dict = {}


def _service(account: str):
    path = config.mail_token_path(account)
    if not path.exists():
        raise MailNotConfigured(
            f"'{account}' 메일이 아직 연결되지 않았어요. 터미널에서 python setup_google.py mail {account} 를 실행하세요."
        )
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(str(path), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            path.write_text(creds.to_json())
        else:
            raise MailNotConfigured(f"'{account}' 메일 인증이 만료됐어요. python setup_google.py mail {account} 를 다시 실행하세요.")
    return build("gmail", "v1", credentials=creds, cache_discovery=False)


_addresses: dict[str, str] = {}


def address(account: str) -> str:
    if account not in _addresses:
        _addresses[account] = _service(account).users().getProfile(userId="me").execute()["emailAddress"]
    return _addresses[account]


def list_ids(account: str, query: str, max_results: int = 20) -> list[str]:
    """Gmail 검색어(q) 그대로. 예: 'in:inbox category:primary newer_than:1d'. 최신순."""
    res = _service(account).users().messages().list(userId="me", q=query, maxResults=max_results).execute()
    return [m["id"] for m in res.get("messages", [])]


def _decode(data: str) -> str:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4)).decode("utf-8", "replace")


def _strip_html(raw: str) -> str:
    raw = re.sub(r"(?is)<(script|style|head).*?</\1>", " ", raw)
    raw = re.sub(r"(?i)<br\s*/?>|</p>|</div>|</tr>|</li>", "\n", raw)
    text = html.unescape(re.sub(r"<[^>]+>", " ", raw))
    return text


def _body(payload: dict) -> str:
    """text/plain 우선, 없으면 text/html을 글로. 첨부는 건너뛴다."""
    plain, rich = [], []

    def walk(part):
        mt = part.get("mimeType", "")
        data = (part.get("body") or {}).get("data")
        if part.get("filename"):
            return
        if data and mt == "text/plain":
            plain.append(_decode(data))
        elif data and mt == "text/html":
            rich.append(_strip_html(_decode(data)))
        for p in part.get("parts") or []:
            walk(p)

    walk(payload)
    text = "\n".join(plain) if plain else "\n".join(rich)
    text = re.sub(r"[ \t ]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()[:BODY_MAX]


def _attachments(payload: dict) -> list[str]:
    names = []

    def walk(part):
        if part.get("filename"):
            names.append(part["filename"])
        for p in part.get("parts") or []:
            walk(p)

    walk(payload)
    return names


def parse(account: str, msg: dict, email: str | None = None) -> dict:
    headers = {h["name"].lower(): h["value"] for h in msg.get("payload", {}).get("headers", [])}
    received = datetime.fromtimestamp(int(msg.get("internalDate", "0")) / 1000, tz=config.TIMEZONE)
    link_user = email or "0"
    return {
        "account": account,
        "id": msg["id"],
        "thread_id": msg.get("threadId", ""),
        "from": headers.get("from", ""),
        "to": headers.get("to", ""),
        "subject": headers.get("subject", "(제목 없음)"),
        "received_at": received.isoformat(timespec="minutes"),
        "snippet": html.unescape(msg.get("snippet", "")),
        "labels": msg.get("labelIds", []),
        "unread": "UNREAD" in msg.get("labelIds", []),
        "attachments": _attachments(msg.get("payload", {})),
        "body": _body(msg.get("payload", {})),
        "link": f"https://mail.google.com/mail/u/{link_user}/#all/{msg.get('threadId') or msg['id']}",
    }


def get_message(account: str, message_id: str) -> dict:
    msg = _service(account).users().messages().get(userId="me", id=message_id, format="full").execute()
    try:
        email = address(account)
    except Exception:
        email = None
    return parse(account, msg, email)
