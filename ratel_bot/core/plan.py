"""노션의 계획 문서(휴학 계획 등)를 하루 한 번 읽어 와 data/plan.md에 두고, 매 메시지 시스템 프롬프트에 넣는다.

- 원본은 노션이다. 사장님은 Claude 앱 + 노션으로 고치고, 벌꿀오소리는 읽기만 한다 (2026-12-03 사장).
- 읽기는 하루 한 번(PLAN_SYNC_TIME)과 봇을 켤 때(파일이 없거나 하루 넘게 지났을 때)만. 매 메시지마다 노션을 부르지 않는다.
- 노션을 못 읽으면 마지막으로 읽은 파일을 그대로 쓴다.
"""
import logging
import os
from datetime import datetime

import httpx

from . import config

log = logging.getLogger("ratel_bot.plan")

API = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"
MAX_DEPTH = 3          # 토글·목록 안의 블록은 이만큼 깊이까지
MAX_BLOCKS = 600       # 한 번에 읽을 블록 수 상한 (하위 페이지 포함)
MAX_SUBPAGE_DEPTH = 2  # 하위 페이지 → 그 아래 하위 페이지까지 (연결을 위 페이지에 공유하면 하위 페이지도 같이 읽힌다)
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


def _lines(client: httpx.Client, block_id: str, depth: int, budget: list[int], sub: int = 0) -> list[str]:
    """블록을 텍스트 줄로. 제목·목록·할 일·표·인용·콜아웃·토글·하위 페이지를 읽고, 그림·파일 등은 건너뛴다."""
    lines, n = [], 0
    pad = "  " * depth
    for b in _children(client, block_id, budget):
        t = b.get("type", "")
        body = b.get(t) or {}
        text = _rich(body.get("rich_text", []))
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
                    lines += _lines(client, b["id"], 0, budget, sub + 1)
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
            lines += _lines(client, b["id"], depth + 1, budget, sub)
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
