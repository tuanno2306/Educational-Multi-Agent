"""Container readiness without contacting Supabase or model providers."""

from urllib.request import urlopen

for path in ("/", "/api/live"):
    with urlopen("http://127.0.0.1:8080" + path, timeout=4) as response:
        if response.status != 200:
            raise SystemExit(1)
