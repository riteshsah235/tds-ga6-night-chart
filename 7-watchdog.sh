#!/usr/bin/env bash
# Install a watchdog: if state.json stops advancing, restart the watcher.
set -euo pipefail
APP=/opt/ga6-watcher

cat > "$APP/watchdog.py" <<'PY'
#!/usr/bin/env python3
"""Restart the GA6 watcher if it has stopped polling."""
import json, subprocess, time

STATE = "/opt/ga6-watcher/state/state.json"
MAX_AGE = 300


def age_seconds():
    try:
        data = json.load(open(STATE))
        stamp = time.mktime(time.strptime(data["last_poll"], "%Y-%m-%dT%H:%M:%S%z"))
        return time.time() - stamp
    except Exception:
        return 10 ** 9


def main():
    age = age_seconds()
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    if age > MAX_AGE:
        subprocess.run(["sudo", "systemctl", "restart", "ga6-watcher"], check=False)
        print(f"{stamp} stale {int(age)}s: restarted ga6-watcher", flush=True)
    else:
        print(f"{stamp} ok {int(age)}s", flush=True)


if __name__ == "__main__":
    main()
PY

sudo tee /etc/systemd/system/ga6-watchdog.service >/dev/null <<UNIT
[Unit]
Description=Restart the GA6 watcher if it stops polling

[Service]
Type=oneshot
User=ubuntu
ExecStart=$APP/venv/bin/python $APP/watchdog.py
StandardOutput=append:$APP/logs/watchdog.log
StandardError=append:$APP/logs/watchdog.log
UNIT

sudo tee /etc/systemd/system/ga6-watchdog.timer >/dev/null <<UNIT
[Unit]
Description=Run the GA6 watcher watchdog every 5 minutes

[Timer]
OnBootSec=3min
OnUnitActiveSec=5min
AccuracySec=30s

[Install]
WantedBy=timers.target
UNIT

sudo systemctl daemon-reload
sudo systemctl enable --now ga6-watchdog.timer >/dev/null 2>&1
systemctl is-active ga6-watchdog.timer
echo "watchdog installed"
