"""Root-only collector and service supervisor. HTTP runs as a separate user."""
import datetime
import json
import os
from pathlib import Path
import pwd
import re
import shutil
import signal
import socket
import subprocess
import time

RUNTIME = Path('/run/codex-merge')
CGROUP = Path('/sys/fs/cgroup')


def command(args, **kwargs):
    return subprocess.run(args, capture_output=True, text=True, timeout=5, **kwargs)


def read_number(path):
    try:
        value = Path(path).read_text().strip()
        return int(value) if value != 'max' else None
    except (OSError, ValueError):
        return None


def process_rows():
    rows = []
    for line in command(['ps', '-eo', 'pid=,ppid=,etimes=,args=']).stdout.splitlines():
        fields = line.strip().split(None, 3)
        if len(fields) == 4:
            try:
                rows.append((int(fields[0]), int(fields[1]), int(fields[2]), fields[3]))
            except ValueError:
                pass
    return rows


def ssh_sessions(rows, sockets, environment_peers=None):
    peers = {}
    for line in sockets.splitlines():
        fields = line.split()
        if len(fields) >= 5:
            for pid in re.findall(r'pid=(\d+)', line):
                peers[int(pid)] = fields[4]
    sessions = []
    parents = {pid: parent for pid, parent, _, _ in rows}
    for pid, parent, elapsed, args in rows:
        match = re.fullmatch(r'sshd(?:-session)?: codex@(.+)', args)
        if not match:
            continue
        peer = peers.get(pid) or peers.get(parent) or peers.get(parents.get(parent))
        if not peer:
            # Docker's default capabilities can hide sshd socket PIDs from ss.
            # An exec child still inherits SSH_CONNECTION; read it as codex, not root.
            for child, remote in (environment_peers or {}).items():
                ancestor = int(child)
                for _ in range(32):
                    if ancestor == pid:
                        peer = remote
                        break
                    ancestor = parents.get(ancestor, 0)
                    if not ancestor:
                        break
                if peer:
                    break
        sessions.append({'id': pid, 'user': 'codex', 'remote': peer or 'Origine indisponible',
                         'terminal': match.group(1), 'seconds': elapsed})
    return sessions


class Metrics:
    def __init__(self):
        self.previous = None

    def sample(self):
        cpu = None
        cores = os.cpu_count() or 1
        try:
            quota, period = (CGROUP / 'cpu.max').read_text().split()
            if quota != 'max':
                cores = min(cores, int(quota) / int(period))
            stats = dict(line.split() for line in (CGROUP / 'cpu.stat').read_text().splitlines())
            now, used = time.monotonic(), int(stats['usage_usec'])
            if self.previous:
                before, previous_used = self.previous
                cpu = round(max(0, min(100, (used - previous_used) / 1e6 / (now - before) / cores * 100)), 1)
            self.previous = (now, used)
        except (OSError, ValueError, KeyError):
            pass
        used = read_number(CGROUP / 'memory.current')
        limit = read_number(CGROUP / 'memory.max')
        if limit is None:
            try:
                values = dict(line.split(':', 1) for line in Path('/proc/meminfo').read_text().splitlines())
                limit = int(values['MemTotal'].split()[0]) * 1024
            except (OSError, ValueError, KeyError):
                pass
        disk = shutil.disk_usage('/workspace')
        return {'cpu_percent': cpu, 'cpu_cores': cores, 'memory_used': used,
                'memory_limit': limit, 'disk_total': disk.total, 'disk_free': disk.free}


def write_status(status):
    target = RUNTIME / 'status.json'
    temporary = target.with_suffix('.tmp')
    temporary.write_text(json.dumps(status))
    os.chmod(temporary, 0o640)
    os.chown(temporary, 0, pwd.getpwnam('merge-status').pw_gid)
    temporary.replace(target)


def mobile_status(path=Path('/config/home/.codex/codex-merge-mobile-status.json')):
    try:
        value = json.loads(path.read_text())
        if not isinstance(value, dict):
            return None
        states = {'connected', 'connecting', 'disabled', 'disconnected', 'errored', 'error'}
        return {'enabled': value.get('enabled') is True,
                'connected': value.get('connected') is True,
                'state': value.get('state') if value.get('state') in states else 'error',
                'updated_at': value.get('updated_at') if type(value.get('updated_at')) in (int, float) else 0}
    except (OSError, ValueError, TypeError):
        return None


def main():
    started = time.monotonic()
    account = pwd.getpwnam('merge-status')
    children = [subprocess.Popen(['/usr/sbin/sshd', '-D', '-e']),
                subprocess.Popen(['python3', '/opt/codex-merge/dashboard.py'],
                                 user=account.pw_uid, group=account.pw_gid, extra_groups=[]),
                subprocess.Popen(['gosu', 'codex', 'env', 'HOME=/home/codex',
                                  'codex-mobile', 'service'])]
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    metrics = Metrics()
    version = command(['codex', '--version']).stdout.strip()
    build = json.loads(Path('/opt/codex-merge/build.json').read_text())
    next_auth = 0
    authenticated = False
    try:
        while not stopping:
            if any(child.poll() is not None for child in children):
                raise RuntimeError('A required service stopped')
            if time.monotonic() >= next_auth:
                try:
                    result = command(['gosu', 'codex', 'env', 'HOME=/home/codex', 'codex', 'login', 'status'])
                    authenticated = result.returncode == 0
                except (OSError, subprocess.TimeoutExpired):
                    authenticated = None
                next_auth = time.monotonic() + 30
            ssh_ok = bool(command(['ss', '-Hltn', '( sport = :22 )']).stdout.strip())
            rows = process_rows()
            sockets = command(['ss', '-Htnp', 'state', 'established', '( sport = :22 )']).stdout
            # With an explicit state filter ss omits the state column. Normalize for the parser.
            sockets = '\n'.join('ESTAB ' + line for line in sockets.splitlines())
            try:
                result = command(['gosu', 'codex', 'python3', '-I', '/opt/codex-merge/connection_peers.py'])
                environment_peers = json.loads(result.stdout) if result.returncode == 0 else {}
            except (OSError, ValueError, subprocess.TimeoutExpired):
                environment_peers = {}
            status = {'healthy': ssh_ok and bool(version), 'ssh': ssh_ok,
                      'codex_version': version, 'codex_authenticated': authenticated,
                      'app_servers': sum(bool(re.search(r'(?:^|/)codex(?:\s|$).*\bapp-server\b', args))
                                         for _, _, _, args in rows),
                      'hostname': socket.gethostname(), 'uptime': int(time.monotonic() - started),
                      'updated_at': datetime.datetime.now(datetime.timezone.utc).isoformat(),
                      'build': build, 'sessions': ssh_sessions(rows, sockets, environment_peers), **metrics.sample()}
            status['mobile'] = mobile_status()
            write_status(status)
            for _ in range(10):
                if stopping:
                    break
                time.sleep(.3)
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == '__main__':
    main()
