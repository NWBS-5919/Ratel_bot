"""벌꿀오소리 실행 파일: python main.py"""
import asyncio
import logging
import os
from datetime import datetime, timedelta
from datetime import time as dtime

from telegram import InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ChatAction
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

from ratel_bot.core import approval, config, notify, storage
from ratel_bot.core.agent import Agent
from ratel_bot.core.profile import load_profile
from ratel_bot.core.router import Router
from ratel_bot.domains.inbox import captures
from ratel_bot.domains.scout import ideas
from ratel_bot.domains.stock import holdings_import
from ratel_bot.collectors.nightly import run_nightly
from ratel_bot.core import plan
from ratel_bot.watchers import digest
from ratel_bot.watchers.briefing import build_briefing
from ratel_bot.watchers.mail import MailWatcher
from ratel_bot.watchers.outing import OutingWatcher
from ratel_bot.watchers.stock import StockWatcher

_handlers: list[logging.Handler] = [logging.StreamHandler()]
if os.getenv("JARVIS_LOG_FILE"):  # 서버(윈도우 작업 스케줄러)에서는 화면이 없어서 파일로 남긴다 (5MB씩 3개)
    from logging.handlers import RotatingFileHandler

    _handlers.append(RotatingFileHandler(os.environ["JARVIS_LOG_FILE"], maxBytes=5_000_000, backupCount=3, encoding="utf-8"))
logging.basicConfig(format="%(asctime)s %(levelname)s %(name)s: %(message)s", level=logging.INFO, handlers=_handlers)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger("ratel_bot")

async def send_long(bot, chat_id: int, text: str) -> None:
    """대화 답장: 내가 말을 걸었을 때라 알림 금지 시간과 상관없이 소리 있게 보낸다."""
    await notify.send(bot, text, chat_id=chat_id, urgent=True)


async def reply_and_approvals(bot, chat_id: int, text: str, reply_markup=None) -> None:
    """답장을 보내고, 이번 대화에서 생긴 승인 요청(일정 삭제 등)이 있으면 버튼을 이어서 보낸다."""
    await notify.send(bot, text, chat_id=chat_id, urgent=True, reply_markup=reply_markup)
    await approval.send_pending(bot, chat_id)


def is_owner(update: Update) -> bool:
    return bool(config.ALLOWED_CHAT_ID) and update.effective_chat.id == config.ALLOWED_CHAT_ID


async def ask_bot(context, chat_id: int, text: str, images=None, fixed_domains: list[str] | None = None) -> str:
    """분야 고르기(라우터) → 그 분야 도구로 실행 → 라우팅 기록. 예외는 호출한 쪽에서 처리."""
    agent: Agent = context.application.bot_data["agent"]
    router: Router = context.application.bot_data["router"]
    history = storage.recent_history(chat_id, config.HISTORY_TURNS)
    if fixed_domains:
        domains, source = fixed_domains, "fixed"
    else:
        domains, source = await router.route(text, history)
    trace: dict = {}
    try:
        return await agent.run(history, text, images=images, domains=domains, trace=trace)
    finally:
        storage.log_route(text, trace.get("domains", domains), source, trace.get("escalated", False))
        log.info("라우팅: %s → %s%s", source, ",".join(trace.get("domains", domains)),
                 " (전체 도구로 넓힘)" if trace.get("escalated") else "")


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if not config.ALLOWED_CHAT_ID:
        await update.message.reply_text(
            f"이 채팅의 ID는 {chat_id} 이에요.\n.env의 ALLOWED_CHAT_ID에 넣고 봇을 다시 실행하세요."
        )
        return
    if not is_owner(update):
        return
    await update.message.reply_text(
        "벌꿀오소리(RatelBot) 🦡 대기 중이에요.\n"
        "예) 내일 오후 3시에 KHUDA 회의 잡아줘 / 금요일까지 리포트 쓰기 할 일 추가 / 오늘 할 일 뭐 있어?\n"
        "길찾기) 📎 → 위치를 보낸 뒤 \"강남역에 7시까지 가야 해\"\n"
        "캡처) 스크린샷만 보내면 정리해 두고, 날짜가 있으면 그날 아침에 다시 알려 줘요\n"
        "주식) 증권사 앱 잔고 화면에 '보유종목'이라고 적어 보내면 보유 종목으로 저장해요\n"
        "사진 질문) 사진에 \"이거 어디야?\"처럼 질문을 붙이면 바로 답해요\n\n"
        "/briefing 지금 브리핑 받기\n/todos 할 일 목록\n/memory 프로필과 기억 보기\n/routes 최근 분야 분류 보기\n/pain 불편 메모 (창업 기회)\n/ideareport 창업 리포트 지금 받기\n/reset 대화 맥락 초기화"
    )


async def on_message(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_owner(update):
        if not config.ALLOWED_CHAT_ID:
            await start(update, context)
        return  # 주인이 아니면 무시

    chat_id, text = update.effective_chat.id, update.message.text

    # 검증 미션 메시지에 답장한 거면 그 말을 '미션 결과'로 저장 (Claude 호출 없음)
    replied = update.message.reply_to_message
    exp = storage.experiment_by_message(replied.message_id) if replied else None
    if exp:
        await update.message.reply_text(ideas.record_result(exp["id"], text))
        storage.save_turn(chat_id, f"[미션 결과] {text}", f"[검증 미션 '{exp['mission']}' 결과 저장]")
        return

    # 캡처 메시지에 답장한 거면 그 말을 '캡처한 이유'로 저장 (Claude 호출 없음)
    cap = storage.capture_by_message(replied.message_id) if replied else None
    if cap:
        storage.update_capture(cap["id"], reason=text)
        await update.message.reply_text(f"캡처 #{cap['id']} 이유를 저장했어요: {text}")
        return

    await context.bot.send_chat_action(chat_id, ChatAction.TYPING)
    try:
        answer = await ask_bot(context, chat_id, text)
    except Exception as e:
        log.exception("응답 생성 실패")
        await update.message.reply_text(f"앗, 오류가 났어요: {type(e).__name__}. 터미널 로그를 확인해 주세요.")
        return
    storage.save_turn(chat_id, text, answer)
    await reply_and_approvals(context.bot, chat_id, answer)


async def on_location(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """위치 보내기·실시간 위치 공유를 받아 저장한다. 실시간 공유의 갱신은 '수정된 메시지'로 들어온다."""
    if not is_owner(update):
        return
    msg = update.effective_message
    storage.save_location(msg.location.latitude, msg.location.longitude, live=bool(update.edited_message))
    if update.edited_message:  # 실시간 위치 갱신: 조용히 저장만
        return

    # 위치를 보낸 것도 대화의 한 턴으로 처리한다.
    # 예) 벌꿀오소리가 "위치 보내 주세요"라고 했으면 이어서 길을 찾고, 아니면 어디로 갈지 묻는다.
    chat_id = update.effective_chat.id
    text = "(현재 위치를 보냈어)" + (" (실시간 위치 공유 중)" if msg.location.live_period else "")
    await context.bot.send_chat_action(chat_id, ChatAction.TYPING)
    try:
        answer = await ask_bot(context, chat_id, text, fixed_domains=["life"])
    except Exception as e:
        log.exception("응답 생성 실패")
        await msg.reply_text(f"위치는 저장했는데 답을 만들다 오류가 났어요: {type(e).__name__}")
        return
    storage.save_turn(chat_id, text, answer)
    await reply_and_approvals(context.bot, chat_id, answer)


async def _download_image(context, msg) -> tuple[str, bytes, str]:
    """(file_id, 이미지 바이트, media_type). 압축 사진은 가장 큰 크기(긴 변 약 1280px), 원본 파일은 줄여서."""
    if msg.photo:
        file_id = msg.photo[-1].file_id
        return file_id, bytes(await (await context.bot.get_file(file_id)).download_as_bytearray()), "image/jpeg"
    file_id = msg.document.file_id
    raw = bytes(await (await context.bot.get_file(file_id)).download_as_bytearray())
    data, media_type = captures.shrink(raw)
    return file_id, data, media_type


async def _save_capture(context, reply_to, chat_id: int, file_id: str, data: bytes, media_type: str,
                        reason: str | None) -> None:
    """한 번 분석 → 글 기록 저장 → 이유 버튼이 달린 답장."""
    agent: Agent = context.application.bot_data["agent"]
    try:
        analysis = await captures.analyze(agent, data, media_type, reason)
    except Exception as e:
        log.exception("캡처 분석 실패")
        await reply_to.reply_text(f"캡처를 분석하다 오류가 났어요: {type(e).__name__}")
        return
    cap = storage.add_capture(file_id, reason, analysis)
    keyboard = InlineKeyboardMarkup(
        [[InlineKeyboardButton(label, callback_data=cb) for label, cb in row] for row in captures.buttons(cap)]
    )
    sent = await reply_to.reply_text(captures.reply_text(cap), reply_markup=keyboard)
    storage.update_capture(cap["id"], bot_message_id=sent.message_id)
    # 대화 기록에는 사진 대신 한 줄만 남겨서, 이후 대화에서 사진 토큰이 다시 들지 않게 한다
    storage.save_turn(
        chat_id,
        "[캡처를 보냄]" + (f" {reason}" if reason else ""),
        f"[캡처 #{cap['id']} 저장: {cap['title']} — {cap['summary']}"
        + (f" ({cap['date']} {cap['time']} {cap['place']})".replace("  ", " ") if cap["date"] or cap["place"] else "")
        + "]",
    )


async def _import_holdings(context, msg, chat_id: int, data: bytes, media_type: str) -> None:
    agent: Agent = context.application.bot_data["agent"]
    try:
        extracted = await holdings_import.extract(agent, data, media_type)
        text, _ = await asyncio.to_thread(holdings_import.request_save, extracted)
    except Exception as e:
        log.exception("보유 종목 사진 분석 실패")
        await msg.reply_text(f"잔고 사진을 읽다 오류가 났어요: {type(e).__name__}")
        return
    await reply_and_approvals(context.bot, chat_id, text)
    storage.save_turn(chat_id, f"[잔고 사진을 보냄] {msg.caption}", f"[보유 종목 사진 분석]\n{text}")


PENDING_PHOTOS_MAX = 50  # '캡처로도 저장' 버튼용으로 기억해 둘 최근 질문 사진 수


async def on_photo(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """사진만·설명 붙은 사진 → 캡처 인박스 / 질문 붙은 사진 → 사진을 보고 바로 답."""
    if not is_owner(update):
        return
    msg = update.effective_message
    chat_id = update.effective_chat.id
    await context.bot.send_chat_action(chat_id, ChatAction.TYPING)
    file_id, data, media_type = await _download_image(context, msg)

    if holdings_import.is_holdings_caption(msg.caption):  # 증권사 잔고 화면 → 보유 종목 저장 (승인 버튼)
        await _import_holdings(context, msg, chat_id, data, media_type)
        return
    if not captures.is_question(msg.caption):
        await _save_capture(context, msg, chat_id, file_id, data, media_type, msg.caption)
        return

    # 질문: 사진은 이번 요청에만 넣고, 대화 기록에는 글만 남긴다
    try:
        answer = await ask_bot(context, chat_id, msg.caption, images=[(data, media_type)])
    except Exception as e:
        log.exception("사진 질문 응답 실패")
        await msg.reply_text(f"앗, 오류가 났어요: {type(e).__name__}. 터미널 로그를 확인해 주세요.")
        return
    storage.save_turn(chat_id, f"[사진과 함께] {msg.caption}", answer)

    pending = context.application.bot_data.setdefault("pending_photos", {})
    pending[msg.message_id] = file_id
    while len(pending) > PENDING_PHOTOS_MAX:
        pending.pop(next(iter(pending)))
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton("📥 캡처로도 저장", callback_data=f"capsave:{msg.message_id}")]])
    await reply_and_approvals(context.bot, chat_id, answer, reply_markup=keyboard)


async def on_capsave_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """질문으로 처리한 사진을 나중에 캡처 인박스에 넣는다 (이때 한 번 더 분석)."""
    query = update.callback_query
    await query.answer()
    if not is_owner(update):
        return
    photo_msg_id = int(query.data.split(":")[1])
    file_id = context.application.bot_data.get("pending_photos", {}).pop(photo_msg_id, None)
    await query.edit_message_reply_markup(reply_markup=None)
    if not file_id:
        await query.message.reply_text("벌꿀오소리를 다시 켠 뒤라 그 사진을 못 찾았어요. 사진만 다시 보내 주세요.")
        return
    data = bytes(await (await context.bot.get_file(file_id)).download_as_bytearray())
    media_type = "image/jpeg"
    if not data.startswith(b"\xff\xd8"):  # 원본 파일(PNG 등)이면 줄여서 JPEG로
        data, media_type = captures.shrink(data)
    await _save_capture(context, query.message, update.effective_chat.id, file_id, data, media_type, None)


async def on_capture_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    if not is_owner(update):
        await query.answer()
        return
    try:
        _, cap_id, action = query.data.split(":")
        result = await asyncio.to_thread(captures.apply_action, int(cap_id), action)
    except Exception as e:
        log.exception("캡처 버튼 처리 실패")
        result = f"처리하다 오류가 났어요: {type(e).__name__}: {e}"
    await query.answer()
    done = not result.startswith(("날짜를 못 읽어서", "캘린더가 연결되지", "처리하다 오류"))
    text = f"{query.message.text}\n\n→ {result}"
    # 처리됐으면 버튼을 없애고, 실패했으면 다른 버튼을 누를 수 있게 남긴다
    await query.edit_message_text(text, reply_markup=None if done else query.message.reply_markup)


async def on_approval_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """승인 버튼(일정 삭제·수정 등). 누른 버튼만 실행하고 Claude는 부르지 않는다."""
    query = update.callback_query
    await query.answer()
    if not is_owner(update):
        return
    _, ap_id, choice = query.data.split(":")
    result = await approval.decide_async(int(ap_id), choice)
    await query.edit_message_text(f"{query.message.text}\n\n→ {result}", reply_markup=None)
    # 다음 대화에서 벌꿀오소리가 결과를 알 수 있게 기록에 한 줄 남긴다
    storage.save_turn(update.effective_chat.id, f"[버튼 누름: {choice}]", f"[승인 요청 #{ap_id} 결과: {result}]")


async def briefing_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_owner(update):
        return
    await context.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)
    text = await build_briefing(context.application.bot_data["agent"])
    await send_long(context.bot, update.effective_chat.id, text)


async def todos_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_owner(update):
        return
    todos = storage.list_todos()
    if not todos:
        await update.message.reply_text("남은 할 일이 없어요.")
        return
    lines = [f"#{t['id']} {t['title']}" + (f" ~{t['due']}" if t["due"] else "") for t in todos]
    await update.message.reply_text("\n".join(lines))


async def memory_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_owner(update):
        return
    profile = load_profile()
    if profile:
        head = f"[프로필 · {len(profile)}자]\n{profile}"
        if len(profile) > config.PROFILE_MAX_CHARS:
            head += f"\n(권장 {config.PROFILE_MAX_CHARS}자보다 길어요. 줄이면 비용이 줄어요.)"
    else:
        head = "[프로필] 비어 있어요. profile.md를 채워 주세요."

    facts = storage.list_facts()
    if facts:
        body = "[기억]\n" + "\n".join(f"#{f['id']} {f['content']}" for f in facts)
        body += "\n\n지우려면 \"#번호 잊어줘\"라고 말해 주세요."
    else:
        body = "[기억] 아직 없어요. 대화하면서 알려 주세요."
    await send_long(context.bot, update.effective_chat.id, f"{head}\n\n{body}")


async def routes_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """최근 라우팅 결과. 잘못 분류된 게 보이면 라우터 지시문이나 분야 설명을 고친다."""
    if not is_owner(update):
        return
    rows = storage.recent_routes(15)
    if not rows:
        await update.message.reply_text("아직 라우팅 기록이 없어요.")
        return
    lines = []
    for r in reversed(rows):
        mark = " ⤴전체" if r["escalated"] else ""
        src = "" if r["source"] == "router" else f" ({r['source']})"
        lines.append(f"{r['created_at'][5:16].replace('T', ' ')} [{r['domains']}{src}{mark}] {r['text'][:40]}")
    await send_long(context.bot, update.effective_chat.id, "최근 라우팅\n" + "\n".join(lines)
                    + "\n\n⤴전체 = 고른 분야 도구로 부족해서 전체 도구로 넓힌 경우")


async def pain_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/pain 버스 끊겨서 택시비 3만 원 → 창업 기회 탐지용 현장 메모 (Claude 호출 없음)."""
    if not is_owner(update):
        return
    text = " ".join(context.args).strip()
    if not text:
        notes = storage.list_pains(limit=5)
        recent = "\n".join(f"#{n['id']} {n['text']}" for n in notes) or "(아직 없음)"
        await update.message.reply_text(f"사용법: /pain 겪은 불편 한 줄\n예) /pain 버스 끊겨서 택시비 3만 원 나옴\n\n최근 메모:\n{recent}")
        return
    note = storage.add_pain(text)
    count = len(storage.list_pains(since=(datetime.now(config.TIMEZONE) - timedelta(days=7)).isoformat(timespec="seconds")))
    await update.message.reply_text(f"💡 메모 #{note['id']} 저장 (이번 주 {count}개). 일요일 {config.IDEA_REPORT_TIME} 리포트에 들어가요.")


async def send_idea_report(bot, agent: Agent) -> None:
    """일요일 리포트: ① 지난주 미션 확인 → ② 문제 후보 + 이번 주 미션."""
    out = await ideas.build(agent.client)
    if out["check"]:
        text, rows = out["check"]
        msg = await bot.send_message(config.ALLOWED_CHAT_ID, text, reply_markup=_keyboard(rows))
        storage.update_experiment(out["prev"]["id"], message_id=msg.message_id)
    text, rows = out["report"]
    msg = await bot.send_message(config.ALLOWED_CHAT_ID, text, reply_markup=_keyboard(rows) if rows else None)
    if out["experiment"]:
        storage.update_experiment(out["experiment"]["id"], message_id=msg.message_id)


def _keyboard(rows):
    return InlineKeyboardMarkup([[InlineKeyboardButton(l, callback_data=cb) for l, cb in row] for row in rows])


async def idea_report_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    try:
        await send_idea_report(context.bot, context.application.bot_data["agent"])
    except Exception:
        log.exception("창업 기회 리포트 실패")


async def idea_report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """/ideareport: 일요일을 기다리지 않고 지금 리포트 받기."""
    if not is_owner(update):
        return
    await context.bot.send_chat_action(update.effective_chat.id, ChatAction.TYPING)
    try:
        await send_idea_report(context.bot, context.application.bot_data["agent"])
    except Exception as e:
        log.exception("창업 기회 리포트 실패")
        await update.message.reply_text(f"리포트를 만들다 오류가 났어요: {type(e).__name__}")


async def on_idea_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """⭐/👎(문제 반응), 🧪(미션 할 일·했어·못 했어). Claude 호출 없음."""
    query = update.callback_query
    await query.answer()
    if not is_owner(update):
        return
    parts = query.data.split(":")
    if parts[0] == "idea":
        result = await asyncio.to_thread(ideas.apply_idea_button, int(parts[1]), int(parts[2]), parts[3])
    else:
        result = await asyncio.to_thread(ideas.apply_exp_button, int(parts[1]), parts[2])
        if parts[2] in ("done", "skip"):
            await query.edit_message_reply_markup(reply_markup=None)
    await query.message.reply_text(result)


async def reset_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_owner(update):
        return
    storage.clear_history(update.effective_chat.id)
    await update.message.reply_text("대화 맥락을 비웠어요. (할 일·일정·장기 기억은 그대로예요)")


async def morning_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    text = await build_briefing(context.application.bot_data["agent"])
    await notify.send(context.bot, text)


async def mail_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """새 메일: 몇 분마다 받은편지함을 보고 중요한 메일만 바로 알린다."""
    watcher: MailWatcher = context.application.bot_data["mail"]
    try:
        await watcher.check()
    except Exception:
        log.exception("메일 확인 실패 (다음 주기에 다시 시도)")


async def stock_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """보유 종목 급변: 미국 정규장 동안만 시세를 본다 (장 밖이면 바로 끝남, 호출 0)."""
    watcher: StockWatcher = context.application.bot_data["stock"]
    try:
        await watcher.check()
    except Exception:
        log.exception("주식 확인 실패 (다음 주기에 다시 시도)")


async def plan_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """하루 한 번: 노션의 계획 문서를 읽어 data/plan.md에 둔다 (실패하면 이전 것을 그대로 씀)."""
    await asyncio.to_thread(plan.sync)


async def scout_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """매일 밤: 공모전·대외활동 수집 → 관심도 평가 → 지원 자격 확인. 보내는 메시지 없음."""
    try:
        await run_nightly(context.application.bot_data["agent"].client)
    except Exception:
        log.exception("공모전 수집 실패 (내일 밤 다시)")


async def digest_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """일요일 저녁: 이번 주 추천 공모전·대외활동."""
    out = await asyncio.to_thread(digest.digest)
    if not out:
        return
    text, rows = out
    keyboard = InlineKeyboardMarkup([[InlineKeyboardButton(l, callback_data=cb) for l, cb in row] for row in rows])
    await notify.send(context.bot, text, reply_markup=keyboard)


async def on_opportunity_button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    await query.answer()
    if not is_owner(update):
        return
    _, opp_id, action = query.data.split(":")
    result = await asyncio.to_thread(digest.apply_button, int(opp_id), action)
    await query.message.reply_text(result)


async def outing_job(context: ContextTypes.DEFAULT_TYPE) -> None:
    """나가기 전 알림: 몇 분마다 캘린더를 보고 출발 1시간 전·직전에 알린다."""
    watcher: OutingWatcher = context.application.bot_data["outing"]
    try:
        await watcher.check()
    except Exception:
        log.exception("나가기 전 알림 확인 실패 (다음 주기에 다시 시도)")


def main() -> None:
    if not config.TELEGRAM_BOT_TOKEN or not config.ANTHROPIC_API_KEY:
        raise SystemExit(".env에 TELEGRAM_BOT_TOKEN과 ANTHROPIC_API_KEY를 먼저 넣어 주세요. (.env.example 참고)")

    storage.init_db()
    app = Application.builder().token(config.TELEGRAM_BOT_TOKEN).build()
    app.bot_data["agent"] = Agent()
    app.bot_data["router"] = Router(app.bot_data["agent"].client)  # 같은 API 클라이언트를 같이 씀

    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("briefing", briefing_cmd))
    app.add_handler(CommandHandler("todos", todos_cmd))
    app.add_handler(CommandHandler("memory", memory_cmd))
    app.add_handler(CommandHandler("reset", reset_cmd))
    app.add_handler(CommandHandler("routes", routes_cmd))
    app.add_handler(CommandHandler("pain", pain_cmd))
    app.add_handler(CommandHandler("ideareport", idea_report_cmd))
    # 수정된 텍스트 메시지는 무시 (update.message가 None이라 on_message가 깨짐)
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & filters.TEXT & ~filters.COMMAND, on_message))
    app.add_handler(MessageHandler(filters.LOCATION, on_location))  # 위치 보내기 + 실시간 위치 갱신
    app.add_handler(MessageHandler(filters.UpdateType.MESSAGE & (filters.PHOTO | filters.Document.IMAGE), on_photo))
    app.add_handler(CallbackQueryHandler(on_capture_button, pattern=r"^cap:\d+:\w+$"))
    app.add_handler(CallbackQueryHandler(on_capsave_button, pattern=r"^capsave:\d+$"))
    app.add_handler(CallbackQueryHandler(on_approval_button, pattern=r"^apv:\d+:(\d+|x)$"))
    app.add_handler(CallbackQueryHandler(on_opportunity_button, pattern=r"^opp:\d+:\w+$"))
    app.add_handler(CallbackQueryHandler(on_idea_button, pattern=r"^(idea:\d+:\d+:(like|dislike)|exp:\d+:(todo|done|skip))$"))

    if config.ALLOWED_CHAT_ID and app.job_queue:
        hh, mm = (int(x) for x in config.BRIEFING_TIME.split(":"))
        app.job_queue.run_daily(morning_job, time=dtime(hh, mm, tzinfo=config.TIMEZONE), name="morning_briefing")
        log.info("아침 브리핑 예약: 매일 %s (%s)", config.BRIEFING_TIME, config.TIMEZONE)
        if config.OUTING_ENABLED:
            bot = app.bot
            app.bot_data["outing"] = OutingWatcher(
                app.bot_data["agent"], lambda text, urgent: notify.send(bot, text, urgent=urgent)
            )
            app.job_queue.run_repeating(outing_job, interval=config.OUTING_CHECK_MIN * 60, first=30, name="outing")
            log.info("나가기 전 알림: %d분마다 확인 (출발 %d분 전 + %d분 전)",
                     config.OUTING_CHECK_MIN, config.OUTING_NOTICE_MIN, config.OUTING_GO_MIN)
        if config.MAIL_ACCOUNTS:
            bot = app.bot
            app.bot_data["mail"] = MailWatcher(
                app.bot_data["agent"].client, lambda text, urgent: notify.send(bot, text, urgent=urgent)
            )
            app.job_queue.run_repeating(mail_job, interval=config.MAIL_CHECK_MIN * 60, first=20, name="mail")
            log.info("메일 감시: %s, %d분마다", ", ".join(config.MAIL_ACCOUNTS), config.MAIL_CHECK_MIN)
        if config.SCOUT_ENABLED:
            sh, sm = (int(x) for x in config.SCOUT_TIME.split(":"))
            dh, dm = (int(x) for x in config.DIGEST_TIME.split(":"))
            app.job_queue.run_daily(scout_job, time=dtime(sh, sm, tzinfo=config.TIMEZONE), name="scout")
            # days: 0=일요일 (python-telegram-bot 20부터 0~6 = 일~토)
            app.job_queue.run_daily(digest_job, time=dtime(dh, dm, tzinfo=config.TIMEZONE), days=(0,), name="digest")
            log.info("공모전 수집: 매일 %s, 주간 추천: 일요일 %s", config.SCOUT_TIME, config.DIGEST_TIME)
        ih, im = (int(x) for x in config.IDEA_REPORT_TIME.split(":"))
        app.job_queue.run_daily(idea_report_job, time=dtime(ih, im, tzinfo=config.TIMEZONE), days=(0,), name="idea_report")
        log.info("창업 기회 리포트: 일요일 %s (/pain으로 메모)", config.IDEA_REPORT_TIME)
        if config.FINNHUB_API_KEY:
            bot = app.bot
            app.bot_data["stock"] = StockWatcher(
                app.bot_data["agent"], lambda text, urgent: notify.send(bot, text, urgent=urgent)
            )
            app.job_queue.run_repeating(stock_job, interval=config.STOCK_CHECK_MIN * 60, first=40, name="stock")
            log.info("주식 급변 알림: 미국 정규장 동안 %d분마다, 기준 ±%s%%",
                     config.STOCK_CHECK_MIN, ", ±".join(f"{x:g}" for x in config.STOCK_ALERT_PCT))
    if app.job_queue and config.NOTION_TOKEN and config.NOTION_PLAN_PAGES:
        ph, pm = (int(x) for x in config.PLAN_SYNC_TIME.split(":"))
        app.job_queue.run_daily(plan_job, time=dtime(ph, pm, tzinfo=config.TIMEZONE), name="plan_sync")
        if plan.stale():   # 처음 켰거나 하루 넘게 꺼져 있었으면 바로 한 번
            app.job_queue.run_once(plan_job, when=15, name="plan_sync_now")
        log.info("노션 계획 읽기: 매일 %s (페이지 %d개)", config.PLAN_SYNC_TIME, len(config.NOTION_PLAN_PAGES))
    if not app.job_queue:
        log.warning('job-queue가 없어요. pip install "python-telegram-bot[job-queue]"를 실행하세요.')

    log.info("벌꿀오소리(RatelBot) 시작 (모델: %s, 라우터: %s)", config.MODEL, config.ROUTER_MODEL)
    app.run_polling()


if __name__ == "__main__":
    main()
