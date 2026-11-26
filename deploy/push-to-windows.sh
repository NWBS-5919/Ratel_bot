#!/bin/bash
# 맥에서 고친 코드를 집 윈도우 서버에 반영: ./deploy/push-to-windows.sh
# (커밋된 main만 보낸다. 서버 주소는 .env의 JARVIS_SERVER=사용자@IP 에서 읽음 — GitHub에 안 올라감)
set -euo pipefail
cd "$(dirname "$0")/.."
SERVER=$(grep -E '^JARVIS_SERVER=' .env | cut -d= -f2-)
[ -n "$SERVER" ] || { echo ".env에 JARVIS_SERVER=사용자@IP 를 넣어 주세요"; exit 1; }
SSH=(ssh -i ~/.ssh/jarvis_server -o IdentitiesOnly=yes -o BatchMode=yes "$SERVER")

[ -z "$(git status --porcelain -- jarvis main.py requirements.txt deploy)" ] || echo "⚠️  커밋 안 된 변경은 안 보내요 (커밋 후 다시 실행)"
git bundle create /tmp/jarvis.bundle main 2>/dev/null
scp -q -i ~/.ssh/jarvis_server -o IdentitiesOnly=yes /tmp/jarvis.bundle "$SERVER:jarvis.bundle"
rm -f /tmp/jarvis.bundle
"${SSH[@]}" 'cd /d C:\jarvis && "C:\Program Files\Git\cmd\git.exe" pull -q --ff-only origin main && .venv\Scripts\python.exe -m pip install -q --disable-pip-version-check -r requirements.txt && powershell -NoProfile -Command "Stop-ScheduledTask Jarvis; Start-ScheduledTask Jarvis; (Get-ScheduledTask Jarvis).State" && "C:\Program Files\Git\cmd\git.exe" log --oneline -1'
echo "✅ 윈도우 서버 반영 완료"
