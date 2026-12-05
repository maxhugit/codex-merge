"""Read only SSH_CONNECTION from this account's processes; never emit other env."""
import ipaddress
import json
from pathlib import Path


def collect():
    peers = {}
    for process in Path('/proc').iterdir():
        if not process.name.isdigit():
            continue
        try:
            for entry in (process / 'environ').read_bytes().split(b'\0'):
                if not entry.startswith(b'SSH_CONNECTION='):
                    continue
                fields = entry.split(b'=', 1)[1].decode().split()
                if len(fields) != 4:
                    continue
                address = ipaddress.ip_address(fields[0])
                port = int(fields[1])
                if 0 < port <= 65535:
                    host = f'[{address}]' if address.version == 6 else str(address)
                    peers[process.name] = f'{host}:{port}'
        except (OSError, ValueError, UnicodeError):
            pass
    return peers


if __name__ == '__main__':
    print(json.dumps(collect()))
