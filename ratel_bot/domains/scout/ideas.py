"""창업 기회 탐지 v1: 내 현장 메모(/pain)에서 문제 후보를 뽑고, '이번 주 검증 미션 하나'로 끝낸다.

원칙
- 1순위 데이터는 내 메모. 인터넷 수집은 아직 하지 않는다 (v2에서 후보 문제만 골라 근거를 찾을 예정).
- 리포트는 지난주 미션 확인으로 시작한다. 읽을거리가 아니라 행동이 목표라서.
- Sonnet이 근거로 댄 메모 번호를 코드가 확인한다. 없는 메모를 근거로 든 문제는 버린다 (지어내기 방지).
- 점수(1~5점)는 매기지 않는다. 근거와 반론을 글로 쓰고, 판단은 내가 한다.
- 미션을 2주 연속 못 했으면 더 작은 미션을 낸다.
"""
import json
from datetime import datetime, timedelta

from ...core import config, storage
from ...core.profile import load_profile

WEEK = timedelta(days=7)
CONTEXT_WEEKS = 8      # 이번 주 메모가 없을 때 참고할 과거 메모 범위
MAX_PROBLEMS = 3

SCHEMA = {
    "type": "object",
    "properties": {
        "problems": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "문제 이름 20자 안쪽"},
                    "who": {"type": "string", "description": "누가 겪나 (구체적으로: '막차 놓친 수도권 통학 대학생')"},
                    "pain": {"type": "string", "description": "무엇이 불편한가 한 줄"},
                    "current_alternative": {"type": "string", "description": "지금 사람들이 어떻게 버티나 (모르면 '모름')"},
                    "evidence": {"type": "array", "items": {"type": "integer"}, "description": "근거가 된 메모 번호들"},
                    "doubt": {"type": "string", "description": "이 문제가 사실은 작거나 이미 해결됐을 수 있는 가장 강한 이유 한 줄"},
                },
                "required": ["title", "who", "pain", "current_alternative", "evidence", "doubt"],
                "additionalProperties": False,
            },
        },
        "mission": {
            "type": "object",
            "properties": {
                "task": {"type": "string", "description": "이번 주에 할 검증 행동 하나 (누구에게·어디서·무엇을)"},
                "why": {"type": "string", "description": "이걸 하면 무엇을 알게 되나 한 줄"},
                "done_when": {"type": "string", "description": "완료 기준 (예: '3명에게 들은 금액 적기')"},
                "minutes": {"type": "integer", "description": "예상 소요 시간(분)"},
            },
            "required": ["task", "why", "done_when", "minutes"],
            "additionalProperties": False,
        },
        "note": {"type": "string", "description": "메모가 적거나 패턴이 약하면 그 사실과 다음 주 메모 팁 한 줄. 없으면 빈 문자열"},
    },
    "required": ["problems", "mission", "note"],
    "additionalProperties": False,
}

PROMPT = """{user}의 현장 메모(직접 겪거나 본 불편)를 보고 창업 기회가 될 '문제 후보'를 최대 {max_problems}개 고르고, 이번 주 검증 미션을 하나 내.

{user}의 기준: 수백만 명이 자주 겪는 문제인가, 쉽게 못 따라 하는 요소(데이터·현장·네트워크)가 있나, AI가 좋아져도 가치가 남나,
혼자 1년 안에 검증할 수 있나, 일상·도시·이동 분야인가.

규칙:
- 문제는 반드시 아래 메모에서만 뽑아. evidence에는 근거가 된 메모 번호를 넣어. 메모에 없는 문제를 지어내지 마.
- 같은 불편이 여러 메모에 나오면 묶어. 한 번만 나온 건 약한 신호라고 doubt에 적어.
- 점수는 매기지 마. doubt에는 일부러 반대 입장에서 가장 강한 반론을 써 (이미 있는 서비스, 빅테크가 할 가능성, 사실은 드문 문제).
- 메모가 적거나 패턴이 없으면 억지로 {max_problems}개를 채우지 마. note에 솔직하게 적어.
- 미션은 '만들기'가 아니라 '확인하기'야: 사람에게 묻기(얼마 썼어? 어떻게 해결했어?), 현장에서 세어 보기, 기존 서비스 써 보기.
  {user}가 실제로 갈 수 있는 곳(프로필의 학교·일터·자주 가는 곳)에서 할 수 있게. 막연한 '조사하기', '브레인스토밍' 금지.
- 미션 크기: {mission_size}
{feedback_block}
지난 미션:
{past_missions}

{user} 프로필:
{profile}

이번 주 메모 ({week_count}개):
{week_notes}

참고용 지난 메모 (최근 {context_weeks}주, 이번 주 제외):
{old_notes}"""


def _fmt_notes(notes: list[dict]) -> str:
    return "\n".join(f"#{n['id']} ({n['created_at'][:10]}) {n['text']}" for n in reversed(notes)) or "(없음)"


def skipped_streak(exps: list[dict]) -> int:
    """최근 미션부터 연속으로 못 한(또는 답이 없는) 횟수."""
    n = 0
    for e in exps:
        if e["status"] == "done":
            break
        n += 1
    return n


def execution_rate(exps: list[dict]) -> tuple[int, int]:
    return sum(e["status"] == "done" for e in exps), len(exps)


def _mission_size(streak: int) -> str:
    if streak >= 2:
        return f"지난 미션을 {streak}번 연속 못 했어. 30분 안에 끝나는 아주 작은 미션으로 (예: 친구 1명에게 질문 하나)."
    return "2시간 안에 끝나는 크기로."


def gather(now: datetime) -> dict:
    week_since = (now - WEEK).isoformat(timespec="seconds")
    ctx_since = (now - CONTEXT_WEEKS * WEEK).isoformat(timespec="seconds")
    week = storage.list_pains(since=week_since)
    week_ids = {p["id"] for p in week}
    old = [p for p in storage.list_pains(since=ctx_since) if p["id"] not in week_ids]
    exps = storage.recent_experiments(4)
    return {"week": week, "old": old, "experiments": exps, "feedback": storage.recent_problem_feedback()}


def _feedback_block(fb: list[dict]) -> str:
    if not fb:
        return ""
    liked = [f["title"] for f in fb if f["reaction"] == "like"]
    disliked = [f["title"] for f in fb if f["reaction"] == "dislike"]
    lines = ["", f"{config.USER_NAME}의 지난 반응 (취향 참고):"]
    if liked:
        lines.append("⭐ 관심: " + ", ".join(liked))
    if disliked:
        lines.append("👎 별로: " + ", ".join(disliked))
    return "\n".join(lines) + "\n"


def _past_missions(exps: list[dict]) -> str:
    if not exps:
        return "(아직 없음)"
    label = {"done": "했음", "skipped": "못 함", "assigned": "답 없음"}
    return "\n".join(f"- {e['created_at'][:10]} {e['mission']} → {label.get(e['status'], e['status'])}"
                     + (f" / 알게 된 것: {e['result']}" if e["result"] else "") for e in exps)


async def generate(client, data: dict, now: datetime) -> dict:
    streak = skipped_streak(data["experiments"])
    resp = await client.messages.create(
        model=config.IDEA_MODEL or config.MODEL,
        max_tokens=6000,
        output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
        messages=[{"role": "user", "content": PROMPT.format(
            user=config.USER_NAME, max_problems=MAX_PROBLEMS, mission_size=_mission_size(streak),
            feedback_block=_feedback_block(data["feedback"]), past_missions=_past_missions(data["experiments"]),
            profile=load_profile() or "(없음)", week_count=len(data["week"]), week_notes=_fmt_notes(data["week"]),
            context_weeks=CONTEXT_WEEKS, old_notes=_fmt_notes(data["old"]),
        )}],
    )
    if resp.stop_reason == "refusal":
        raise RuntimeError("리포트 생성 거부")
    out = json.loads(next(b.text for b in resp.content if b.type == "text"))
    # 근거 확인: 실제 메모 번호만 남기고, 근거가 하나도 없는 문제는 버린다
    valid = {p["id"] for p in data["week"] + data["old"]}
    problems = []
    for p in out["problems"]:
        p["evidence"] = [i for i in p["evidence"] if i in valid]
        if p["evidence"]:
            problems.append(p)
    out["problems"] = problems[:MAX_PROBLEMS]
    return out


def format_report(out: dict, data: dict, report_id: int, exp: dict) -> tuple[str, list[list[tuple[str, str]]]]:
    notes = {p["id"]: p["text"] for p in data["week"] + data["old"]}
    done, total = execution_rate(data["experiments"])
    rate = f" · 최근 미션 {done}/{total} 실행" if total else ""
    lines = [f"🔎 이번 주 창업 기회 리포트 (메모 {len(data['week'])}개{rate})", ""]
    rows = []
    for n, p in enumerate(out["problems"], 1):
        ev = " / ".join(f"#{i} \"{notes[i][:30]}\"" for i in p["evidence"][:3])
        lines += [
            f"{n}. {p['title']}",
            f"   누가: {p['who']}",
            f"   불편: {p['pain']}",
            f"   지금 대안: {p['current_alternative']}",
            f"   근거: {ev}" + (f" 외 {len(p['evidence']) - 3}개" if len(p["evidence"]) > 3 else ""),
            f"   ⚠️ 반론: {p['doubt']}",
            "",
        ]
        rows.append([(f"⭐{n}", f"idea:{report_id}:{n}:like"), (f"👎{n}", f"idea:{report_id}:{n}:dislike")])
    if not out["problems"]:
        lines += ["이번 주엔 묶을 만한 문제가 안 보여요.", ""]
    if out.get("note"):
        lines += [f"📝 {out['note']}", ""]
    m = out["mission"]
    lines += [f"🧪 이번 주 미션 (약 {m['minutes']}분)", f"   {m['task']}", f"   왜: {m['why']}", f"   완료 기준: {m['done_when']}",
              "", "해 보고 이 메시지에 답장으로 알게 된 걸 적어 주세요."]
    rows.append([("🧪 할 일로 넣기", f"exp:{exp['id']}:todo")])
    return "\n".join(lines), rows


def check_text(exp: dict) -> tuple[str, list[list[tuple[str, str]]]]:
    text = f"🧪 지난주 미션 확인\n{exp['mission']}\n\n했어요? 했으면 이 메시지에 답장으로 알게 된 걸 적어 주세요."
    return text, [[("✅ 했어", f"exp:{exp['id']}:done"), ("❌ 못 했어", f"exp:{exp['id']}:skip")]]


def nudge_text() -> str:
    return ("🔎 이번 주 창업 기회 리포트\n최근 메모가 없어서 이번 주는 쉴게요.\n\n"
            "불편을 겪으면 바로 남겨 주세요:\n/pain 버스 끊겨서 택시비 3만 원 나옴\n캡처에는 [💡 불편] 버튼도 있어요.")


async def build(client, now: datetime | None = None) -> dict:
    """{check: (글, 버튼) 또는 None, report: (글, 버튼), experiment, report_id}. 메모가 전혀 없으면 report만 안내 글."""
    now = now or datetime.now(config.TIMEZONE)
    data = gather(now)
    prev = data["experiments"][0] if data["experiments"] else None
    check = check_text(prev) if prev and prev["status"] == "assigned" else None
    if not data["week"] and not data["old"]:
        return {"check": check, "report": (nudge_text(), []), "experiment": None, "report_id": None, "prev": prev}
    out = await generate(client, data, now)
    report_id = storage.add_idea_report(json.dumps(out["problems"], ensure_ascii=False))
    m = out["mission"]
    exp = storage.add_experiment(report_id, m["task"], f"{m['why']} / 완료 기준: {m['done_when']}")
    return {"check": check, "report": format_report(out, data, report_id, exp), "experiment": exp,
            "report_id": report_id, "prev": prev}


# ---------- 버튼·답장 (Claude 호출 없음) ----------

def apply_idea_button(report_id: int, idx: int, reaction: str) -> str:
    rep = storage.get_idea_report(report_id)
    if not rep:
        return "그 리포트를 못 찾았어요."
    problems = json.loads(rep["problems"])
    if not 1 <= idx <= len(problems):
        return "모르는 번호예요."
    storage.set_problem_feedback(report_id, idx, problems[idx - 1]["title"], reaction)
    return ("⭐ 관심 표시: " if reaction == "like" else "👎 별로 표시: ") + problems[idx - 1]["title"]


def apply_exp_button(exp_id: int, action: str) -> str:
    exp = storage.get_experiment(exp_id)
    if not exp:
        return "그 미션을 못 찾았어요."
    if action == "todo":
        t = storage.add_todo(f"[검증] {exp['mission']}"[:80], (datetime.now(config.TIMEZONE) + WEEK).date().isoformat())
        return f"✅ 할 일 추가: #{t['id']} (~{t['due']})"
    if action == "done":
        storage.update_experiment(exp_id, status="done")
        return "👍 했다고 기록했어요. 알게 된 걸 이 메시지에 답장으로 적어 주면 다음 리포트에 반영돼요."
    if action == "skip":
        storage.update_experiment(exp_id, status="skipped")
        return "괜찮아요. 다음 미션은 더 작게 낼게요."
    return "모르는 버튼이에요."


def record_result(exp_id: int, text: str) -> str:
    storage.update_experiment(exp_id, status="done", result=text.strip()[:1000])
    return "🧪 미션 결과를 기록했어요. 다음 리포트에서 이걸 바탕으로 다음 미션을 낼게요."
