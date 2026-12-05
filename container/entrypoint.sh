#!/bin/bash
set -euo pipefail
umask 077
for value in "$PUID" "$PGID"; do
  [[ "$value" =~ ^[0-9]+$ ]] && (( value > 0 && value < 60000 )) || {
    echo 'PUID and PGID must be non-root numeric IDs.' >&2; exit 1;
  }
done
# Do not let usermod walk or chown the persistent home through its symlink.
# This also makes replacing an image with an existing /config safe.
usermod -d /nonexistent codex
groupmod -o -g "$PGID" codex
usermod -o -u "$PUID" -g "$PGID" codex
usermod -d /home/codex codex
install -d -m 755 /config /run/sshd /etc/ssh/authorized_keys
install -d -m 700 /config/ssh
install -d -m 700 -o codex -g codex /config/home /config/home/.codex /config/home/.ssh
install -d -m 750 -o root -g merge-status /run/codex-merge
if [[ ! -s /config/authorized_keys ]]; then
  echo 'Missing /config/authorized_keys: add a public SSH key and restart.' >&2
  exit 1
fi
install -m 644 -o root -g root /config/authorized_keys /etc/ssh/authorized_keys/codex
ssh-keygen -l -f /etc/ssh/authorized_keys/codex >/dev/null
if [[ ! -s /config/ssh/ssh_host_ed25519_key ]]; then
  ssh-keygen -q -t ed25519 -N '' -f /config/ssh/ssh_host_ed25519_key
fi
chmod 600 /config/ssh/ssh_host_ed25519_key
if [[ ! -s /config/dashboard.token ]]; then
  python3 -c 'import secrets; print(secrets.token_urlsafe(32))' > /config/dashboard.token
fi
chown root:root /config/dashboard.token
chmod 600 /config/dashboard.token
# The HTTP worker receives only a derived authentication key, never Codex credentials.
python3 - <<'PY'
import hashlib
from pathlib import Path
token = Path('/config/dashboard.token').read_text().strip()
if len(token) < 24:
    raise SystemExit('Dashboard password must contain at least 24 characters.')
Path('/run/codex-merge/auth.key').write_text(hashlib.sha256(token.encode()).hexdigest())
PY
chown root:merge-status /run/codex-merge/auth.key
chmod 640 /run/codex-merge/auth.key
if [[ ! -e /config/home/.codex/config.toml ]]; then
  cat > /config/home/.codex/config.toml <<'TOML'
# Docker is the execution boundary. Only mount the projects this agent may access.
# No privileged container, host filesystem or Docker socket is required.
sandbox_mode = "danger-full-access"
approval_policy = "on-request"
TOML
  chown codex:codex /config/home/.codex/config.toml
  chmod 600 /config/home/.codex/config.toml
fi
if [[ ! -e /config/home/.bashrc ]]; then
  printf 'export PATH=/usr/local/bin:$PATH\ncd /workspace\n' > /config/home/.bashrc
  chown codex:codex /config/home/.bashrc
fi
/usr/sbin/sshd -t
echo 'Codex Merge starting. Dashboard password: /config/dashboard.token (never logged).'
exec python3 /opt/codex-merge/supervisor.py
