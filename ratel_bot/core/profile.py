"""프로필 문서(profile.md): 내가 직접 쓰는 자기소개. 매 메시지마다 시스템 프롬프트에 통째로 들어간다.

파일을 고치면 봇을 재시작하지 않아도 다음 메시지부터 반영된다 (수정 시각이 바뀔 때만 다시 읽음).
"""
import logging
import re

from . import config

log = logging.getLogger("ratel_bot.profile")

_COMMENT = re.compile(r"<!--.*?-->", re.DOTALL)
# '- 나이(만): ' 이나 '- 재학 상태: (재학/휴학)' 처럼 칸 이름만 있고 값이 없는 양식 줄
_EMPTY_FIELD = re.compile(r"^[-*]\s*[^:]+:\s*(\([^)]*\))?\s*$")
_cache: dict = {"key": None, "text": ""}


def _clean(raw: str) -> str:
    """안내용 HTML 주석을 지우고, 제목만 있고 내용이 없는 문서는 빈 문서로 본다."""
    text = _COMMENT.sub("", raw)
    lines = [ln.rstrip() for ln in text.splitlines()]
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(lines)).strip()
    has_content = any(
        ln.strip() and not ln.lstrip().startswith("#") and ln.strip() not in ("-", "*") and not _EMPTY_FIELD.match(ln.strip())
        for ln in lines
    )
    return text if has_content else ""


def load_profile() -> str:
    path = config.PROFILE_PATH
    try:
        stat = path.stat()
    except FileNotFoundError:
        return ""
    key = (str(path), stat.st_mtime_ns, stat.st_size)
    if _cache["key"] != key:
        text = _clean(path.read_text(encoding="utf-8"))
        if len(text) > config.PROFILE_MAX_CHARS:
            log.warning(
                "profile.md가 %d자예요. 매 메시지마다 들어가니 %d자 이하로 줄이면 비용을 아낄 수 있어요.",
                len(text), config.PROFILE_MAX_CHARS,
            )
        else:
            log.info("프로필 불러옴: %d자", len(text))
        _cache.update(key=key, text=text)
    return _cache["text"]
