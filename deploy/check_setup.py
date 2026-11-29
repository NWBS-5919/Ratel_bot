"""서버 점검: python deploy/check_setup.py — 설정·비밀 파일·패키지·시간대가 제대로 잡혔는지 본다 (외부 호출 없음)."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from ratel_bot.core import config  # noqa: E402

ok = True


def check(label: str, good: bool, hint: str = "") -> None:
    global ok
    ok &= good
    print(f"{'OK ' if good else 'NG '} {label}" + ("" if good else f"  → {hint}"))


check("텔레그램 토큰·Claude 키", bool(config.TELEGRAM_BOT_TOKEN and config.ANTHROPIC_API_KEY), ".env 확인")
check("ALLOWED_CHAT_ID", bool(config.ALLOWED_CHAT_ID), ".env 확인")
check("시간대 Asia/Seoul", str(config.TIMEZONE) == "Asia/Seoul", "pip install tzdata")
check("캘린더 토큰 token.json", config.GOOGLE_TOKEN.exists(), "맥에서 token.json 복사")
for name in config.MAIL_ACCOUNTS:
    p = config.mail_token_path(name)
    check(f"메일 토큰 [{name}]", p.exists(), f"{p.name}가 없음 (한글 파일명 정규화 문제일 수 있음)")
check("profile.md", config.PROFILE_PATH.exists(), "맥에서 복사")
check("DB data/jarvis.db", config.DB_PATH.exists(), "맥에서 복사")
for mod in ("telegram", "anthropic", "googleapiclient", "holidays", "PIL", "tzdata"):
    try:
        __import__(mod)
        check(f"패키지 {mod}", True)
    except ImportError:
        check(f"패키지 {mod}", False, "pip install -r requirements.txt")
print("모두 OK" if ok else "확인 필요한 항목이 있어요")
sys.exit(0 if ok else 1)
