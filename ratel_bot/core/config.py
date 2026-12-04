"""환경 설정. 값은 프로젝트 루트의 .env 파일에서 읽어 온다."""
import os
from pathlib import Path
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parents[2]
load_dotenv(BASE_DIR / ".env")

TELEGRAM_BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")
ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
KAKAO_REST_API_KEY = os.getenv("KAKAO_REST_API_KEY", "").strip()  # 길찾기용 (없으면 길찾기만 꺼짐)
DATA_GO_KR_API_KEY = os.getenv("DATA_GO_KR_API_KEY", "").strip()  # 서울·경기 버스 실시간 도착 (공공데이터포털)
SEOUL_SUBWAY_API_KEY = os.getenv("SEOUL_SUBWAY_API_KEY", "").strip()  # 지하철 실시간 도착 (서울 열린데이터광장)
MODEL = os.getenv("JARVIS_MODEL", "claude-sonnet-5-5")
# 캡처 분석에 쓸 모델 (비우면 MODEL). 예: claude-haiku-5-5로 바꾸면 비용이 크게 줄어요
CAPTURE_MODEL = os.getenv("CAPTURE_MODEL", "").strip()
# 메시지 분야를 고르는 라우터 모델 (짧은 분류라 가장 싼 모델로 충분)
ROUTER_MODEL = os.getenv("ROUTER_MODEL", "claude-haiku-5-5").strip() or "claude-haiku-5-5"
# 분야별 모델 (비우면 MODEL). 예: JARVIS_MODEL_SCHEDULE=claude-haiku-5-5
DOMAIN_MODELS = {
    name: os.getenv(f"JARVIS_MODEL_{name.upper()}", "").strip()
    for name in ("schedule", "life", "mail", "stock", "scout", "chat")
}

# 이 채팅 ID에서 온 메시지에만 응답한다 (남이 내 봇을 못 쓰게 막는 장치)
ALLOWED_CHAT_ID = int(os.getenv("ALLOWED_CHAT_ID", "0") or 0)

TIMEZONE = ZoneInfo(os.getenv("JARVIS_TIMEZONE", "Asia/Seoul"))
BRIEFING_TIME = os.getenv("BRIEFING_TIME", "08:00")  # HH:MM
USER_NAME = os.getenv("JARVIS_USER_NAME", "사용자") or "사용자"

# 모델에 매번 같이 보낼 최근 대화 턴 수 (많을수록 맥락↑, 비용↑)
HISTORY_TURNS = int(os.getenv("HISTORY_TURNS", "10"))

# 시스템 프롬프트에 매번 넣을 장기 기억 최대 개수 (최근 것 우선)
MAX_FACTS_IN_PROMPT = int(os.getenv("MAX_FACTS_IN_PROMPT", "100"))

# 내가 직접 쓰는 자기소개 문서 (매 메시지마다 통째로 들어감)
PROFILE_PATH = BASE_DIR / "profile.md"
PROFILE_MAX_CHARS = int(os.getenv("PROFILE_MAX_CHARS", "1500"))  # 넘으면 경고만

# 노션 계획 문서 (휴학 계획 등): 하루 한 번 읽어 data/plan.md에 두고 매 메시지에 넣는다. 읽기 전용 노션 연결 토큰.
NOTION_TOKEN = os.getenv("NOTION_TOKEN", "")
NOTION_PLAN_PAGES = [p.strip().replace("-", "") for p in os.getenv("NOTION_PLAN_PAGES", "").split(",") if p.strip()]
PLAN_SYNC_TIME = os.getenv("PLAN_SYNC_TIME", "07:30")   # 아침 브리핑 전에
PLAN_PATH = BASE_DIR / "data" / "plan.md"
PLAN_MAX_CHARS = int(os.getenv("PLAN_MAX_CHARS", "6000"))   # 넘으면 앞부분만 넣는다

# 길찾기: 도착 시각보다 몇 분 일찍 도착하게 출발 시각을 잡을지, 보낸 위치를 몇 분까지 현재 위치로 볼지
TRANSIT_BUFFER_MIN = int(os.getenv("TRANSIT_BUFFER_MIN", "10"))
LOCATION_MAX_AGE_MIN = int(os.getenv("LOCATION_MAX_AGE_MIN", "60"))
# 집 주소: 최근 위치가 없을 때 나가기 전 알림·날씨의 기준 위치 (예: 서울 동대문구 회기로 1)
HOME_ADDRESS = os.getenv("HOME_ADDRESS", "").strip()

# 나가기 전 알림 (watchers/outing.py)
OUTING_ENABLED = os.getenv("OUTING_ENABLED", "1") != "0"
OUTING_CHECK_MIN = int(os.getenv("OUTING_CHECK_MIN", "5"))          # 몇 분마다 캘린더를 볼지
OUTING_NOTICE_MIN = int(os.getenv("OUTING_NOTICE_MIN", "60"))       # 출발 몇 분 전에 첫 알림
OUTING_GO_MIN = int(os.getenv("OUTING_GO_MIN", "10"))               # 출발 몇 분 전에 '지금 나가' 알림
OUTING_ORIGIN_MAX_AGE_MIN = int(os.getenv("OUTING_ORIGIN_MAX_AGE_MIN", "180"))  # 이보다 오래된 위치면 집 기준

# 알림 금지 시간 (이 시간엔 소리 없이 보냄). "23-07" = 23:00~06:59. 비우면 없음
QUIET_HOURS = os.getenv("QUIET_HOURS", "23-07").strip()

# 메일 (읽기 전용). 이름:주소를 쉼표로 → 계정마다 python setup_google.py mail <이름>
#   MAIL_ACCOUNTS=학교:me@khu.ac.kr,개인:me@gmail.com   (주소는 생략 가능: MAIL_ACCOUNTS=학교,개인)
# 주소를 적으면 로그인 화면에서 그 계정이 미리 선택되고, 다른 계정으로 로그인하면 저장하지 않는다.
def _parse_mail_accounts(raw: str) -> dict[str, str]:
    out = {}
    for item in raw.split(","):
        name, _, addr = item.strip().partition(":")
        if name.strip():
            out[name.strip()] = addr.strip().lower()
    return out


MAIL_ADDRESSES = _parse_mail_accounts(os.getenv("MAIL_ACCOUNTS", ""))   # {이름: 주소 또는 ""}
MAIL_ACCOUNTS = list(MAIL_ADDRESSES)
MAIL_CHECK_MIN = int(os.getenv("MAIL_CHECK_MIN", "5"))
# 새 메일이 중요한지 판단·요약하는 모델 (메일마다 한 번이라 싼 모델)
MAIL_MODEL = os.getenv("MAIL_MODEL", "claude-haiku-5-5").strip() or "claude-haiku-5-5"
# 감시할 메일 범위 (Gmail 검색어). 광고·소셜·포럼 탭만 뺀다. 학교 계정처럼 탭이 꺼진 계정은 'category:primary'로 찾으면 0통이라서
MAIL_QUERY = os.getenv("MAIL_QUERY", "in:inbox -category:promotions -category:social -category:forums -from:me").strip()


# 주식 (읽기 전용, 자동 매매 없음). 미국 주식 시세·뉴스: finnhub.io 무료 키
FINNHUB_API_KEY = os.getenv("FINNHUB_API_KEY", "").strip()
# 급변 알림 기준: 전일 종가 대비 등락률(%) 단계. 단계마다 하루 한 번씩 알린다
STOCK_ALERT_PCT = sorted(float(x) for x in os.getenv("STOCK_ALERT_PCT", "5,10").split(",") if x.strip())
STOCK_CHECK_MIN = int(os.getenv("STOCK_CHECK_MIN", "5"))
# 시황용 지수 대신 볼 ETF (S&P500, 나스닥100, 다우, 반도체)
STOCK_INDEX_SYMBOLS = [x.strip().upper() for x in os.getenv("STOCK_INDEX_SYMBOLS", "SPY,QQQ,DIA,SOXX").split(",") if x.strip()]


# 공모전·대외활동 수집 (scout)
SCOUT_ENABLED = os.getenv("SCOUT_ENABLED", "1") != "0"
SCOUT_TIME = os.getenv("SCOUT_TIME", "03:00")          # 매일 밤 수집 시각
DIGEST_TIME = os.getenv("DIGEST_TIME", "19:00")        # 일요일 주간 다이제스트 시각
SCOUT_MIN_SCORE = int(os.getenv("SCOUT_MIN_SCORE", "4"))  # 관심도 이 이상만 추천 (1~5)
SCOUT_INTERESTS = [x.strip() for x in os.getenv("SCOUT_INTERESTS", "AI·개발·데이터,창업·비즈니스,인턴·교육·장학").split(",") if x.strip()]
SCOUT_MODEL = os.getenv("SCOUT_MODEL", "claude-haiku-5-5").strip() or "claude-haiku-5-5"


# 창업 기회 탐지 v1: 내 현장 메모(/pain) → 일요일 리포트 (문제 후보 TOP 3 + 검증 미션)
IDEA_REPORT_TIME = os.getenv("IDEA_REPORT_TIME", "21:00")  # 일요일
IDEA_MODEL = os.getenv("IDEA_MODEL", "").strip()            # 비우면 JARVIS_MODEL (판단이 중요해서 Sonnet급 권장)


def mail_token_path(account: str) -> Path:
    return BASE_DIR / f"token_mail_{account}.json"


DB_PATH = BASE_DIR / "data" / "jarvis.db"
GOOGLE_CREDENTIALS = BASE_DIR / "credentials.json"
GOOGLE_TOKEN = BASE_DIR / "token.json"
