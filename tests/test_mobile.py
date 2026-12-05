import asyncio
import importlib.util
import io
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
import subprocess
from unittest.mock import patch

CONTAINER = Path(os.environ.get('CODEX_MERGE_CONTAINER_DIR',
                 str(Path(__file__).resolve().parents[1] / 'container')))
spec = importlib.util.spec_from_file_location('mobile', CONTAINER / 'mobile.py')
mobile = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mobile)


class MobileSettingsTest(unittest.TestCase):
    def test_cold_boot_without_control_socket_starts_official_server(self):
        responses = [subprocess.CompletedProcess([], 1, '', 'Socket does not exist'),
                     subprocess.CompletedProcess([], 0, '{"status":"connected"}', '')]
        with patch.object(mobile.subprocess, 'run', side_effect=responses) as run:
            self.assertEqual(mobile.ensure_remote()['status'], 'connected')
        self.assertEqual(run.call_args_list[1].args[0],
                         ['codex', 'remote-control', 'start', '--json'])

    def test_pair_prints_only_manual_code_and_expiry(self):
        parser = unittest.mock.Mock()
        output = io.StringIO()
        with patch.object(mobile, 'enabled', return_value=True), \
             patch.object(mobile, 'ensure_remote', return_value={'status': 'connected'}), \
             patch.object(mobile, 'codex', return_value={'manualPairingCode': 'TEST-CODE',
                         'expiresAt': 123, 'pairingCode': 'PRIVATE-PAIRING-TOKEN'}), \
             patch('sys.stdout', output):
            mobile.operate('pair', parser)
        self.assertEqual(json.loads(output.getvalue()),
                         {'manualPairingCode': 'TEST-CODE', 'expiresAt': 123})
        self.assertNotIn('PRIVATE', output.getvalue())

    def test_opt_in_and_private_settings_survive_a_new_process(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'home' / 'codex-merge-mobile.json'
            with patch.object(mobile, 'SETTINGS', path):
                self.assertFalse(mobile.enabled())
                mobile.save_json(path, {'enabled': True})
                self.assertEqual(path.stat().st_mode & 0o777, 0o600)
                self.assertTrue(mobile.enabled())
                # Reload from disk, with no in-memory state or container path.
                self.assertTrue(json.loads(path.read_text())['enabled'])
                mobile.save_json(path, {'enabled': False})
                self.assertFalse(mobile.enabled())

    def test_status_never_exposes_pairing_or_identity_secrets(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / 'status.json'
            with patch.object(mobile, 'STATUS', path):
                mobile.write_status(True, {'status': 'connected',
                                          'manualPairingCode': 'SECRET-CODE',
                                          'installationId': 'private-id',
                                          'token': 'SECRET-TOKEN'})
            value = path.read_text()
            self.assertTrue(json.loads(value)['connected'])
            self.assertNotIn('SECRET', value)
            self.assertNotIn('private-id', value)


@unittest.skipUnless(importlib.util.find_spec('websockets'), 'websockets supplied by the container image')
class MobileProtocolTest(unittest.TestCase):
    def setUp(self):
        import websockets
        self.temporary = tempfile.TemporaryDirectory(prefix='mobile-rpc-')
        self.socket = str(Path(self.temporary.name) / 'control.sock')
        self.loop = asyncio.new_event_loop()
        self.calls = []
        self.running = threading.Event()
        self.fail = False

        async def handler(ws, path):
            async for raw in ws:
                message = json.loads(raw)
                self.calls.append(message)
                if message['method'] == 'initialize':
                    # Interleaved notifications must not be mistaken for replies.
                    await ws.send(json.dumps({'method': 'remoteControl/status/changed',
                                              'params': {'status': 'disabled'}}))
                    reply = {'id': message['id'], 'result': {}}
                elif message['method'] == 'initialized':
                    continue
                elif self.fail:
                    reply = {'id': message['id'], 'error': {'code': -1, 'message': 'SECRET'}}
                else:
                    reply = {'id': message['id'], 'result': {
                        'status': 'connecting' if message['method'] == 'remoteControl/enable' else 'disabled'}}
                await ws.send(json.dumps(reply))
                if message['method'] == 'remoteControl/enable' and not self.fail:
                    await ws.send(json.dumps({'method': 'remoteControl/status/changed',
                                              'params': {'status': 'connected'}}))

        def server_thread():
            asyncio.set_event_loop(self.loop)
            self.server = self.loop.run_until_complete(websockets.unix_serve(handler, self.socket))
            self.running.set()
            self.loop.run_forever()

        self.thread = threading.Thread(target=server_thread, daemon=True)
        self.thread.start()
        self.assertTrue(self.running.wait(5))

    def tearDown(self):
        async def close():
            self.server.close()
            await self.server.wait_closed()
        asyncio.run_coroutine_threadsafe(close(), self.loop).result(5)
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        self.loop.close()
        self.temporary.cleanup()

    def test_adopts_unmanaged_server_without_a_restart(self):
        with patch.object(mobile, 'codex', return_value={
                'status': 'running', 'socketPath': self.socket}) as cli:
            result = mobile.ensure_remote()
        self.assertEqual(result['status'], 'connected')
        self.assertEqual(cli.call_count, 1, 'Must not start, stop, bootstrap or replace the server')
        requests = [r for r in self.calls if r['method'] == 'remoteControl/enable']
        self.assertEqual(requests[0]['params'], {'ephemeral': True})

    def test_rpc_errors_do_not_leak_server_payloads(self):
        self.fail = True
        with self.assertRaises(RuntimeError) as error:
            asyncio.run(mobile.remote_request(self.socket, 'remoteControl/enable'))
        self.assertNotIn('SECRET', str(error.exception))

    def test_fresh_container_uses_official_start(self):
        with patch.object(mobile, 'codex', side_effect=[{'status': 'stopped'},
                          {'status': 'connected'}]) as cli:
            self.assertEqual(mobile.ensure_remote()['status'], 'connected')
        self.assertEqual(cli.call_args_list[1].args,
                         ('remote-control', 'start', '--json'))

    def test_disable_keeps_unmanaged_server_running(self):
        with patch.object(mobile, 'codex', return_value={
                'status': 'running', 'socketPath': self.socket}) as cli:
            mobile.disable_remote()
        self.assertEqual(cli.call_count, 1)
        self.assertTrue(any(r['method'] == 'remoteControl/disable' for r in self.calls))


if __name__ == '__main__':
    unittest.main()
