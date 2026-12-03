"""노션의 계획 문서(휴학 계획 등)를 하루 한 번 읽어 와 data/plan.md에 두고, 매 메시지 시스템 프롬프트에 넣는다.

- 원본은 노션이다. 사장님은 Claude 앱 + 노션으로 고치고, 벌꿀오소리는 읽기만 한다 (2026-12-03 사장).
- 읽기는 하루 한 번(PLAN_SYNC_TIME)과 봇을 켤 때(파일이 없거나 하루 넘게 지났을 때)만. 매 메시지마다 노션을 부르지 않는다.
- 노션을 못 읽으면 마지막으로 읽은 파일을 그대로 쓴다.
"""
import logging
import os
from datetime import date, datetime, timedelta

import httpx

from . import config

log = logging.getLogger("ratel_bot.plan")

API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
MAX_DEPTH = 3          # 토글·목록 안의 블록은 이만큼 깊이까지
MAX_BLOCKS = 600       # 한 번에 읽을 블록 수 상한 (하위 페이지 포함)
MAX_SUBPAGE_DEPTH = 2  # 하위 페이지 → 그 아래 하위 페이지까지 (연결을 위 페이지에 공유하면 하위 페이지도 같이 읽힌다)
DB_ROWS = 25          # 표(데이터베이스) 하나에서 넣을 줄 수 상한
DB_PAST_DAYS, DB_AHEAD_DAYS = 7, 31   # 날짜가 있는 줄은 이 기간에 걸친 것만 (지난 일 중 안 끝낸 것은 남김)
LAYOUT = ("column_list", "column", "synced_block")   # 나란히 놓은 칸 등: 자기 글은 없고 안의 블록만 읽는다
_cache: dict = {"key": None, "text": ""}


class PlanError(RuntimeError):
    pass


def _rich(rt: list) -> str:
    return "".join(r.get("plain_text", "") for r in rt or [])


def _get(client: httpx.Client, path: str, **params) -> dict:
    try:
        r = client.get(API + path, params=params or None)
    except httpx.HTTPError as e:
        raise PlanError(f"노션에 연결하지 못했어요: {type(e).__name__}") from None
    if r.status_code >= 400:
        try:
            msg = r.json().get("message", "")
        except ValueError:
            msg = r.text[:200]
        raise PlanError(f"노션이 거절했어요 ({r.status_code}): {msg[:200]}")
    return r.json()


def _post(client: httpx.Client, path: str, body: dict) -> dict:
    """읽기 전용 조회지만 노션 API가 POST를 쓰는 곳(데이터베이스 조회)."""
    try:
        r = client.post(API + path, json=body)
    except httpx.HTTPError as e:
        raise PlanError(f"노션에 연결하지 못했어요: {type(e).__name__}") from None
    if r.status_code >= 400:
        try:
            msg = r.json().get("message", "")
        except ValueError:
            msg = r.text[:200]
        raise PlanError(f"노션이 거절했어요 ({r.status_code}): {msg[:200]}")
    return r.json()


def _prop(p: dict) -> tuple[str, str]:
    """표의 칸 하나를 (글, 종류)로. 관계·사람·파일처럼 글로 옮기기 어려운 칸은 빈 글."""
    t = p.get("type", "")
    v = p.get(t)
    if t in ("title", "rich_text"):
        return _rich(v)[:120], t
    if t == "date" and v:
        return (v.get("start", "")[:16] + (f"~{v['end'][:16]}" if v.get("end") else "")), t
    if t == "checkbox":
        return ("완료" if v else ""), t
    if t in ("select", "status") and v:
        return v.get("name", ""), t
    if t == "multi_select":
        return ", ".join(x.get("name", "") for x in v or []), t
    if t == "number" and v is not None:
        return str(v), t
    if t == "formula" and v:
        return str(v.get(v.get("type", ""), "") or ""), t
    return "", t


def _db_rows(client: httpx.Client, db_id: str, today: date) -> tuple[str, list[str]]:
    """데이터베이스(표)의 (원본 표 번호, 줄 글). 날짜가 있으면 최근·다가오는 것과 안 끝낸 지난 것만, 날짜순.
    원본 표 번호: 같은 표를 여러 '보기'로 넣어 둔 경우를 한 번만 읽으려고 (보기 이름은 'Untitled'로 올 때가 있다)."""
    rows = _post(client, f"/databases/{db_id}/query", {"page_size": 100}).get("results", [])
    source = next((str((r.get("parent") or {}).get("database_id", "")).replace("-", "") for r in rows if r.get("parent")), "") or db_id
    lo, hi = (today - timedelta(days=DB_PAST_DAYS)).isoformat(), (today + timedelta(days=DB_AHEAD_DAYS)).isoformat()
    picked = []
    for row in rows:
        cells, when, done = [], "", False
        for name, p in (row.get("properties") or {}).items():
            text, t = _prop(p)
            if t == "date" and p.get("date"):
                when = p["date"]
            if t == "checkbox":
                done = done or bool(p.get("checkbox"))
            if t == "title":
                cells.insert(0, text or "(제목 없음)")
            elif text:
                cells.append(f"{name}: {text}")
        if when:
            start, end = when.get("start", "")[:10], (when.get("end") or when.get("start", ""))[:10]
            overdue_open = end < lo and not done
            if not overdue_open and (end < lo or start > hi):
                continue
        picked.append(((when or {}).get("start") or "9999", " · ".join(cells)))
    picked.sort()
    out = [f"- {line}" for _, line in picked[:DB_ROWS]]
    if len(picked) > DB_ROWS:
        out.append(f"- …(그 밖에 {len(picked) - DB_ROWS}줄)")
    return source, out or ["- (해당 기간에 적힌 것 없음)"]


def _db_title(client: httpx.Client, source: str) -> str:
    try:
        return _rich(_get(client, f"/databases/{source}").get("title", []))
    except PlanError:
        return ""


def _children(client: httpx.Client, block_id: str, budget: list[int]) -> list[dict]:
    out, cursor = [], None
    while budget[0] > 0:
        data = _get(client, f"/blocks/{block_id}/children", page_size=100, **({"start_cursor": cursor} if cursor else {}))
        for b in data.get("results", []):
            out.append(b)
            budget[0] -= 1
        if not data.get("has_more"):
            break
        cursor = data.get("next_cursor")
    return out


def _lines(client: httpx.Client, block_id: str, depth: int, budget: list[int], sub: int = 0, seen: set | None = None) -> list[str]:
    """블록을 텍스트 줄로. 제목·목록·할 일·표·인용·콜아웃·토글·나란히 놓은 칸·하위 페이지·데이터베이스를 읽고, 그림·파일 등은 건너뛴다.
    seen: 이미 읽은 데이터베이스 이름 (같은 표를 여러 보기로 넣어 둔 경우 한 번만)."""
    lines, n = [], 0
    seen = set() if seen is None else seen
    pad = "  " * depth
    for b in _children(client, block_id, budget):
        t = b.get("type", "")
        body = b.get(t) or {}
        text = _rich(body.get("rich_text", []))
        if t in LAYOUT:
            if b.get("has_children") and budget[0] > 0:
                lines += _lines(client, b["id"], depth, budget, sub, seen)
            continue
        if t == "child_database":
            title = body.get("title", "")
            try:
                source, rows = _db_rows(client, b["id"], datetime.now(config.TIMEZONE).date())
            except PlanError as e:   # 노션 API가 못 읽는 '링크된 보기'면 건너뛴다 → 원본 표에서 읽힌다
                log.info("노션 표 건너뜀 (%s): %s", title or "이름 없음", e)
                continue
            if source in seen:
                continue
            seen.add(source)
            if not title or title == "Untitled":
                title = (_db_title(client, source) if source != b["id"].replace("-", "") else "") or "데이터베이스"
            lines += ["", f"[표] {title}", *rows]
            continue
        if t.startswith("heading_"):
            lines += ["", "#" * int(t[-1]) + " " + text]
        elif t == "paragraph":
            lines.append(pad + text if text else "")
        elif t == "bulleted_list_item" or t == "toggle":
            lines.append(f"{pad}- {text}")
        elif t == "numbered_list_item":
            n += 1
            lines.append(f"{pad}{n}. {text}")
        elif t == "to_do":
            lines.append(f"{pad}- [{'x' if body.get('checked') else ' '}] {text}")
        elif t in ("quote", "callout"):
            lines.append(f"{pad}> {text}")
        elif t == "table":
            for row in _children(client, b["id"], budget):
                cells = [_rich(c) for c in (row.get("table_row") or {}).get("cells", [])]
                lines.append(pad + "| " + " | ".join(cells) + " |")
            continue
        elif t == "divider":
            lines.append("---")
        elif t == "child_page":
            title = body.get("title", "")
            if sub < MAX_SUBPAGE_DEPTH and budget[0] > 0:
                lines += ["", f"{'#' * min(sub + 2, 4)} [하위 페이지] {title}"]
                try:
                    lines += _lines(client, b["id"], 0, budget, sub + 1, seen)
                except PlanError as e:   # 하위 페이지 하나를 못 읽어도 나머지는 읽는다
                    lines.append(f"(이 하위 페이지는 읽지 못했어요: {e})")
            else:
                lines.append(f"{pad}- (하위 페이지, 너무 깊어서 제목만) {title}")
            continue
        else:
            continue
        if t != "numbered_list_item":
            n = 0
        if b.get("has_children") and depth < MAX_DEPTH and budget[0] > 0:
            lines += _lines(client, b["id"], depth + 1, budget, sub, seen)
    return lines


def _title(page: dict) -> str:
    for prop in (page.get("properties") or {}).values():
        if prop.get("type") == "title":
            return _rich(prop.get("title", []))
    return ""


def fetch(page_ids: list[str], token: str, client: httpx.Client | None = None) -> str:
    """노션 페이지들을 읽어 마크다운 비슷한 글로 합친다."""
    c = client or httpx.Client(timeout=30)
    c.headers.update({"Authorization": f"Bearer {token}", "Notion-Version": NOTION_VERSION})
    parts = []
    for pid in page_ids:
        page = _get(c, f"/pages/{pid}")
        body = "\n".join(_lines(c, pid, 0, [MAX_BLOCKS])).strip()
        parts.append(f"# {_title(page) or '계획'}\n(노션 마지막 수정: {str(page.get('last_edited_time', ''))[:10]})\n\n{body}")
    return "\n\n".join(parts).strip()


def sync(client: httpx.Client | None = None) -> bool:
    """노션에서 읽어 data/plan.md를 바꾼다. 설정이 없으면 아무것도 안 한다. 실패하면 이전 파일을 그대로 둔다."""
    if not (config.NOTION_TOKEN and config.NOTION_PLAN_PAGES):
        return False
    try:
        text = fetch(config.NOTION_PLAN_PAGES, config.NOTION_TOKEN, client)
    except PlanError as e:
        log.warning("노션 계획 읽기 실패 (이전에 읽은 것을 그대로 씀): %s", e)
        return False
    if not text:
        log.warning("노션 계획이 비어 있어요. 이전에 읽은 것을 그대로 써요.")
        return False
    path = config.PLAN_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now(config.TIMEZONE).strftime("%Y-%m-%d %H:%M")
    tmp = path.with_suffix(".tmp")
    tmp.write_text(f"<!-- 노션에서 읽은 시각: {stamp} -->\n{text}\n", encoding="utf-8")
    os.replace(tmp, path)
    log.info("노션 계획 읽음: %d자", len(text))
    return True


def stale(max_age_h: float = 24) -> bool:
    """봇을 켤 때 다시 읽어야 하는지: 파일이 없거나 하루 넘게 지났으면."""
    try:
        age = datetime.now().timestamp() - config.PLAN_PATH.stat().st_mtime
    except FileNotFoundError:
        return True
    return age > max_age_h * 3600


def load_plan() -> str:
    """프롬프트에 넣을 계획 글. 수정 시각이 바뀔 때만 다시 읽고, 너무 길면 자른다."""
    path = config.PLAN_PATH
    try:
        st = path.stat()
    except FileNotFoundError:
        return ""
    key = (st.st_mtime_ns, st.st_size)
    if _cache["key"] != key:
        raw = path.read_text(encoding="utf-8")
        stamp = raw.split("-->", 1)[0].replace("<!--", "").strip() if raw.startswith("<!--") else ""
        text = raw.split("-->", 1)[1].strip() if raw.startswith("<!--") else raw.strip()
        if len(text) > config.PLAN_MAX_CHARS:
            log.warning("노션 계획이 %d자라 앞 %d자만 넣어요.", len(text), config.PLAN_MAX_CHARS)
            text = text[:config.PLAN_MAX_CHARS] + "\n…(뒤는 줄임)"
        _cache.update(key=key, text=(f"({stamp})\n" if stamp else "") + text)
    return _cache["text"]
