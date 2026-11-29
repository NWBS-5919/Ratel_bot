"""기억 도구: 분야와 상관없이 항상 실린다 (대화 어디서든 '기억해 둘게요'가 가능해야 해서)."""
from . import storage

PROMPT = """프로필과 장기 기억:
- 아래 '프로필'은 {user}가 직접 쓴 문서야. 말투 지시가 있으면 따르고, 내용을 답변에 활용해.
- 대화 중 {user}에 대해 오래 쓸모 있는 사실(취향, 습관, 주변 사람, 소속, 목표 등)이 나오면 remember_fact로 저장하고 "기억해 둘게요"처럼 짧게 알려 줘.
- 프로필에 이미 있는 내용은 기억에 중복 저장하지 마.
- 기억이 프로필과 다르면 기억이 더 최근 정보니 기억을 따르고, "profile.md도 고쳐 두세요"라고 한 번 알려 줘.
- 기존 기억과 달라진 사실이면 forget_fact로 옛 기억을 지운 뒤 새로 저장해.
- "잊어줘"라고 하면 해당 기억을 forget_fact로 지워. 프로필 내용은 네가 못 고치니 profile.md를 고치라고 안내해.
- 프로필과 기억을 답변에 자연스럽게 활용하되, 줄줄 나열하지는 마."""

TOOLS = [
    {
        "name": "remember_fact",
        "description": (
            "사용자에 대해 오래 기억할 사실을 저장한다. 취향·습관·주변 사람·소속·목표·반복 일정처럼 "
            "다음 대화에서도 쓸모 있는 것만 저장한다. 오늘만 해당하는 일이나 일정·할 일 자체는 저장하지 않는다."
        ),
        "input_schema": {
            "type": "object",
            "properties": {
                "content": {
                    "type": "string",
                    "description": "3인칭 한 문장, 예: '커피는 아이스 아메리카노만 마신다', '여자친구 이름은 지수다'",
                },
            },
            "required": ["content"],
        },
    },
    {
        "name": "forget_fact",
        "description": "저장된 기억을 삭제한다. 사용자가 잊으라고 하거나, 사실이 바뀌어 옛 기억을 지울 때 쓴다.",
        "input_schema": {
            "type": "object",
            "properties": {"fact_id": {"type": "integer"}},
            "required": ["fact_id"],
        },
    },
    {
        "name": "list_facts",
        "description": "저장된 기억 전체를 id와 함께 가져온다.",
        "input_schema": {"type": "object", "properties": {}},
    },
]

HANDLERS = {
    "remember_fact": lambda a: storage.add_fact(a["content"]),
    "forget_fact": lambda a: storage.delete_fact(int(a["fact_id"])) or {"error": "해당 id의 기억이 없어요."},
    "list_facts": lambda a: storage.list_facts(),
}
