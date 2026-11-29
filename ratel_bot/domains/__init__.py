"""분야(domain) 레지스트리: 분야마다 DESCRIPTION(라우터용) + PROMPT(지시문) + TOOLS + HANDLERS.

새 분야를 붙이려면 domains/<이름>/tools.py를 만들고 아래 REGISTRY에 한 줄 추가하면 된다.

특수 분야
- chat:    잡담·일반 지식·기억만 필요한 말. 분야 도구 없이 기억 도구만 싣는다.
- general: 애매하거나 여러 분야가 섞인 경우. 모든 분야의 도구와 지시문을 싣는다.
"""
import asyncio
import json

from ..core import memory_tools
from .life import tools as life
from .mail import tools as mail
from .schedule import tools as schedule
from .scout import tools as scout
from .stock import tools as stock

REGISTRY = {
    "schedule": schedule,
    "life": life,
    "mail": mail,
    "stock": stock,
    "scout": scout,
}

CHAT, GENERAL = "chat", "general"
ROUTABLE = [*REGISTRY, CHAT, GENERAL]  # 라우터가 고를 수 있는 이름
MAX_DOMAINS = 2  # 한 메시지에 같이 실을 수 있는 분야 수

# 분야 도구만으로 처리할 수 없을 때 Claude가 부르는 도구. 부르면 전체 도구로 넓혀서 이어 간다.
ESCALATE_TOOL = {
    "name": "need_more_tools",
    "description": (
        "지금 가진 도구로는 사용자의 요청을 처리할 수 없을 때만 부른다. "
        "부르면 벌꿀오소리의 모든 도구(일정·할 일·길찾기 등)를 쓸 수 있게 된다. 도구 없이 답할 수 있으면 부르지 마."
    ),
    "input_schema": {
        "type": "object",
        "properties": {"reason": {"type": "string", "description": "어떤 도구가 필요한지 짧게"}},
        "required": ["reason"],
    },
}

_HANDLERS = {**memory_tools.HANDLERS}
for _mod in REGISTRY.values():
    _HANDLERS.update(_mod.HANDLERS)
_KNOWN_ERRORS = tuple(e for mod in REGISTRY.values() for e in mod.ERRORS)


def normalize(domains: list[str] | None) -> list[str]:
    """모르는 이름을 버리고, general이 끼었거나 비었으면 [general]."""
    picked = [d for d in dict.fromkeys(domains or []) if d in ROUTABLE]
    if not picked or GENERAL in picked:
        return [GENERAL]
    if CHAT in picked and len(picked) > 1:  # 잡담 + 분야면 분야만 (분야에도 기억 도구는 실림)
        picked.remove(CHAT)
    return picked[:MAX_DOMAINS]


def _modules(domains: list[str]) -> list:
    if GENERAL in domains:
        return list(REGISTRY.values())
    return [REGISTRY[d] for d in domains if d in REGISTRY]


def tools_for(domains: list[str]) -> list[dict]:
    tools = [t for mod in _modules(domains) for t in mod.TOOLS] + memory_tools.TOOLS
    if GENERAL not in domains:
        tools.append(ESCALATE_TOOL)
    return tools


def _prompt(mod) -> str:
    """지시문: 고정 문자열(PROMPT) 또는 실행할 때 채우는 함수(prompt())."""
    fn = getattr(mod, "prompt", None)
    return fn() if callable(fn) else mod.PROMPT


def prompt_for(domains: list[str]) -> str:
    return "\n\n".join(_prompt(mod) for mod in _modules(domains))


def describe() -> str:
    """라우터 지시문에 넣을 분야 설명."""
    lines = [f"- {name}: {mod.DESCRIPTION}" for name, mod in REGISTRY.items()]
    lines.append(f"- {CHAT}: 인사·잡담·일반 지식 질문, 나에 대한 사실을 기억하거나 잊으라는 말 (도구가 필요 없는 대화)")
    lines.append(f"- {GENERAL}: 어느 분야인지 애매하거나 위 분야로 처리할 수 없어 보이는 요청")
    return "\n".join(lines)


def _run(name: str, args: dict):
    handler = _HANDLERS.get(name)
    if not handler:
        return {"error": f"모르는 도구: {name}"}
    return handler(args)


async def execute_tool(name: str, args: dict) -> tuple[str, bool]:
    """도구를 실행하고 (JSON 문자열, 오류 여부)를 돌려준다. DB·구글·카카오 API는 동기라 스레드에서 돌린다."""
    try:
        result = await asyncio.to_thread(_run, name, args)
        is_error = isinstance(result, dict) and "error" in result
        return json.dumps(result, ensure_ascii=False), is_error
    except _KNOWN_ERRORS as e:
        return json.dumps({"error": str(e)}, ensure_ascii=False), True
    except Exception as e:  # 모델이 오류를 보고 사용자에게 알리거나 다시 시도하게 둔다
        return json.dumps({"error": f"{type(e).__name__}: {e}"}, ensure_ascii=False), True
