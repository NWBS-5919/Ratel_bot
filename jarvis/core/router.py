"""라우터: 메시지가 어느 분야인지 싼 모델(Haiku)로 먼저 고른다.

고른 분야의 지시문과 도구만 실어서 본 모델을 부르니, 분야가 늘어도 도구가 섞이지 않고 비용이 덜 는다.
라우터가 실패하면 general(전체 도구)로 처리한다. 대화가 멈추면 안 되니까.
"""
import json
import logging

from .. import domains
from . import config

log = logging.getLogger(__name__)

HISTORY_FOR_ROUTER = 4   # 직전 대화 몇 개 메시지를 같이 보여 줄지 ("응 그걸로 해줘" 같은 말 때문)
SNIPPET_CHARS = 150      # 직전 메시지는 앞부분만

SCHEMA = {
    "type": "object",
    "properties": {
        "domains": {
            "type": "array",
            "items": {"type": "string", "enum": domains.ROUTABLE},
            "description": f"관련 분야 1~{domains.MAX_DOMAINS}개, 관련 큰 순서",
        },
    },
    "required": ["domains"],
    "additionalProperties": False,
}

PROMPT = """개인 비서 '벌꿀오소리'에게 온 메시지가 어느 분야인지 골라.

분야:
{descriptions}

규칙:
- 보통 1개만 고른다. 한 메시지에 두 분야 요청이 섞였을 때만 2개.
- 짧은 대답("응", "그걸로 해줘", "7시")은 직전 대화의 분야를 따른다.
- 확신이 없으면 general.

직전 대화:
{history}

새 메시지:
{text}"""


def _history_block(history: list[dict]) -> str:
    recent = [m for m in history if isinstance(m.get("content"), str)][-HISTORY_FOR_ROUTER:]
    if not recent:
        return "(없음)"
    who = {"user": "사용자", "assistant": "벌꿀오소리"}
    return "\n".join(f"{who.get(m['role'], m['role'])}: {m['content'][:SNIPPET_CHARS]}" for m in recent)


class Router:
    def __init__(self, client, model: str | None = None):
        self.client = client
        self.model = model or config.ROUTER_MODEL

    async def route(self, text: str, history: list[dict] | None = None) -> tuple[list[str], str]:
        """(분야 목록, 출처). 출처는 router(정상) | fallback(실패해서 general)."""
        try:
            resp = await self.client.messages.create(
                model=self.model,
                max_tokens=200,
                thinking={"type": "disabled"},  # 짧은 분류라 생각할 필요 없음 (속도·비용)
                output_config={"format": {"type": "json_schema", "schema": SCHEMA}},
                messages=[{"role": "user", "content": PROMPT.format(
                    descriptions=domains.describe(),
                    history=_history_block(history or []),
                    text=text,
                )}],
            )
            raw = next(b.text for b in resp.content if b.type == "text")
            picked = json.loads(raw)["domains"]
        except Exception:
            log.exception("라우팅 실패 → general로 처리")
            return [domains.GENERAL], "fallback"
        return domains.normalize(picked), "router"
