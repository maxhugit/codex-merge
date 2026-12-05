import json
import os
import sys
import urllib.request

try:
    url = 'http://127.0.0.1:' + os.environ.get('DASHBOARD_PORT', '8080') + '/healthz'
    with urllib.request.urlopen(url, timeout=3) as response:
        sys.exit(0 if json.load(response).get('status') == 'ok' else 1)
except Exception:
    sys.exit(1)
