#!/bin/bash
# 맥에서 고친 코드를 집 윈도우 서버에 반영: ./deploy/push-to-windows.sh
# (커밋된 main만 보낸다. 서버 주소는 .env의 JARVIS_SERVER=사용자@IP 에서 읽음 — GitHub에 안 올라감)
set -euo pipefail
cd "$(dirname "$0")/.."
SERVER=$(grep -E '^JARVIS_SERVER=' .env | cut -d= -f2-)
[ -n "$SERVER" ] || { echo ".env에 JARVIS_SERVER=사용자@IP 를 넣어 주세요"; exit 1; }
SSH=(ssh -i ~/.ssh/ratel_server -o IdentitiesOnly=yes -o BatchMode=yes "$SERVER")

[ -z "$(git status --porcelain -- ratel_bot main.py requirements.txt deploy)" ] || echo "⚠️  커밋 안 된 변경은 안 보내요 (커밋 후 다시 실행)"
git bundle create /tmp/ratel_bot.bundle main 2>/dev/null
scp -q -i ~/.ssh/ratel_server -o IdentitiesOnly=yes /tmp/ratel_bot.bundle "$SERVER:ratel_bot.bundle"
rm -f /tmp/ratel_bot.bundle
"${SSH[@]}" 'cd /d C:\Ratel_bot && "C:\Program Files\Git\cmd\git.exe" pull -q --ff-only origin main && .venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt && powershell -NoProfile -Command "Stop-ScheduledTask Ratel_bot; Start-ScheduledTask Ratel_bot; (Get-ScheduledTask Ratel_bot).State" && "C:\Program Files\Git\cmd\git.exe" log --oneline -1'
echo "✅ 윈도우 서버 반영 완료"
