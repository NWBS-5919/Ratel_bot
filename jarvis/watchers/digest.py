"""주간 다이제스트 (일요일 저녁): 이번 주 새로 모은 공모전·대외활동 중 추천 TOP + 마감 임박.

글은 코드가 만든다 (Claude 호출 없음). 항목마다 [➕ n] 버튼으로 할 일에 넣고, [🙅 n]으로 관심 없음 처리.
"""
from datetime import datetime, timedelta

from ..core import config, storage

TOP_N = 8
SOON_DAYS = 3   # 마감 며칠 전부터 '임박' (아침 브리핑에도 이 기준)


def _days_left(deadline: str, today) -> int | None:
    return (datetime.fromisoformat(deadline).date() - today).days if deadline else None


def weekly_items(now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(config.TIMEZONE)
    today = now.date()
    since = (now - timedelta(days=7)).isoformat(timespec="seconds")
    rows = storage.find_opportunities(min_score=config.SCOUT_MIN_SCORE, created_since=since,
                                      deadline_from=today.isoformat(), limit=50)
    rows.sort(key=lambda r: (-(r["score"] or 0), r["deadline"] or "9999"))
    return rows[:TOP_N]


def due_soon(now: datetime | None = None) -> list[dict]:
    """마감 SOON_DAYS일 이내 + 관심도 높음 + 아직 안 고른 것 (아침 브리핑용)."""
    today = (now or datetime.now(config.TIMEZONE)).date()
    return storage.find_opportunities(min_score=config.SCOUT_MIN_SCORE, deadline_from=today.isoformat(),
                                      deadline_to=(today + timedelta(days=SOON_DAYS)).isoformat(), limit=10)


def digest(now: datetime | None = None) -> tuple[str, list[list[tuple[str, str]]]] | None:
    """(글, 버튼 줄들). 보낼 게 없으면 None."""
    now = now or datetime.now(config.TIMEZONE)
    items = weekly_items(now)
    if not items:
        return None
    lines = [f"🔭 이번 주 공모전·대외활동 추천 {len(items)}개 ({', '.join(config.SCOUT_INTERESTS)})", ""]
    buttons = []
    for n, o in enumerate(items, 1):
        left = _days_left(o["deadline"], now.date())
        due = f"D-{left}" if left else "오늘 마감" if left == 0 else "마감 미정"
        why = o["eligibility"] if len(o["eligibility"]) <= 90 else o["eligibility"][:88] + "…"
        warn = f"\n   ⚠️ 자격 확인 필요: {why}" if o["eligible"] == "unknown" and o["eligibility"] else ""
        lines.append(f"{n}. [{o['kind']}] {o['title']}\n   {o['org']} · {due} · {'★' * (o['score'] or 0)}\n   {o['reason']}{warn}\n   {o['url']}")
        buttons.append((f"➕{n}", f"opp:{o['id']}:todo"))
    lines += ["", "➕번호 = 마감일 붙여서 할 일로 추가"]
    rows = [buttons[i:i + 4] for i in range(0, len(buttons), 4)]
    return "\n".join(lines), rows


def apply_button(opp_id: int, action: str) -> str:
    from ..domains.scout.tools import add_opportunity_todo

    if action == "todo":
        r = add_opportunity_todo(opp_id)
        if "error" in r:
            return r["error"]
        t = r["todo"]
        return f"✅ 할 일 추가: #{t['id']} {t['title']}" + (f" ~{t['due']}" if t["due"] else "")
    return "모르는 버튼이에요."
