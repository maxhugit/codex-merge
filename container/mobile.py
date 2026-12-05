"""Restore opted-in ChatGPT Remote access without replacing an active app-server.

Codex owns authentication, device pairings and the relay. Only the opt-in flag is
ours; it lives beside Codex's own persistent state. No pairing secrets are logged
or sent to the status dashboard.
"""
import argparse
import asyncio
from contextlib import contextmanager
import fcntl
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
import time

HOME = Path(os.environ.get('CODEX_HOME', str(Path.home() / '.codex')))
SETTINGS = HOME / 'codex-merge-mobile.json'
STATUS = HOME / 'codex-merge-mobile-status.json'


def read_json(path):
    try:
        return json.loads(path.read_text())
    except FileNotFoundError:
        return {}


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, filename = tempfile.mkstemp(prefix=path.name + '.tmp-', dir=path.parent)
    temporary = Path(filename)
    try:
        with os.fdopen(fd, 'w') as stream:
            json.dump(value, stream)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


@contextmanager
def action_lock():
    HOME.mkdir(parents=True, exist_ok=True)
    fd = os.open(HOME / 'codex-merge-mobile.lock', os.O_RDWR | os.O_CREAT, 0o600)
    with os.fdopen(fd, 'r+') as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def enabled():
    return read_json(SETTINGS).get('enabled') is True


def codex(*args, timeout=90, missing_ok=False):
    result = subprocess.run(['codex', *args], capture_output=True, text=True, timeout=timeout)
    if result.returncode:
        if missing_ok:
            return {}
        # CLI failures can include account details: leave raw diagnostics private.
        raise RuntimeError('Codex command failed: ' + ' '.join(args))
    return json.loads(result.stdout)


async def remote_request(socket_path, method):
    # Debian supplies this dependency; the HTTP dashboard remains standard-library only.
    import websockets
    async with websockets.unix_connect(str(socket_path), uri='ws://localhost/',
                                      open_timeout=10, close_timeout=2, max_size=2**20) as ws:
        await ws.send(json.dumps({'id': 1, 'method': 'initialize', 'params': {
            'clientInfo': {'name': 'codex_merge_mobile', 'version': '1.0.0'},
            'capabilities': {'experimentalApi': True}}}))

        async def response(request_id):
            while True:
                value = json.loads(await asyncio.wait_for(ws.recv(), timeout=20))
                if value.get('id') == request_id:
                    if 'error' in value:
                        raise RuntimeError('Codex rejected ' + method)
                    return value['result']

        await response(1)
        await ws.send(json.dumps({'method': 'initialized'}))
        await ws.send(json.dumps({'id': 2, 'method': method,
                                 'params': {'ephemeral': True}}))
        result = await response(2)
        deadline = time.monotonic() + 15
        while result.get('status') == 'connecting' and time.monotonic() < deadline:
            try:
                value = json.loads(await asyncio.wait_for(ws.recv(), timeout=3))
            except asyncio.TimeoutError:
                continue
            if value.get('method') == 'remoteControl/status/changed':
                result = value['params']
        return result


def ensure_remote():
    info = codex('app-server', 'daemon', 'version', timeout=20, missing_ok=True)
    if info.get('status') != 'running':
        # On a fresh container there is no SSH-launched server to adopt.
        # Use the official lifecycle and persistent Codex installation.
        result = codex('remote-control', 'start', '--json')
        return result.get('remoteControl', result)
    # Desktop SSH sessions can own an unmanaged server. Enable its existing
    # relay in place; the lifecycle CLI refuses to replace such a server.
    return asyncio.run(remote_request(info['socketPath'], 'remoteControl/enable'))


def disable_remote():
    info = codex('app-server', 'daemon', 'version', timeout=20, missing_ok=True)
    if info.get('status') == 'running' and not info.get('backend'):
        return asyncio.run(remote_request(info['socketPath'], 'remoteControl/disable'))
    # Also turn off native restoration on a managed daemon. This explicit
    # operation uses Codex's own persisted settings and lifecycle.
    codex('app-server', 'daemon', 'disable-remote-control')
    return {}


def write_status(is_enabled, result=None, error=False):
    result = result or {}
    save_json(STATUS, {'enabled': is_enabled,
                      'connected': result.get('status') == 'connected',
                      'state': 'error' if error else result.get('status', 'disabled'),
                      'updated_at': time.time()})


def service():
    stopping = False

    def stop(*_):
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    previous = None
    while not stopping:
        is_enabled = False
        try:
            with action_lock():
                is_enabled = enabled()
                result = ensure_remote() if is_enabled else disable_remote() if SETTINGS.exists() else {}
                write_status(is_enabled, result)
                state = result.get('status', 'disabled')
        except Exception:
            # Never log RPC payloads, account credentials or pairing codes.
            write_status(is_enabled, error=True)
            state = 'error'
        if state != previous:
            print('ChatGPT Remote: ' + state, flush=True)
            previous = state
        for _ in range(20):
            if stopping:
                break
            time.sleep(1)


def main():
    parser = argparse.ArgumentParser(description='Persistent ChatGPT mobile access (run as codex).')
    parser.add_argument('action', choices=['enable', 'disable', 'status', 'pair', 'service'])
    args = parser.parse_args()
    if os.getuid() == 0:
        parser.error('Run as the codex user, not root.')
    if args.action == 'service':
        service()
    elif args.action == 'status':
        print(json.dumps(read_json(STATUS)))
    else:
        with action_lock():
            operate(args.action, parser)


def operate(action, parser):
    if action == 'enable':
        save_json(SETTINGS, {'enabled': True})
        result = ensure_remote()
        write_status(True, result)
        print('ChatGPT Remote: ' + result.get('status', 'unknown'))
    elif action == 'disable':
        save_json(SETTINGS, {'enabled': False})
        disable_remote()
        write_status(False)
        print('ChatGPT Remote disabled; device pairings are retained by Codex.')
    elif action == 'pair':
        if not enabled():
            parser.error('First run: codex-mobile enable')
        result = ensure_remote()
        if result.get('status') != 'connected':
            parser.error('Remote relay is not connected; inspect codex-mobile status.')
        # Pair only on explicit request. Codes are printed to the SSH operator,
        # never written to the public dashboard, settings, or container logs.
        output = codex('remote-control', 'pair', '--json', timeout=40)
        print(json.dumps({key: output[key] for key in ['manualPairingCode', 'expiresAt']}))


if __name__ == '__main__':
    try:
        main()
    except Exception as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
