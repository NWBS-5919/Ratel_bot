"""SQLite 저장소: 할 일(todos), 대화 기록(messages), 장기 기억(facts), 마지막 위치(location), 캡처(captures), 라우팅 기록(routing_log)."""
import re
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS todos (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    title      TEXT    NOT NULL,
    due        TEXT,                       -- YYYY-MM-DD, 없으면 NULL
    done       INTEGER NOT NULL DEFAULT 0,
    created_at TEXT    NOT NULL,
    done_at    TEXT
);
CREATE TABLE IF NOT EXISTS messages (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    chat_id    INTEGER NOT NULL,
    role       TEXT    NOT NULL,           -- 'user' | 'assistant'
    content    TEXT    NOT NULL,
    created_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS facts (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    content    TEXT    NOT NULL UNIQUE,    -- 예: "커피는 아이스 아메리카노만 마신다"
    created_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS captures (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,
    file_id        TEXT    NOT NULL,           -- 텔레그램 사진 id (원본은 텔레그램 서버에 있음)
    caption        TEXT,                       -- 캡처와 함께 보낸 말
    kind           TEXT    NOT NULL,
    title          TEXT    NOT NULL,
    summary        TEXT    NOT NULL,
    text           TEXT    NOT NULL,           -- 검색용 발췌
    date           TEXT    NOT NULL DEFAULT '',  -- YYYY-MM-DD
    time           TEXT    NOT NULL DEFAULT '',  -- HH:MM
    place          TEXT    NOT NULL DEFAULT '',
    reason         TEXT    NOT NULL,           -- 왜 캡처했는지 (사용자 답 > 버튼 > 벌꿀오소리 추측)
    suggested      TEXT    NOT NULL,
    status         TEXT    NOT NULL DEFAULT 'new',  -- new | event | todo | later | dismissed
    bot_message_id INTEGER,                    -- 벌꿀오소리가 답한 메시지 (답장으로 이유 받기용)
    created_at     TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS location (
    id         INTEGER PRIMARY KEY CHECK (id = 1),  -- 한 줄만 유지 (가장 최근 위치)
    lat        REAL    NOT NULL,
    lon        REAL    NOT NULL,
    updated_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS location_history (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,  -- 받은 위치를 모두 쌓는다 (개인 맞춤 이동 시간 예측용 데이터)
    lat        REAL    NOT NULL,
    lon        REAL    NOT NULL,
    live       INTEGER NOT NULL DEFAULT 0,          -- 실시간 위치 공유로 들어온 갱신인지
    created_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS outing_alerts (
    event_key  TEXT    NOT NULL,           -- 캘린더 일정 id + 시작 시각 (시각이 바뀌면 새 일정으로 봄)
    stage      TEXT    NOT NULL,           -- notice(1시간 전) | go(출발 직전)
    sent_at    TEXT    NOT NULL,
    PRIMARY KEY (event_key, stage)
);
CREATE TABLE IF NOT EXISTS mails (
    account     TEXT    NOT NULL,           -- MAIL_ACCOUNTS의 이름 (예: 개인, 학교)
    id          TEXT    NOT NULL,           -- Gmail 메시지 id
    sender      TEXT    NOT NULL,
    subject     TEXT    NOT NULL,
    received_at TEXT    NOT NULL,
    link        TEXT    NOT NULL,
    important   INTEGER NOT NULL DEFAULT 0,
    category    TEXT    NOT NULL DEFAULT '',
    summary     TEXT    NOT NULL DEFAULT '',
    action      TEXT    NOT NULL DEFAULT '',   -- 내가 해야 할 일 (없으면 빈 문자열)
    deadline    TEXT    NOT NULL DEFAULT '',   -- YYYY-MM-DD
    notified    INTEGER NOT NULL DEFAULT 0,    -- 바로 알림을 보냈는지
    created_at  TEXT    NOT NULL,
    PRIMARY KEY (account, id)
);
CREATE TABLE IF NOT EXISTS holdings (
    symbol     TEXT    PRIMARY KEY,        -- 티커, 예: NVDA (국내는 6자리 코드)
    name       TEXT    NOT NULL,           -- 앱에 보이는 이름, 예: 엔비디아
    market     TEXT    NOT NULL DEFAULT 'US',  -- US | KR
    quantity   REAL    NOT NULL,
    avg_price  REAL,                       -- 평균 매입가 (현지 통화). 모르면 NULL
    currency   TEXT    NOT NULL DEFAULT 'USD',
    cost_krw   REAL,                       -- 원화 매입금액 합계 (증권사 앱 '매입금액'). 손익은 이걸로 계산
    updated_at TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS stock_alerts (
    symbol     TEXT    NOT NULL,
    day        TEXT    NOT NULL,           -- 미국 거래일 (뉴욕 날짜)
    level      REAL    NOT NULL,           -- +5, -10 처럼 방향 포함 단계
    sent_at    TEXT    NOT NULL,
    PRIMARY KEY (symbol, day, level)
);
CREATE TABLE IF NOT EXISTS opportunities (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    source      TEXT    NOT NULL,           -- wevity | linkareer
    source_id   TEXT    NOT NULL,
    title       TEXT    NOT NULL,
    org         TEXT    NOT NULL DEFAULT '',
    kind        TEXT    NOT NULL,           -- 공모전 | 대외활동 | 인턴 | 교육
    fields      TEXT    NOT NULL DEFAULT '',
    deadline    TEXT    NOT NULL DEFAULT '',  -- YYYY-MM-DD
    url         TEXT    NOT NULL,
    score       INTEGER,                    -- 관심도 1~5 (Haiku). NULL이면 아직 평가 전
    interest    TEXT    NOT NULL DEFAULT '',
    reason      TEXT    NOT NULL DEFAULT '',
    eligible    TEXT    NOT NULL DEFAULT '',    -- '' 확인 전 | yes | no | unknown (상세 페이지 지원 자격 기준)
    eligibility TEXT    NOT NULL DEFAULT '',    -- 판단 근거 한 줄 (예: '4학기 이상 수료자만')
    status      TEXT    NOT NULL DEFAULT 'new',  -- new | todo | dismissed | ineligible
    created_at  TEXT    NOT NULL,
    UNIQUE (source, source_id)
);
CREATE TABLE IF NOT EXISTS pains (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    text        TEXT    NOT NULL,           -- 내가 겪은 불편 한 줄 (현장 메모)
    source      TEXT    NOT NULL DEFAULT 'pain',  -- pain(/pain 명령) | capture(캡처 버튼) | chat(대화)
    created_at  TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS idea_reports (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    problems    TEXT    NOT NULL,           -- JSON: 이번 주 문제 후보
    message_id  INTEGER,
    created_at  TEXT    NOT NULL
);
CREATE TABLE IF NOT EXISTS experiments (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id   INTEGER,
    mission     TEXT    NOT NULL,           -- 이번 주 검증 미션
    why         TEXT    NOT NULL DEFAULT '',
    status      TEXT    NOT NULL DEFAULT 'assigned',  -- assigned | done | skipped
    result      TEXT    NOT NULL DEFAULT '',  -- 해 보고 알게 된 것 (답장으로)
    message_id  INTEGER,                    -- 결과를 묻는 메시지 (여기에 답장하면 결과로 저장)
    created_at  TEXT    NOT NULL,
    decided_at  TEXT
);
CREATE TABLE IF NOT EXISTS problem_feedback (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    report_id   INTEGER NOT NULL,
    idx         INTEGER NOT NULL,           -- 리포트 안의 번호
    title       TEXT    NOT NULL,
    reaction    TEXT    NOT NULL,           -- like | dislike
    created_at  TEXT    NOT NULL,
    UNIQUE (report_id, idx)
);
CREATE TABLE IF NOT EXISTS approvals (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    kind        TEXT    NOT NULL,           -- 실행기 이름, 예: delete_event, update_event (나중에 send_mail)
    summary     TEXT    NOT NULL,           -- 버튼 위에 보여 줄 설명
    options     TEXT    NOT NULL,           -- JSON [{label, payload}] — 버튼 하나가 선택지 하나
    status      TEXT    NOT NULL DEFAULT 'pending',  -- pending | done | rejected | expired | failed
    message_id  INTEGER,                    -- 버튼을 단 텔레그램 메시지 (아직 안 보냈으면 NULL)
    result      TEXT,
    created_at  TEXT    NOT NULL,
    decided_at  TEXT
);
CREATE TABLE IF NOT EXISTS routing_log (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    text       TEXT    NOT NULL,           -- 사용자 메시지 (앞 200자)
    domains    TEXT    NOT NULL,           -- 라우터가 고른 분야, 예: "schedule,life"
    source     TEXT    NOT NULL,           -- router | fixed | fallback (라우터 실패)
    escalated  INTEGER NOT NULL DEFAULT 0, -- 분야 도구로 부족해서 전체 도구로 넓혔는지
    created_at TEXT    NOT NULL
);
"""


def _now() -> str:
    return datetime.now(config.TIMEZONE).isoformat(timespec="seconds")


@contextmanager
def _connect():
    config.DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(config.DB_PATH)
    conn.row_factory = sqlite3.Row
    try:
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db() -> None:
    with _connect() as conn:
        conn.executescript(SCHEMA)
        # 예전 DB에 나중에 생긴 칸 추가
        cols = {r["name"] for r in conn.execute("PRAGMA table_info(holdings)")}
        if "cost_krw" not in cols:
            conn.execute("ALTER TABLE holdings ADD COLUMN cost_krw REAL")


# ---------- 할 일 ----------

def add_todo(title: str, due: str | None = None) -> dict:
    if due:
        datetime.strptime(due, "%Y-%m-%d")  # 형식이 틀리면 ValueError
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO todos (title, due, created_at) VALUES (?, ?, ?)",
            (title.strip(), due, _now()),
        )
        return {"id": cur.lastrowid, "title": title.strip(), "due": due}


def list_todos(include_done: bool = False) -> list[dict]:
    sql = "SELECT id, title, due, done FROM todos"
    if not include_done:
        sql += " WHERE done = 0"
    # 마감일 있는 것 먼저(빠른 순), 마감 없는 것은 뒤로
    sql += " ORDER BY done, due IS NULL, due, id"
    with _connect() as conn:
        return [dict(r) for r in conn.execute(sql)]


def complete_todo(todo_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT id, title FROM todos WHERE id = ?", (todo_id,)).fetchone()
        if not row:
            return None
        conn.execute("UPDATE todos SET done = 1, done_at = ? WHERE id = ?", (_now(), todo_id))
        return dict(row)


def delete_todo(todo_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT id, title FROM todos WHERE id = ?", (todo_id,)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM todos WHERE id = ?", (todo_id,))
        return dict(row)


# ---------- 대화 기록 ----------

def save_turn(chat_id: int, user_text: str, assistant_text: str) -> None:
    """한 턴(사용자 발화 + 벌꿀오소리 답)을 함께 저장해 user/assistant 순서가 깨지지 않게 한다."""
    now = _now()
    with _connect() as conn:
        conn.executemany(
            "INSERT INTO messages (chat_id, role, content, created_at) VALUES (?, ?, ?, ?)",
            [(chat_id, "user", user_text, now), (chat_id, "assistant", assistant_text, now)],
        )


def recent_history(chat_id: int, turns: int) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT role, content FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT ?",
            (chat_id, turns * 2),
        ).fetchall()
    history = [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
    while history and history[0]["role"] != "user":  # 첫 메시지는 반드시 user
        history.pop(0)
    return history


def clear_history(chat_id: int) -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM messages WHERE chat_id = ?", (chat_id,))


# ---------- 장기 기억 ----------

def add_fact(content: str) -> dict:
    """사실을 저장한다. 똑같은 문장이 이미 있으면 새로 만들지 않고 기존 것을 돌려준다."""
    content = " ".join(content.split())
    if not content:
        raise ValueError("기억할 내용이 비어 있어요.")
    with _connect() as conn:
        row = conn.execute("SELECT id, content FROM facts WHERE content = ?", (content,)).fetchone()
        if row:
            return {**dict(row), "already_known": True}
        cur = conn.execute("INSERT INTO facts (content, created_at) VALUES (?, ?)", (content, _now()))
        return {"id": cur.lastrowid, "content": content}


def list_facts(limit: int | None = None) -> list[dict]:
    """오래된 것부터. limit을 주면 최근 limit개만 (순서는 오래된 것부터 유지)."""
    with _connect() as conn:
        if limit:
            rows = conn.execute(
                "SELECT id, content FROM (SELECT id, content FROM facts ORDER BY id DESC LIMIT ?) ORDER BY id",
                (limit,),
            )
        else:
            rows = conn.execute("SELECT id, content FROM facts ORDER BY id")
        return [dict(r) for r in rows]


def delete_fact(fact_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT id, content FROM facts WHERE id = ?", (fact_id,)).fetchone()
        if not row:
            return None
        conn.execute("DELETE FROM facts WHERE id = ?", (fact_id,))
        return dict(row)


# ---------- 위치 (최근 1건 + 기록) ----------

HISTORY_MIN_SEC = 30   # 실시간 공유는 몇 초마다 들어와서, 이 시간 안에
HISTORY_MIN_M = 30     # 이 거리보다 덜 움직였으면 기록에는 안 쌓는다


def _moved_m(lat1, lon1, lat2, lon2) -> float:
    import math
    dy = (lat2 - lat1) * 111_000
    dx = (lon2 - lon1) * 111_000 * math.cos(math.radians(lat1))
    return math.hypot(dx, dy)


def save_location(lat: float, lon: float, live: bool = False) -> None:
    now = _now()
    with _connect() as conn:
        conn.execute(
            "INSERT INTO location (id, lat, lon, updated_at) VALUES (1, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET lat = excluded.lat, lon = excluded.lon, updated_at = excluded.updated_at",
            (lat, lon, now),
        )
        last = conn.execute("SELECT lat, lon, created_at FROM location_history ORDER BY id DESC LIMIT 1").fetchone()
        if last:
            gap = (datetime.fromisoformat(now) - datetime.fromisoformat(last["created_at"])).total_seconds()
            if gap < HISTORY_MIN_SEC and _moved_m(last["lat"], last["lon"], lat, lon) < HISTORY_MIN_M:
                return
        conn.execute(
            "INSERT INTO location_history (lat, lon, live, created_at) VALUES (?, ?, ?, ?)",
            (lat, lon, int(live), now),
        )


def location_history_count() -> int:
    with _connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM location_history").fetchone()[0]


def recent_location(max_age_min: int) -> dict | None:
    """max_age_min분 안에 받은 위치만 돌려준다. 오래된 위치로 길을 안내하면 안 되니까."""
    with _connect() as conn:
        row = conn.execute("SELECT lat, lon, updated_at FROM location WHERE id = 1").fetchone()
    if not row:
        return None
    age = datetime.now(config.TIMEZONE) - datetime.fromisoformat(row["updated_at"])
    if age.total_seconds() > max_age_min * 60:
        return None
    return {**dict(row), "age_min": int(age.total_seconds() // 60)}


# ---------- 캡처 ----------

_CAPTURE_FIELDS = ("kind", "title", "summary", "text", "date", "time", "place", "suggested")


def add_capture(file_id: str, caption: str | None, data: dict) -> dict:
    caption = (caption or "").strip() or None
    values = {k: str(data.get(k) or "") for k in _CAPTURE_FIELDS}
    reason = caption or str(data.get("guess_reason") or "")  # 사용자가 적은 말이 있으면 그게 이유
    with _connect() as conn:
        cur = conn.execute(
            f"INSERT INTO captures (file_id, caption, {', '.join(_CAPTURE_FIELDS)}, reason, created_at) "
            f"VALUES (?, ?, {', '.join('?' * len(_CAPTURE_FIELDS))}, ?, ?)",
            (file_id, caption, *[values[k] for k in _CAPTURE_FIELDS], reason, _now()),
        )
        cap_id = cur.lastrowid
    return get_capture(cap_id)


def get_capture(cap_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM captures WHERE id = ?", (cap_id,)).fetchone()
    return dict(row) if row else None


def update_capture(cap_id: int, **fields) -> None:
    allowed = {k: v for k, v in fields.items() if k in ("status", "reason", "bot_message_id")}
    if not allowed:
        return
    with _connect() as conn:
        conn.execute(
            f"UPDATE captures SET {', '.join(f'{k} = ?' for k in allowed)} WHERE id = ?",
            (*allowed.values(), cap_id),
        )


def capture_by_message(bot_message_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM captures WHERE bot_message_id = ?", (bot_message_id,)).fetchone()
    return dict(row) if row else None


def captures_for_date(day: str) -> list[dict]:
    """그 날짜가 적힌 캡처 중 '별거 아님'이 아닌 것 (아침 브리핑용)."""
    with _connect() as conn:
        rows = conn.execute(
            "SELECT id, title, summary, time, place, reason, status FROM captures "
            "WHERE date = ? AND status != 'dismissed' ORDER BY time = '', time, id",
            (day,),
        )
        return [dict(r) for r in rows]


# ---------- 라우팅 기록 (잘못 분류한 경우를 찾아보는 용도) ----------

def log_route(text: str, domains: list[str], source: str, escalated: bool = False) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO routing_log (text, domains, source, escalated, created_at) VALUES (?, ?, ?, ?, ?)",
            (text[:200], ",".join(domains), source, int(escalated), _now()),
        )


def recent_routes(limit: int = 15) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM routing_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


# ---------- 나가기 전 알림 (같은 알림을 두 번 보내지 않게) ----------

def outing_stages(event_key: str) -> set[str]:
    with _connect() as conn:
        rows = conn.execute("SELECT stage FROM outing_alerts WHERE event_key = ?", (event_key,)).fetchall()
    return {r["stage"] for r in rows}


def mark_outing(event_key: str, *stages: str) -> None:
    with _connect() as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO outing_alerts (event_key, stage, sent_at) VALUES (?, ?, ?)",
            [(event_key, st, _now()) for st in stages],
        )


# ---------- 승인 요청 (되돌릴 수 없는 행동은 버튼을 눌러야 실행) ----------

def add_approval(kind: str, summary: str, options: list[dict]) -> int:
    import json
    with _connect() as conn:
        cur = conn.execute(
            "INSERT INTO approvals (kind, summary, options, created_at) VALUES (?, ?, ?, ?)",
            (kind, summary, json.dumps(options, ensure_ascii=False), _now()),
        )
        return cur.lastrowid


def _approval_row(row) -> dict:
    import json
    d = dict(row)
    d["options"] = json.loads(d["options"])
    return d


def get_approval(approval_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,)).fetchone()
    return _approval_row(row) if row else None


def unsent_approvals() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM approvals WHERE status = 'pending' AND message_id IS NULL ORDER BY id"
        ).fetchall()
    return [_approval_row(r) for r in rows]


def update_approval(approval_id: int, **fields) -> None:
    if "status" in fields and fields["status"] != "pending":
        fields.setdefault("decided_at", _now())
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _connect() as conn:
        conn.execute(f"UPDATE approvals SET {cols} WHERE id = ?", (*fields.values(), approval_id))


def claim_approval(approval_id: int) -> bool:
    """pending → running으로 한 번만 바꾼다. 버튼을 두 번 눌러도 한 번만 실행되게."""
    with _connect() as conn:
        cur = conn.execute("UPDATE approvals SET status = 'running' WHERE id = ? AND status = 'pending'", (approval_id,))
        return cur.rowcount == 1


# ---------- 메일 (분류·요약 결과만 저장. 본문은 Gmail에 있음) ----------

def known_mail_ids(account: str, ids: list[str]) -> set[str]:
    if not ids:
        return set()
    with _connect() as conn:
        rows = conn.execute(
            f"SELECT id FROM mails WHERE account = ? AND id IN ({','.join('?' * len(ids))})", (account, *ids)
        ).fetchall()
    return {r["id"] for r in rows}


def has_mail(account: str) -> bool:
    with _connect() as conn:
        return conn.execute("SELECT 1 FROM mails WHERE account = ? LIMIT 1", (account,)).fetchone() is not None


def save_mail(m: dict) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO mails (account, id, sender, subject, received_at, link, important, category, "
            "summary, action, deadline, notified, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (m["account"], m["id"], m["from"], m["subject"], m["received_at"], m["link"], int(m.get("important", False)),
             m.get("category", ""), m.get("summary", ""), m.get("action", ""), m.get("deadline", ""),
             int(m.get("notified", False)), _now()),
        )


def recent_mails(since: str, important_only: bool = False, limit: int = 30) -> list[dict]:
    q = "SELECT * FROM mails WHERE received_at >= ?" + (" AND important = 1" if important_only else "")
    with _connect() as conn:
        rows = conn.execute(q + " ORDER BY received_at DESC LIMIT ?", (since, limit)).fetchall()
    return [dict(r) for r in rows]


# ---------- 보유 종목 (로컬에만 저장) ----------

def list_holdings() -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM holdings ORDER BY market, symbol").fetchall()
    return [dict(r) for r in rows]


def upsert_holding(symbol: str, name: str, quantity: float, avg_price: float | None = None,
                   market: str = "US", currency: str = "USD", cost_krw: float | None = None) -> dict:
    symbol = symbol.strip().upper()
    if quantity <= 0:
        raise ValueError("수량은 0보다 커야 해요. 다 팔았으면 remove로 지워 주세요.")
    with _connect() as conn:
        conn.execute(
            "INSERT INTO holdings (symbol, name, market, quantity, avg_price, currency, cost_krw, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(symbol) DO UPDATE SET name = excluded.name, market = excluded.market, quantity = excluded.quantity, "
            "avg_price = COALESCE(excluded.avg_price, holdings.avg_price), currency = excluded.currency, "
            "cost_krw = COALESCE(excluded.cost_krw, holdings.cost_krw), updated_at = excluded.updated_at",
            (symbol, name, market, quantity, avg_price, currency, cost_krw, _now()),
        )
        return dict(conn.execute("SELECT * FROM holdings WHERE symbol = ?", (symbol,)).fetchone())


def remove_holding(symbol: str) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM holdings WHERE symbol = ?", (symbol.strip().upper(),)).fetchone()
        if row:
            conn.execute("DELETE FROM holdings WHERE symbol = ?", (row["symbol"],))
    return dict(row) if row else None


def clear_holdings() -> None:
    with _connect() as conn:
        conn.execute("DELETE FROM holdings")


def stock_alert_sent(symbol: str, day: str, level: float) -> bool:
    with _connect() as conn:
        return conn.execute("SELECT 1 FROM stock_alerts WHERE symbol = ? AND day = ? AND level = ?",
                            (symbol, day, level)).fetchone() is not None


def mark_stock_alert(symbol: str, day: str, level: float) -> None:
    with _connect() as conn:
        conn.execute("INSERT OR IGNORE INTO stock_alerts (symbol, day, level, sent_at) VALUES (?, ?, ?, ?)",
                     (symbol, day, level, _now()))


# ---------- 공모전·대외활동 (scout) ----------

def add_opportunities(items: list[dict]) -> list[dict]:
    """처음 보는 것만 저장하고, 새로 저장한 것들을 돌려준다."""
    new = []
    with _connect() as conn:
        for it in items:
            cur = conn.execute(
                "INSERT OR IGNORE INTO opportunities (source, source_id, title, org, kind, fields, deadline, url, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (it["source"], it["source_id"], it["title"], it["org"], it["kind"], it["fields"], it["deadline"],
                 it["url"], _now()),
            )
            if cur.rowcount:
                new.append(dict(conn.execute("SELECT * FROM opportunities WHERE id = ?", (cur.lastrowid,)).fetchone()))
    return new


def unscored_opportunities(limit: int = 200) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM opportunities WHERE score IS NULL ORDER BY id LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def score_opportunity(opp_id: int, score: int, interest: str, reason: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE opportunities SET score = ?, interest = ?, reason = ? WHERE id = ?",
                     (score, interest, reason, opp_id))


def get_opportunity(opp_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM opportunities WHERE id = ?", (opp_id,)).fetchone()
    return dict(row) if row else None


def set_opportunity_status(opp_id: int, status: str) -> None:
    with _connect() as conn:
        conn.execute("UPDATE opportunities SET status = ? WHERE id = ?", (status, opp_id))


def find_opportunities(min_score: int = 1, created_since: str | None = None, deadline_from: str | None = None,
                       deadline_to: str | None = None, keyword: str | None = None, statuses=("new",),
                       limit: int = 30) -> list[dict]:
    q = ["SELECT * FROM opportunities WHERE COALESCE(score, 0) >= ?"]
    args: list = [min_score]
    if statuses:
        q.append(f"AND status IN ({','.join('?' * len(statuses))})")
        args += list(statuses)
    if created_since:
        q.append("AND created_at >= ?")
        args.append(created_since)
    if deadline_from:
        q.append("AND deadline >= ?")
        args.append(deadline_from)
    if deadline_to:
        q.append("AND deadline != '' AND deadline <= ?")
        args.append(deadline_to)
    if keyword:
        q.append("AND (title LIKE ? OR org LIKE ? OR fields LIKE ? OR interest LIKE ?)")
        args += [f"%{keyword}%"] * 4
    q.append("ORDER BY score DESC, deadline, id")
    with _connect() as conn:
        rows = conn.execute(" ".join(q), args).fetchall()
    out, seen = [], set()
    for r in rows:  # 같은 공고가 위비티·링커리어에 둘 다 있으면 한 번만 (공백·기호만 빼고 비교. 괄호 속 회사명은 남김)
        key = re.sub(r"[\W_]+", "", r["title"]).lower()
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(r))
    return out[:limit]


def unchecked_eligibility(min_score: int, limit: int = 30) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute(
            "SELECT * FROM opportunities WHERE eligible = '' AND score >= ? AND status = 'new' ORDER BY score DESC, id LIMIT ?",
            (min_score, limit),
        ).fetchall()
    return [dict(r) for r in rows]


def set_eligibility(opp_id: int, eligible: str, note: str) -> None:
    with _connect() as conn:
        conn.execute(
            "UPDATE opportunities SET eligible = ?, eligibility = ?, "
            "status = CASE WHEN ? = 'no' AND status = 'new' THEN 'ineligible' ELSE status END WHERE id = ?",
            (eligible, note, eligible, opp_id),
        )


# ---------- 창업 기회: 현장 메모 · 주간 리포트 · 검증 미션 ----------

def add_pain(text: str, source: str = "pain") -> dict:
    text = text.strip()
    if not text:
        raise ValueError("메모 내용이 비어 있어요.")
    with _connect() as conn:
        cur = conn.execute("INSERT INTO pains (text, source, created_at) VALUES (?, ?, ?)", (text[:500], source, _now()))
        return dict(conn.execute("SELECT * FROM pains WHERE id = ?", (cur.lastrowid,)).fetchone())


def list_pains(since: str | None = None, limit: int = 200) -> list[dict]:
    q, args = "SELECT * FROM pains", []
    if since:
        q += " WHERE created_at >= ?"
        args.append(since)
    with _connect() as conn:
        rows = conn.execute(q + " ORDER BY id DESC LIMIT ?", (*args, limit)).fetchall()
    return [dict(r) for r in rows]


def add_idea_report(problems_json: str) -> int:
    with _connect() as conn:
        return conn.execute("INSERT INTO idea_reports (problems, created_at) VALUES (?, ?)", (problems_json, _now())).lastrowid


def get_idea_report(report_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM idea_reports WHERE id = ?", (report_id,)).fetchone()
    return dict(row) if row else None


def add_experiment(report_id: int | None, mission: str, why: str) -> dict:
    with _connect() as conn:
        cur = conn.execute("INSERT INTO experiments (report_id, mission, why, created_at) VALUES (?, ?, ?, ?)",
                           (report_id, mission, why, _now()))
        return dict(conn.execute("SELECT * FROM experiments WHERE id = ?", (cur.lastrowid,)).fetchone())


def recent_experiments(limit: int = 4) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM experiments ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def get_experiment(exp_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM experiments WHERE id = ?", (exp_id,)).fetchone()
    return dict(row) if row else None


def experiment_by_message(message_id: int) -> dict | None:
    with _connect() as conn:
        row = conn.execute("SELECT * FROM experiments WHERE message_id = ?", (message_id,)).fetchone()
    return dict(row) if row else None


def update_experiment(exp_id: int, **fields) -> None:
    if fields.get("status") in ("done", "skipped"):
        fields.setdefault("decided_at", _now())
    cols = ", ".join(f"{k} = ?" for k in fields)
    with _connect() as conn:
        conn.execute(f"UPDATE experiments SET {cols} WHERE id = ?", (*fields.values(), exp_id))


def set_problem_feedback(report_id: int, idx: int, title: str, reaction: str) -> None:
    with _connect() as conn:
        conn.execute(
            "INSERT INTO problem_feedback (report_id, idx, title, reaction, created_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(report_id, idx) DO UPDATE SET reaction = excluded.reaction",
            (report_id, idx, title, reaction, _now()),
        )


def recent_problem_feedback(limit: int = 12) -> list[dict]:
    with _connect() as conn:
        rows = conn.execute("SELECT * FROM problem_feedback ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]
