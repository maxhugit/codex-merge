#!/bin/bash
# Run on Unraid. Contains no personal keys or passwords.
set -euo pipefail
bind_address=''
key_source=''
while [[ $# -gt 0 ]]; do
  case "$1" in
    --bind) bind_address="${2:?Missing LAN IP}"; shift 2 ;;
    --authorized-keys) key_source="${2:?Missing public key file}"; shift 2 ;;
    *) echo "Usage: $0 --bind LAN_IP --authorized-keys PUBLIC_KEY_FILE" >&2; exit 2 ;;
  esac
done
[[ $(id -u) == 0 && -f /etc/unraid-version ]] || { echo 'Run as root on Unraid.' >&2; exit 1; }
[[ "$bind_address" =~ ^[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+$ && -s "$key_source" ]] || {
  echo 'A LAN IPv4 address and public authorized-keys file are required.' >&2; exit 1;
}
python3 - "$bind_address" <<'PY'
import ipaddress, sys
address = ipaddress.ip_address(sys.argv[1])
assert address.is_private and not address.is_loopback and not address.is_unspecified, 'Use a LAN address'
PY
if docker container inspect codex-merge >/dev/null 2>&1; then
  echo 'codex-merge already exists; use DockerMan to update it.' >&2; exit 1
fi
config=/mnt/user/appdata/codex-merge
workspace=/mnt/user/codex-merge
template=/boot/config/plugins/dockerMan/templates-user/my-codex-merge.xml
[[ ! -e "$config/authorized_keys" && ! -e "$template" ]] || {
  echo 'Existing configuration found; refusing to overwrite it.' >&2; exit 1;
}
ssh-keygen -l -f "$key_source" >/dev/null
for port in 2222 8186; do
  python3 - "$bind_address" "$port" <<'PY'
import socket, sys
with socket.socket() as sock:
    sock.bind((sys.argv[1], int(sys.argv[2])))
PY
done
docker pull ghcr.io/maxhugit/codex-merge:latest
install -d -m 755 "$config" "$workspace" "$(dirname "$template")"
install -m 644 "$key_source" "$config/authorized_keys"
chown 99:100 "$workspace"
docker run -d --name codex-merge --hostname codex-merge --restart unless-stopped \
  --cpus=4 --memory=4g --pids-limit=512 \
  --log-driver=json-file --log-opt max-size=10m --log-opt max-file=3 \
  --label net.unraid.docker.managed=dockerman \
  --label 'net.unraid.docker.webui=http://[IP]:[PORT:8080]/' \
  -p "$bind_address:2222:22" -p "$bind_address:8186:8080" \
  -e PUID=99 -e PGID=100 -e TZ=Europe/Paris \
  -v "$config:/config" -v "$workspace:/workspace" \
  ghcr.io/maxhugit/codex-merge:latest
for attempt in $(seq 1 40); do
  health=$(docker inspect --format '{{.State.Health.Status}}' codex-merge)
  [[ "$health" == healthy ]] && break
  sleep 2
done
[[ "$health" == healthy ]] || { echo 'Container did not become healthy; inspect its logs.' >&2; exit 1; }
python3 - "$bind_address" "$template" <<'PY'
from pathlib import Path
import json, re, sys
import xml.etree.ElementTree as ET
address, target = sys.argv[1:]
root = ET.Element('Container', {'version': '2'})
values = {'Name': 'codex-merge', 'Repository': 'ghcr.io/maxhugit/codex-merge:latest',
          'Registry': 'https://github.com/maxhugit/codex-merge/pkgs/container/codex-merge',
          'Network': 'bridge', 'MyIP': '', 'Shell': 'bash', 'Privileged': 'false',
          'Support': 'https://github.com/maxhugit/codex-merge/issues',
          'Project': 'https://github.com/maxhugit/codex-merge',
          'Overview': 'Codex over SSH (2222), with a private status dashboard (8186).',
          'WebUI': 'http://[IP]:[PORT:8080]/',
          'ExtraParams': f'--hostname=codex-merge --cpus=4 --memory=4g --pids-limit=512 --restart=unless-stopped '
                         f'--log-driver=json-file --log-opt=max-size=10m --log-opt=max-file=3 '
                         f'-p {address}:2222:22 -p {address}:8186:8080'}
for key, value in values.items():
    ET.SubElement(root, key).text = value
for name, destination, kind, value in [
    ('Configuration', '/config', 'Path', '/mnt/user/appdata/codex-merge'),
    ('Workspace', '/workspace', 'Path', '/mnt/user/codex-merge'),
    ('PUID', 'PUID', 'Variable', '99'), ('PGID', 'PGID', 'Variable', '100'),
    ('Timezone', 'TZ', 'Variable', 'Europe/Paris')]:
    ET.SubElement(root, 'Config', {'Name': name, 'Target': destination, 'Default': value,
                                 'Mode': 'rw' if kind == 'Path' else '', 'Type': kind,
                                 'Display': 'always', 'Required': 'true', 'Mask': 'false'}).text = value
ET.indent(root)
ET.ElementTree(root).write(target, encoding='utf-8', xml_declaration=True)
client = Path('/usr/local/emhttp/plugins/dynamix.docker.manager/include/DockerClient.php').read_text()
match = re.search(r"'autostart-file'\s*=>\s*\"([^\"]+)\"", client)
if not match:
    raise SystemExit('Unable to discover the DockerMan autostart file')
autostart = Path(match.group(1))
entries = autostart.read_text().splitlines() if autostart.exists() else []
if not any(line.split() and line.split()[0] == 'codex-merge' for line in entries):
    autostart.write_text('\n'.join(entries + ['codex-merge 0']) + '\n')
settings = Path('/boot/config/plugins/ca.update.applications/DockerUpdateSettings.json')
if settings.exists():
    data = json.loads(settings.read_text())
    backup = settings.with_suffix('.json.before-codex-merge')
    if not backup.exists():
        backup.write_text(settings.read_text())
    data.setdefault('containers', {})['codex-merge'] = {'name': 'codex-merge', 'update': True}
    temporary = settings.with_suffix('.tmp')
    temporary.write_text(json.dumps(data, indent=2))
    temporary.replace(settings)
    print('CA Auto Update: codex-merge selected; existing schedule preserved.')
else:
    print('CA Auto Update is not configured. Configure it to enable automatic deployment.')
PY
echo "Codex Merge healthy. SSH: $bind_address:2222 ; dashboard: http://$bind_address:8186"
echo 'Read the dashboard password locally: docker exec codex-merge cat /config/dashboard.token'
