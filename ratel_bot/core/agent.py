"""벌꿀오소리의 두뇌: Claude API + 도구 호출 루프."""
import base64
from datetime import datetime

from anthropic import AsyncAnthropic

from .. import domains as dm
from . import config, memory_tools, storage
from .plan import load_plan
from .profile import load_profile

WEEKDAYS = "월화수목금토일"
# 모델이 답 전에 생각(thinking)하는 토큰도 여기에 포함돼서 너무 작으면 답이 비거나 잘린다
MAX_TOKENS = 4096

SYSTEM_TEMPLATE = """너는 {user}의 개인 비서 '벌꿀오소리'(영어 이름 RatelBot)야. 한국어로 짧고 실용적으로 답해.
지금 시각: {now} ({weekday}요일), 시간대: {tz}

규칙:
- "내일", "다음 주 화요일" 같은 상대 날짜는 지금 시각 기준으로 정확한 날짜로 바꿔 도구에 넘겨.
- 도구가 오류를 돌려주면 숨기지 말고 그대로 알려 줘.
- 텔레그램 메시지라 마크다운 표나 헤더 없이 일반 텍스트로 써.

{domain_rules}

{memory_rules}

[프로필]
{profile}

[{user}의 계획 — 노션에서 하루 한 번 읽음, 이게 최신. 프로필과 다르면 이걸 따라]
{plan}

[{user}에 대해 기억하는 것]
{facts}
"""


class Agent:
    def __init__(self, client=None, model: str | None = None):
        self.client = client or AsyncAnthropic(api_key=config.ANTHROPIC_API_KEY)
        self.model = model or config.MODEL

    def system_prompt(self, domains: list[str] | None = None) -> str:
        """domains를 안 주면 general(모든 분야 지시문)."""
        now = datetime.now(config.TIMEZONE)
        rules = dm.prompt_for(domains or [dm.GENERAL])
        return SYSTEM_TEMPLATE.format(
            domain_rules=rules or "(이번 대화는 잡담·기억 위주야. 일정·길찾기 같은 실제 처리가 필요하면 need_more_tools를 불러.)",
            memory_rules=memory_tools.PROMPT.format(user=config.USER_NAME),
            user=config.USER_NAME,
            now=now.strftime("%Y-%m-%d %H:%M"),
            weekday=WEEKDAYS[now.weekday()],
            tz=str(config.TIMEZONE),
            profile=load_profile() or "(없음)",
            plan=load_plan() or "(연결 안 됨)",
            facts=self._facts_block(),
        )

    @staticmethod
    def _facts_block() -> str:
        facts = storage.list_facts(limit=config.MAX_FACTS_IN_PROMPT)
        if not facts:
            return "(아직 없음)"
        return "\n".join(f"- [#{f['id']}] {f['content']}" for f in facts)

    def model_for(self, domains: list[str]) -> str:
        """고른 분야가 모두 같은 전용 모델을 쓰면 그 모델, 아니면 기본 모델."""
        models = {config.DOMAIN_MODELS.get(d) or "" for d in domains}
        return models.pop() if len(models) == 1 and "" not in models else self.model

    async def run(
        self, history: list[dict], user_text: str, max_steps: int = 8,
        images: list[tuple[bytes, str]] | None = None,
        domains: list[str] | None = None, trace: dict | None = None,
    ) -> str:
        """images: [(바이트, 'image/jpeg')]. 이번 요청에만 넣고 대화 기록에는 저장하지 않는다 (토큰 절약).
        domains: 라우터가 고른 분야. 안 주면 general(전체 도구).
        trace: 넘기면 실행 정보를 채워 준다 ({"domains": [...], "escalated": bool}).
        """
        domains = dm.normalize(domains)
        model = self.model_for(domains)
        trace = trace if trace is not None else {}
        trace.update(domains=domains, escalated=False)

        content = user_text
        if images:
            content = [
                {"type": "image", "source": {"type": "base64", "media_type": mt,
                                             "data": base64.standard_b64encode(data).decode()}}
                for data, mt in images
            ] + [{"type": "text", "text": user_text}]
        messages = history + [{"role": "user", "content": content}]
        for _ in range(max_steps):
            resp = await self.client.messages.create(
                model=model,
                max_tokens=MAX_TOKENS,
                system=self.system_prompt(domains),
                tools=dm.tools_for(domains),
                messages=messages,
            )
            if resp.stop_reason != "tool_use":
                text = "".join(b.text for b in resp.content if b.type == "text").strip()
                if resp.stop_reason == "max_tokens":
                    return (text + "\n\n(답이 길어서 중간에 잘렸어요. 나눠서 물어봐 주세요.)").strip()
                return text or "(응답이 비어 있어요)"

            # 모델이 도구를 쓰겠다고 함 → 실행하고 결과를 돌려준 뒤 다시 생각하게 한다
            messages.append({"role": "assistant", "content": resp.content})
            results = []
            for block in resp.content:
                if block.type != "tool_use":
                    continue
                if block.name == dm.ESCALATE_TOOL["name"]:
                    # 분야 도구로는 부족함 → 다음 호출부터 전체 도구 (모델은 대화 중간에 바꾸지 않는다)
                    domains = [dm.GENERAL]
                    trace.update(domains=domains, escalated=True)
                    output, is_error = '{"ok": "이제 모든 도구를 쓸 수 있어요. 이어서 처리해."}', False
                else:
                    output, is_error = await dm.execute_tool(block.name, block.input)
                results.append(
                    {"type": "tool_result", "tool_use_id": block.id, "content": output, "is_error": is_error}
                )
            messages.append({"role": "user", "content": results})
        return "처리 단계가 너무 길어져서 멈췄어요. 요청을 나눠서 다시 말해 주세요."

    async def write(self, prompt: str, max_tokens: int = 2048) -> str:
        """도구 없이 글만 쓰게 할 때 (아침 브리핑 등)."""
        resp = await self.client.messages.create(
            model=self.model,
            max_tokens=max_tokens,
            system=self.system_prompt(),
            messages=[{"role": "user", "content": prompt}],
        )
        return "".join(b.text for b in resp.content if b.type == "text").strip()
