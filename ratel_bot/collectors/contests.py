"""공모전·대외활동 수집 (수집형): 매일 밤 한 번, 목록 페이지만 천천히 읽는다.

수집 원칙 (README 규칙)
- robots.txt 확인 (2026-11-26): 위비티·링커리어 모두 목록 허용. 요즘것들(allforyoung)은 AI 봇을 막아 둬서 제외.
- 하루 한 번, 목록 첫 페이지 몇 장만, 요청 사이 REQUEST_GAP_SEC초. 상세 페이지는 읽지 않는다.
- 저장하는 건 제목·주최·마감·링크뿐. 본문·이미지는 가져오지 않는다 (링크로 원문을 본다).

출처
- 위비티: 분야별 목록. 'D-40'은 마감까지 남은 날 (상세 페이지 접수기간 끝과 일치 확인함).
- 링커리어: 공모전·대외활동·인턴·교육 목록. 페이지에 들어 있는 JSON(__NEXT_DATA__)의 마감 시각을 쓴다.
"""
import html
import json
import logging
import re
import time as _time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta

from ..core import config

log = logging.getLogger(__name__)

UA = "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130 Safari/537.36"
REQUEST_GAP_SEC = 1.5

WEVITY = "https://www.wevity.com/"
# 관심 분야에 맞는 위비티 분야 코드: 기획/아이디어, 웹/모바일/IT, 게임/소프트웨어, 과학/공학, 취업/창업
WEVITY_CATEGORIES = {1: "기획/아이디어", 20: "웹/모바일/IT", 21: "게임/소프트웨어", 22: "과학/공학", 88: "취업/창업"}
WEVITY_PAGES = 2

LINKAREER_LISTS = {"contest": "공모전", "activity": "대외활동", "intern": "인턴", "education": "교육"}


def _fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept-Language": "ko-KR,ko;q=0.9"})
    with urllib.request.urlopen(req, timeout=15) as r:
        return r.read().decode("utf-8", "replace")


def _text(raw: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", raw))).strip()


# ---------- 위비티 ----------

_WEVITY_ITEM = re.compile(
    # 분야별 페이지는 링크에 &gub=1&cidx=20 같은 게 더 붙는다 → 'ix=숫자'만 본다
    r'<div class="tit">\s*<a href="\?c=find[^"]*?&ix=(?P<ix>\d+)">(?P<title>.*?)</a>'
    r'.*?<div class="sub-tit">(?P<fields>.*?)</div>'
    r'.*?<div class="organ">(?P<org>.*?)</div>'
    r'.*?<div class="day">(?P<day>.*?)</div>',
    re.S,
)


def parse_wevity(page: str, today: date) -> list[dict]:
    out = []
    for m in _WEVITY_ITEM.finditer(page):
        title = _text(re.sub(r"<span class='stat[^']*'>.*?</span>", "", m.group("title")))
        day = _text(m.group("day"))
        dm = re.search(r"D-(\d+)", day)
        if "D-day" in day or "D-Day" in day:
            deadline = today
        elif dm:
            deadline = today + timedelta(days=int(dm.group(1)))
        else:
            continue  # 마감됨 등
        out.append({
            "source": "wevity",
            "source_id": m.group("ix"),
            "title": title,
            "org": _text(m.group("org")),
            "kind": "대외활동" if "대외활동" in m.group("fields") and "공모" not in title else "공모전",
            "fields": _text(m.group("fields")).replace("분야 : ", ""),
            "deadline": deadline.isoformat(),
            "url": f"{WEVITY}?c=find&s=1&gbn=view&ix={m.group('ix')}",
        })
    return out


# ---------- 링커리어 ----------

def parse_linkareer(page: str, kind: str) -> list[dict]:
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return []
    state = json.loads(m.group(1)).get("props", {}).get("pageProps", {}).get("__APOLLO_STATE__", {})
    out = []
    for key, a in state.items():
        if not key.startswith("Activity:") or not a.get("title"):
            continue
        close = a.get("recruitCloseAt")
        deadline = (datetime.fromtimestamp(close / 1000, tz=config.TIMEZONE).date().isoformat() if close else "")
        out.append({
            "source": "linkareer",
            "source_id": str(a["id"]),
            "title": a["title"].strip(),
            "org": (a.get("organizationName") or "").strip(),
            "kind": kind,
            "fields": "",
            "deadline": deadline,
            "url": f"https://linkareer.com/activity/{a['id']}",
        })
    return out


# ---------- 상세 페이지 (지원 자격 판단용, 관심도 높은 것만) ----------

DETAIL_MAX = 3500


def parse_wevity_detail(page: str) -> str:
    head = ""
    i = page.find("응모대상")
    if i >= 0:
        head = _text(page[i:i + 400])[:200]
    j = page.find('id="viewContents"')
    body = _text(page[j:j + 20000]) if j >= 0 else ""
    return (head + "\n" + body)[:DETAIL_MAX]


IMAGE_ONLY = "(공고 본문이 이미지라 글자로 읽을 수 없음)"


def parse_linkareer_detail(page: str, activity_id: str | None = None) -> str:
    """상세 페이지에는 '관련 공고'도 같이 들어 있어서, URL의 공고 id 것만 읽는다."""
    m = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if not m:
        return ""
    state = json.loads(m.group(1)).get("props", {}).get("pageProps", {}).get("__APOLLO_STATE__", {})
    keys = [f"Activity:{activity_id}"] if activity_id else [k for k in state if k.startswith("Activity:")]
    for key in keys:
        a = state.get(key) or {}
        dt = a.get("detailText")
        if not dt:
            continue
        node = state.get(dt.get("__ref"), {}) if isinstance(dt, dict) else {}
        raw = node.get("text") or ""
        text = _text(raw)
        if not text and "<img" in raw:
            return IMAGE_ONLY
        return text[:DETAIL_MAX]
    return ""


def fetch_detail(opp: dict) -> str:
    page = _fetch(opp["url"])
    if opp["source"] == "wevity":
        return parse_wevity_detail(page)
    return parse_linkareer_detail(page, opp["source_id"])


# ---------- 수집 ----------

def collect(today: date | None = None, sleep=_time.sleep) -> tuple[list[dict], list[str]]:
    """(항목들, 오류들). 같은 항목이 여러 분야에 나오면 한 번만."""
    today = today or datetime.now(config.TIMEZONE).date()
    items: dict[tuple, dict] = {}
    errors: list[str] = []
    jobs = [(f"{WEVITY}?c=find&s=1&gub=1&cidx={c}&gp={p}", "wevity", None)
            for c in WEVITY_CATEGORIES for p in range(1, WEVITY_PAGES + 1)]
    jobs += [(f"https://linkareer.com/list/{slug}", "linkareer", kind) for slug, kind in LINKAREER_LISTS.items()]
    for i, (url, src, kind) in enumerate(jobs):
        if i:
            sleep(REQUEST_GAP_SEC)
        try:
            page = _fetch(url)
            found = parse_wevity(page, today) if src == "wevity" else parse_linkareer(page, kind)
            if not found:
                errors.append(f"{url}: 항목 0개 (사이트 구조가 바뀌었을 수 있음)")
        except (urllib.error.URLError, TimeoutError, ValueError) as e:
            errors.append(f"{url}: {e}")
            continue
        for it in found:
            items.setdefault((it["source"], it["source_id"]), it)
    if errors:
        log.warning("공모전 수집 일부 실패: %s", errors)
    return list(items.values()), errors
