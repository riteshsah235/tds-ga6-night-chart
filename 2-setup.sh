#!/usr/bin/env bash
# Set up the GA6 night-chart watcher on this box. Safe to re-run.
set -euo pipefail

APP=/opt/ga6-watcher
SLUG=riteshsah235/tds-ga6-night-chart
KEY=$APP/gh_deploy
export GIT_SSH_COMMAND="ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new"

mkdir -p "$APP/logs" "$APP/state"
cd "$APP"

# 1. the watcher source (fetched from the public repo, renamed to its real name)
curl -fsSL "https://raw.githubusercontent.com/$SLUG/main/1-watcher.py" -o "$APP/watcher.py"
python3 -c "import ast,sys; ast.parse(open('$APP/watcher.py').read())" && echo "watcher.py syntax OK"

# 2. working copy of the repo that the watcher commits into
if [ -d "$APP/repo/.git" ]; then
  git -C "$APP/repo" pull -q --rebase --autostash || true
else
  rm -rf "$APP/repo"
  git clone -q "git@github.com:$SLUG.git" "$APP/repo"
fi
git -C "$APP/repo" config user.name "Ritesh Sah"
git -C "$APP/repo" config user.email "riteshsah235@users.noreply.github.com"
git -C "$APP/repo" remote set-url origin "git@github.com:$SLUG.git"
echo "repo ready at $APP/repo ($(git -C "$APP/repo" rev-parse --short HEAD))"

# 3. .env skeleton: reuse the LLM settings that already exist on this box
if [ ! -f "$APP/.env" ]; then
  LLM=$(sudo sed -nE 's/^(LLM_BASE_URL|LLM_API_KEY|LLM_MODEL)=/\1=/p' /opt/tds-p2-agent/.env)
  {
    echo "# GA6 night-chart watcher. chmod 600. Never commit, never paste into a chat."
    echo "STUDENT_EMAIL="
    echo "QUIZ_SIGN="
    echo "REPO_SLUG=$SLUG"
    echo "GA6_BASE=https://exam.sanand.workers.dev"
    echo "$LLM"
  } > "$APP/.env"
  chmod 600 "$APP/.env"
fi
echo ".env keys: $(sed -nE 's/=.*//p' "$APP/.env" | tr '\n' ' ')"

# 4. systemd unit
sudo tee /etc/systemd/system/ga6-watcher.service >/dev/null <<UNIT
[Unit]
Description=GA6 night-chart watcher
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=ubuntu
WorkingDirectory=$APP
Environment=GIT_SSH_COMMAND=ssh -i $KEY -o IdentitiesOnly=yes -o StrictHostKeyChecking=accept-new
Environment=PYTHONUNBUFFERED=1
ExecStart=$APP/venv/bin/python $APP/watcher.py
Restart=always
RestartSec=15
StandardOutput=append:$APP/logs/service.log
StandardError=append:$APP/logs/service.log

[Install]
WantedBy=multi-user.target
UNIT
sudo systemctl daemon-reload
echo "unit installed"
