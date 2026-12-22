#!/usr/bin/env bash
# Renew Jarvis's Claude login on the server, from a phone. On the server (Google Cloud console,
# VM instances, SSH on the jarvis row), type:
#   curl -sL raw.githubusercontent.com/C0RUPTT/Jarvis/HEAD/login|bash
# The sign-in link comes to your Telegram: tap it and approve. If the page then shows a code, send
# that code to your bot in Telegram (or type it here). Jarvis pauses for a minute while you do this
# (the login uses the Telegram chat), then starts again and checks that it answers.

UNIT=/etc/systemd/system/jarvis.service
DIR="$(sed -n 's/^WorkingDirectory=//p' "$UNIT" 2>/dev/null | head -1)"; DIR="${DIR:-$HOME/Jarvis}"
cd "$DIR" || { echo "Jarvis isn't installed in $DIR"; exit 1; }
export PATH="$HOME/.local/bin:$PATH"
tg() {
  local t u; t="$(grep -E '^JARVIS_TELEGRAM_TOKEN=' .env | tail -1 | cut -d= -f2-)"; u="$(grep -E '^JARVIS_TELEGRAM_USER_ID=' .env | tail -1 | cut -d= -f2-)"
  [ -n "$t" ] && [ -n "$u" ] && curl -s -o /dev/null -m 15 "https://api.telegram.org/bot$t/sendMessage" --data-urlencode "chat_id=$u" --data-urlencode "text=$1"
}
echo "Pausing Jarvis for the login (the sign-in link goes to your Telegram)..."
sudo systemctl stop jarvis
.venv/bin/python scripts/relay_links.py --reply claude auth login </dev/tty
echo "Starting Jarvis again..."
sudo systemctl start jarvis
timeout 90 claude -p 'Reply with just: ok' --model haiku --max-turns 1 </dev/null > /tmp/jarvis-login-check.txt 2>&1
# The answer must be a line that is just "ok" ("token has expired" contains "ok" too).
if grep -qiE '^[[:space:]]*ok[.!]?[[:space:]]*$' /tmp/jarvis-login-check.txt; then
  WARN="$(grep -i 'sign-in can end' /tmp/jarvis-login-check.txt | head -1)"
  if [ -n "$WARN" ]; then MSG="Claude login renewed, but Claude says: $WARN"; else MSG="Claude login renewed and working. Jarvis is back up."; fi
else
  MSG="The Claude login didn't work: $(tail -3 /tmp/jarvis-login-check.txt | tr '\n' ' '). Run the login command again."
fi
echo "$MSG"; tg "Jarvis: $MSG"
