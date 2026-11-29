"""구글 캘린더 연동. 처음 한 번 `python setup_google.py`로 로그인해 token.json을 만든다."""
from datetime import date, datetime, timedelta

from ...core import config

SCOPES = ["https://www.googleapis.com/auth/calendar.events"]


class CalendarNotConfigured(Exception):
    pass


def authorize() -> None:
    """브라우저로 구글 로그인 → token.json 저장 (최초 1회)."""
    from google_auth_oauthlib.flow import InstalledAppFlow

    if not config.GOOGLE_CREDENTIALS.exists():
        raise SystemExit("credentials.json이 없어요. README의 '구글 캘린더 연결' 순서를 먼저 따라 주세요.")
    flow = InstalledAppFlow.from_client_secrets_file(str(config.GOOGLE_CREDENTIALS), SCOPES)
    creds = flow.run_local_server(port=0)
    config.GOOGLE_TOKEN.write_text(creds.to_json())


def _service():
    if not config.GOOGLE_TOKEN.exists():
        raise CalendarNotConfigured(
            "구글 캘린더가 아직 연결되지 않았어요. 터미널에서 python setup_google.py를 먼저 실행하세요."
        )
    from google.auth.transport.requests import Request
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    creds = Credentials.from_authorized_user_file(str(config.GOOGLE_TOKEN), SCOPES)
    if not creds.valid:
        if creds.expired and creds.refresh_token:
            creds.refresh(Request())
            config.GOOGLE_TOKEN.write_text(creds.to_json())
        else:
            raise CalendarNotConfigured("구글 인증이 만료됐어요. python setup_google.py를 다시 실행하세요.")
    return build("calendar", "v3", credentials=creds, cache_discovery=False)


def _parse_dt(value: str) -> datetime:
    dt = datetime.fromisoformat(value)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=config.TIMEZONE)
    return dt


def _local(value: str) -> str:
    """'2026-11-26T11:00:00Z'처럼 다른 시간대로 온 시각을 내 시간대로 바꾼다. 종일 일정 날짜는 그대로."""
    if len(value) == 10:
        return value
    t = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if not t.tzinfo:
        t = t.replace(tzinfo=config.TIMEZONE)
    return t.astimezone(config.TIMEZONE).isoformat()


def list_events(start: datetime, end: datetime) -> list[dict]:
    res = (
        _service()
        .events()
        .list(
            calendarId="primary",
            timeMin=start.isoformat(),
            timeMax=end.isoformat(),
            singleEvents=True,
            orderBy="startTime",
            maxResults=50,
        )
        .execute()
    )
    events = []
    for ev in res.get("items", []):
        all_day = "date" in ev["start"]
        events.append(
            {
                "id": ev.get("id", ""),
                "title": ev.get("summary", "(제목 없음)"),
                "start": _local(ev["start"].get("dateTime") or ev["start"].get("date")),
                "end": _local(ev["end"].get("dateTime") or ev["end"].get("date")),
                "all_day": all_day,
                "location": ev.get("location"),
            }
        )
    return events


def create_event(title: str, start: str, end: str | None = None,
                 location: str | None = None, description: str | None = None) -> dict:
    tz = str(config.TIMEZONE)
    if len(start) == 10:  # "YYYY-MM-DD" → 종일 일정
        s = date.fromisoformat(start)
        e = date.fromisoformat(end) if end else s + timedelta(days=1)  # 구글은 종료일 '미포함'
        body = {"summary": title, "start": {"date": s.isoformat()}, "end": {"date": e.isoformat()}}
    else:
        s = _parse_dt(start)
        e = _parse_dt(end) if end else s + timedelta(hours=1)
        if e <= s:
            raise ValueError("종료 시간이 시작 시간보다 빨라요.")
        body = {
            "summary": title,
            "start": {"dateTime": s.isoformat(), "timeZone": tz},
            "end": {"dateTime": e.isoformat(), "timeZone": tz},
        }
    if location:
        body["location"] = location
    if description:
        body["description"] = description

    ev = _service().events().insert(calendarId="primary", body=body).execute()
    return {
        "title": ev.get("summary"),
        "start": ev["start"].get("dateTime") or ev["start"].get("date"),
        "end": ev["end"].get("dateTime") or ev["end"].get("date"),
        "link": ev.get("htmlLink"),
    }


# ---------- 하나 조회·삭제·수정 (삭제·수정은 승인 버튼을 거쳐서만 호출된다) ----------

def _brief(ev: dict) -> dict:
    return {
        "id": ev.get("id", ""),
        "title": ev.get("summary", "(제목 없음)"),
        "start": _local(ev["start"].get("dateTime") or ev["start"].get("date")),
        "end": _local(ev["end"].get("dateTime") or ev["end"].get("date")),
        "all_day": "date" in ev["start"],
        "location": ev.get("location"),
        "recurring": bool(ev.get("recurringEventId")),         # 반복 일정 중 한 번 (지우면 그 회차만)
        "invited": not (ev.get("organizer") or {}).get("self", True),  # 남이 만든 일정에 초대받은 것
    }


def get_event(event_id: str) -> dict:
    """없거나 이미 지워졌으면 KeyError."""
    from googleapiclient.errors import HttpError

    try:
        ev = _service().events().get(calendarId="primary", eventId=event_id).execute()
    except HttpError as e:
        if e.resp.status in (404, 410):
            raise KeyError(event_id) from e
        raise
    if ev.get("status") == "cancelled":
        raise KeyError(event_id)
    return _brief(ev)


def delete_event(event_id: str) -> None:
    # sendUpdates='none': 초대받은 일정이어도 다른 참석자에게 메일을 보내지 않는다
    _service().events().delete(calendarId="primary", eventId=event_id, sendUpdates="none").execute()


def update_event(event_id: str, title: str | None = None, start: str | None = None, end: str | None = None,
                 location: str | None = None) -> dict:
    """바꿀 것만 넘긴다. 시작만 바꾸면 원래 길이를 유지해서 끝도 같이 옮긴다."""
    svc = _service()
    ev = svc.events().get(calendarId="primary", eventId=event_id).execute()
    patch: dict = {}
    if title:
        patch["summary"] = title
    if location is not None:
        patch["location"] = location
    if start:
        tz = str(config.TIMEZONE)
        if len(start) == 10:  # 종일 일정으로
            s = date.fromisoformat(start)
            e = date.fromisoformat(end) if end else s + timedelta(days=1)
            patch["start"], patch["end"] = {"date": s.isoformat()}, {"date": e.isoformat()}
        else:
            s = _parse_dt(start)
            if end:
                e = _parse_dt(end)
            elif "dateTime" in ev["start"]:
                old_s = datetime.fromisoformat(_local(ev["start"]["dateTime"]))
                old_e = datetime.fromisoformat(_local(ev["end"]["dateTime"]))
                e = s + (old_e - old_s)
            else:
                e = s + timedelta(hours=1)
            if e <= s:
                raise ValueError("종료 시간이 시작 시간보다 빨라요.")
            patch["start"] = {"dateTime": s.isoformat(), "timeZone": tz}
            patch["end"] = {"dateTime": e.isoformat(), "timeZone": tz}
    elif end:
        e = _parse_dt(end)
        patch["end"] = {"dateTime": e.isoformat(), "timeZone": str(config.TIMEZONE)}
    if not patch:
        raise ValueError("바꿀 내용이 없어요.")
    out = svc.events().patch(calendarId="primary", eventId=event_id, body=patch, sendUpdates="none").execute()
    return _brief(out)
