"""노션 계획 읽기: 하루 한 번 읽어 data/plan.md에 두고 프롬프트에 넣는다. 노션은 읽기만."""
import httpx
import pytest

from ratel_bot.core import config, plan
from ratel_bot.core.agent import Agent


@pytest.fixture(autouse=True)
def plan_env(tmp_path, monkeypatch):
    monkeypatch.setattr(config, "PLAN_PATH", tmp_path / "plan.md")
    monkeypatch.setattr(config, "NOTION_TOKEN", "secret_test")
    monkeypatch.setattr(config, "NOTION_PLAN_PAGES", ["page1"])
    monkeypatch.setattr(config, "PROFILE_PATH", tmp_path / "no_profile.md")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "t.db")
    monkeypatch.setattr(plan, "_cache", {"key": None, "text": ""})
    from ratel_bot.core import storage
    storage.init_db()


def rt(text):
    return [{"plain_text": text}]


BLOCKS = {
    "page1": [
        {"id": "h", "type": "heading_2", "heading_2": {"rich_text": rt("단계별 계획")}, "has_children": False},
        {"id": "p", "type": "paragraph", "paragraph": {"rich_text": rt("시간 대신 마일스톤으로 짠다.")}, "has_children": False},
        {"id": "t", "type": "table", "table": {}, "has_children": True},
        {"id": "d", "type": "to_do", "to_do": {"rich_text": rt("Lv.1 정리"), "checked": True}, "has_children": False},
        {"id": "b", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": rt("스위프 결과")}, "has_children": True},
        {"id": "img", "type": "image", "image": {}, "has_children": False},
        {"id": "sp", "type": "child_page", "child_page": {"title": "공부 계획"}, "has_children": True},
    ],
    "sp": [{"id": "sp1", "type": "paragraph", "paragraph": {"rich_text": rt("트랜스포머 직접 구현")}, "has_children": False},
           {"id": "sp2", "type": "child_page", "child_page": {"title": "책 목록"}, "has_children": True}],
    "sp2": [{"id": "sp3", "type": "paragraph", "paragraph": {"rich_text": rt("The Mom Test")}, "has_children": False},
            {"id": "sp4", "type": "child_page", "child_page": {"title": "너무 깊은 페이지"}, "has_children": True}],
    "sp4": [{"id": "sp5", "type": "paragraph", "paragraph": {"rich_text": rt("안 읽혀야 함")}, "has_children": False}],
    "t": [{"type": "table_row", "table_row": {"cells": [rt("단계"), rt("기간")]}},
          {"type": "table_row", "table_row": {"cells": [rt("0. 정리"), rt("12월")]}}],
    "b": [{"id": "b2", "type": "bulleted_list_item", "bulleted_list_item": {"rich_text": rt("12월 14일 발표")}, "has_children": False}],
}


def notion(calls, fail=False):
    def handler(req: httpx.Request):
        calls.append((req.method, req.url.path, req.headers.get("authorization")))
        if fail:
            return httpx.Response(500, json={"message": "down"})
        if req.url.path == "/v1/pages/page1":
            return httpx.Response(200, json={"last_edited_time": "2026-12-03T09:00:00Z",
                                             "properties": {"이름": {"type": "title", "title": rt("휴학 계획")}}})
        bid = req.url.path.split("/")[3]
        return httpx.Response(200, json={"results": BLOCKS.get(bid, []), "has_more": False})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_sync_reads_notion_and_prompt_uses_it():
    calls = []
    assert plan.sync(notion(calls))
    text = config.PLAN_PATH.read_text(encoding="utf-8")
    assert "# 휴학 계획" in text and "## 단계별 계획" in text and "| 0. 정리 | 12월 |" in text
    assert "- [x] Lv.1 정리" in text and "  - 12월 14일 발표" in text and "노션 마지막 수정: 2026-12-03" in text
    assert "## [하위 페이지] 공부 계획" in text and "트랜스포머 직접 구현" in text          # 하위 페이지 내용까지
    assert "### [하위 페이지] 책 목록" in text and "The Mom Test" in text                  # 그 아래 하위 페이지까지
    assert "너무 깊은 페이지" in text and "안 읽혀야 함" not in text                         # 더 깊으면 제목만
    assert all(m == "GET" for m, _, _ in calls)                 # 노션은 읽기만
    assert calls[0][2] == "Bearer secret_test"
    prompt = Agent(client=object()).system_prompt()
    assert "노션에서 하루 한 번 읽음" in prompt and "12월 14일 발표" in prompt


def test_failed_sync_keeps_previous_plan():
    assert plan.sync(notion([]))
    before = config.PLAN_PATH.read_text(encoding="utf-8")
    assert not plan.sync(notion([], fail=True))
    assert config.PLAN_PATH.read_text(encoding="utf-8") == before


def test_no_settings_means_no_calls(monkeypatch):
    monkeypatch.setattr(config, "NOTION_TOKEN", "")
    calls = []
    assert not plan.sync(notion(calls)) and calls == []
    assert "(연결 안 됨)" in Agent(client=object()).system_prompt()


def test_stale_and_long_plan_is_cut(monkeypatch):
    assert plan.stale()
    config.PLAN_PATH.write_text("<!-- 노션에서 읽은 시각: x -->\n" + "가" * 5000, encoding="utf-8")
    assert not plan.stale()
    monkeypatch.setattr(config, "PLAN_MAX_CHARS", 100)
    out = plan.load_plan()
    assert out.startswith("(노션에서 읽은 시각: x)") and out.endswith("…(뒤는 줄임)") and len(out) < 200
