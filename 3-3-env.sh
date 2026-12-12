#!/usr/bin/env bash
# Fill QUIZ_SIGN and STUDENT_EMAIL in .env from files staged on the box, then lock the file down.
set -euo pipefail
APP=/opt/ga6-watcher
TOK=$(cat "$APP/state/tok")
EM=$(cat "$APP/state/email")
python3 - "$APP/.env" "$TOK" "$EM" <<'PY'
import sys
path, tok, email = sys.argv[1], sys.argv[2], sys.argv[3]
lines = []
for line in open(path).read().splitlines():
    if line.startswith("QUIZ_SIGN="):
        line = "QUIZ_SIGN=" + tok
    elif line.startswith("STUDENT_EMAIL="):
        line = "STUDENT_EMAIL=" + email
    lines.append(line)
open(path, "w").write("\n".join(lines) + "\n")
print("env updated:", ", ".join(l.split("=")[0] for l in lines))
PY
chmod 600 "$APP/.env"
rm -f "$APP/state/tok" "$APP/state/email"
echo "token sha256: $(sudo sed -n 's/^QUIZ_SIGN=//p' "$APP/.env" | sha256sum | cut -c1-16)"
echo "email: $(sudo sed -n 's/^STUDENT_EMAIL=//p' "$APP/.env")"
