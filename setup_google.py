"""구글 연결 (최초 1회, 브라우저가 열리면 로그인·허용)
  python setup_google.py              캘린더
  python setup_google.py mail 개인    메일 계정 연결 (MAIL_ACCOUNTS에 적은 이름마다 한 번씩)
"""
import sys

from ratel_bot.core import config
from ratel_bot.domains.schedule import gcal

if __name__ == "__main__":
    if len(sys.argv) >= 2 and sys.argv[1] == "mail":
        from ratel_bot.domains.mail import gmail

        if len(sys.argv) < 3:
            raise SystemExit(f"계정 이름을 적어 주세요. 예: python setup_google.py mail 개인  (MAIL_ACCOUNTS: {config.MAIL_ACCOUNTS})")
        name = sys.argv[2]
        if name not in config.MAIL_ACCOUNTS:
            raise SystemExit(f"'{name}'이 .env의 MAIL_ACCOUNTS에 없어요. 지금 값: {config.MAIL_ACCOUNTS}")
        print("브라우저에서 이 이름으로 연결할 구글 계정을 고르세요.")
        email = gmail.authorize(name)
        print(f"연결 완료! '{name}' = {email} ({config.mail_token_path(name).name} 저장, 읽기 전용)")
    else:
        gcal.authorize()
        print(f"연결 완료! {config.GOOGLE_TOKEN.name}이 저장됐어요. 이제 python main.py로 벌꿀오소리를 실행하세요.")
