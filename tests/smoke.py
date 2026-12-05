"""Exercise the real image without model calls or production credentials."""
import http.cookiejar
import json
import os
from pathlib import Path
import secrets
import select
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request


def run(*args, **kwargs):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=90, **kwargs).stdout.strip()


def main():
    image = sys.argv[1] if len(sys.argv) > 1 else 'codex-merge:test'
    name = 'codex-merge-smoke-' + secrets.token_hex(4)
    process = None
    with tempfile.TemporaryDirectory(prefix='merge-smoke-') as folder:
        root = Path(folder)
        config, workspace = root / 'config', root / 'workspace'
        config.mkdir(); workspace.mkdir()
        os.chmod(root, 0o755)
        # Root-run tests use the image's codex IDs, avoiding the base node user.
        test_uid = int(os.environ.get('TEST_PUID', str(os.getuid() or 1100)))
        test_gid = int(os.environ.get('TEST_PGID', str(os.getgid() or 1100)))
        if os.getuid() == 0:
            os.chown(workspace, test_uid, test_gid)
        run('ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(root / 'client'))
        (config / 'authorized_keys').write_text((root / 'client.pub').read_text())

        def start():
            run('docker', 'run', '-d', '--name', name, '--cpus=1', '--memory=512m',
                '-p', '127.0.0.1::22', '-p', '127.0.0.1::8080',
                '-e', f'PUID={test_uid}', '-e', f'PGID={test_gid}',
                '-v', f'{config}:/config', '-v', f'{workspace}:/workspace', image)
            web_port = run('docker', 'port', name, '8080/tcp').rsplit(':', 1)[1]
            ssh_port = run('docker', 'port', name, '22/tcp').rsplit(':', 1)[1]
            url = f'http://127.0.0.1:{web_port}'
            for _ in range(60):
                try:
                    with urllib.request.urlopen(url + '/healthz', timeout=2) as response:
                        if json.load(response)['status'] == 'ok':
                            break
                except (OSError, ValueError):
                    time.sleep(1)
            else:
                raise RuntimeError('Image never became healthy')
            return url, ssh_port

        try:
            url, ssh_port = start()
            ssh = ['ssh', '-i', str(root / 'client'), '-p', ssh_port,
                   '-o', 'UserKnownHostsFile=' + str(root / 'known_hosts'),
                   '-o', 'StrictHostKeyChecking=accept-new', '-o', 'BatchMode=yes', '-o', 'ConnectTimeout=5',
                   'codex@127.0.0.1']
            output = run(*ssh, 'codex --version && test "$(id -u)" != 0 && touch /workspace/persistence-test')
            assert 'codex-cli' in output
            mobile_status = json.loads(run(*ssh, 'codex-mobile status'))
            assert mobile_status['enabled'] is False, 'Mobile access must be opt-in'
            # Run the real Unix-WebSocket protocol tests with the dependency
            # shipped in the image; no account or external relay is used.
            run('docker', 'cp', str(Path(__file__).with_name('test_mobile.py')),
                name + ':/tmp/test_mobile.py')
            run('docker', 'exec', '-e', 'CODEX_MERGE_CONTAINER_DIR=/opt/codex-merge',
                name, 'python3', '/tmp/test_mobile.py', '-v')
            # Exercise the same stdio protocol used by remote desktop clients.
            engine = subprocess.Popen([*ssh, 'codex app-server'], stdin=subprocess.PIPE,
                                      stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
            try:
                engine.stdin.write(json.dumps({'id': 0, 'method': 'initialize', 'params': {
                    'clientInfo': {'name': 'codex_merge_smoke', 'version': '1.0.0'}}}) + '\n')
                engine.stdin.flush()
                assert select.select([engine.stdout], [], [], 15)[0], 'App-server did not answer over SSH'
                handshake = json.loads(engine.stdout.readline())
                assert handshake.get('id') == 0 and 'result' in handshake, 'App-server initialization failed'
            finally:
                engine.stdin.close()
                try:
                    engine.wait(timeout=10)
                except subprocess.TimeoutExpired:
                    engine.terminate()
                    engine.wait(timeout=5)
            denied = subprocess.run([*ssh[:-1], 'root@127.0.0.1', 'true'], capture_output=True, timeout=10)
            assert denied.returncode != 0, 'Root SSH must be denied'
            run('docker', 'exec', name, 'test', '!', '-e', '/var/run/docker.sock')
            try:
                urllib.request.urlopen(url + '/api/status')
                raise AssertionError('Status API must require authentication')
            except urllib.error.HTTPError as error:
                assert error.code == 401
            token = run('docker', 'exec', name, 'cat', '/config/dashboard.token')
            opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar()))
            request = urllib.request.Request(url + '/api/login',
                                            json.dumps({'password': token}).encode(),
                                            {'Content-Type': 'application/json'})
            with opener.open(request) as response:
                assert response.status == 200
            process = subprocess.Popen([*ssh, 'sleep 45'], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            for _ in range(15):
                with opener.open(url + '/api/status') as response:
                    status = json.load(response)
                if status['sessions']:
                    break
                time.sleep(1)
            assert status['sessions'], 'Noninteractive SSH must appear in the dashboard'
            assert all(session['remote'] != 'Origine indisponible' for session in status['sessions'])
            assert not status['codex_authenticated'], 'No production Codex login belongs in the image'
            assert token not in json.dumps(status)
            assert status['memory_used'] > 0 and status['memory_limit'] <= 512 * 1024 * 1024
            host_key = run('docker', 'exec', name, 'ssh-keygen', '-lf', '/config/ssh/ssh_host_ed25519_key.pub')
            # Outbound SSH credentials and global agent instructions must also
            # survive replacement. Use only a disposable key and loopback host.
            server_public_key = run('docker', 'exec', name, 'cat', '/config/ssh/ssh_host_ed25519_key.pub')
            outbound_public_key = run('docker', 'exec', '--user', 'codex',
                                      '-e', 'HOME=/home/codex', name, 'python3', '-c', '''
import subprocess, sys
from pathlib import Path
home = Path.home()
key = home / '.ssh/outbound_test'
subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-f', str(key)], check=True)
config = home / '.ssh/config'
config.write_text('Host persisted-test\\n  HostName 127.0.0.1\\n  User codex\\n'
                  '  IdentityFile ~/.ssh/outbound_test\\n  IdentitiesOnly yes\\n'
                  '  BatchMode yes\\n  StrictHostKeyChecking yes\\n  ConnectTimeout 5\\n')
config.chmod(0o600)
known = home / '.ssh/known_hosts'
known.write_text('127.0.0.1 ' + sys.argv[1] + '\\n')
known.chmod(0o600)
(home / '.codex/AGENTS.md').write_text('Persistent outbound SSH alias: persisted-test\\n')
print(key.with_suffix('.pub').read_text().strip())
''', server_public_key)
            run('docker', 'exec', name, 'python3', '-c',
                'import sys; from pathlib import Path; '
                'p=Path("/config/authorized_keys"); '
                'p.write_text(p.read_text().rstrip()+"\\n"+sys.argv[1]+"\\n")', outbound_public_key)
            run('docker', 'stop', '-t', '10', name)
            process.wait(timeout=10); process = None
            run('docker', 'rm', name)
            url, ssh_port = start()
            ssh[4] = ssh_port
            assert run('docker', 'exec', name, 'ssh-keygen', '-lf', '/config/ssh/ssh_host_ed25519_key.pub') == host_key
            assert run('docker', 'exec', name, 'cat', '/config/dashboard.token') == token
            run('docker', 'exec', name, 'test', '-f', '/workspace/persistence-test')
            assert run('docker', 'exec', '--user', 'codex', '-e', 'HOME=/home/codex',
                       name, 'ssh', 'persisted-test', 'id -un') == 'codex'
            assert run('docker', 'exec', '--user', 'codex', name, 'cat',
                       '/home/codex/.codex/AGENTS.md') == 'Persistent outbound SSH alias: persisted-test'
            mobile_status = json.loads(run(*ssh, 'codex-mobile status'))
            assert mobile_status['enabled'] is False
            print('PASS: SSH, Codex app-server handshake, mobile opt-in/protocol/privacy, root denial, private dashboard, active connections, resource limits, persistent outbound SSH and agent instructions.')
        except Exception as error:
            # Test containers contain only disposable, generated credentials.
            if isinstance(error, subprocess.CalledProcessError):
                print(error.stderr, file=sys.stderr)
            diagnostic = subprocess.run(['docker', 'logs', '--tail', '40', name],
                                        capture_output=True, text=True, timeout=10)
            print(diagnostic.stdout + diagnostic.stderr, file=sys.stderr)
            raise
        finally:
            if process is not None:
                process.terminate()
            subprocess.run(['docker', 'rm', '-f', name], capture_output=True, timeout=30)
            # Container-created root-owned files need cleanup on Linux CI runners.
            subprocess.run(['docker', 'run', '--rm', '--entrypoint', '/bin/sh',
                            '-v', f'{root}:/cleanup', image,
                            '-c', 'chown -R "$1:$2" /cleanup', 'sh', str(os.getuid()), str(os.getgid())],
                           capture_output=True, timeout=30)


if __name__ == '__main__':
    main()
