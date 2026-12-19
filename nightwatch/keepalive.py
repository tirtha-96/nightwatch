"""Self-ping so a free Render instance does not fall asleep during the 48 h night.

Render sets RENDER_EXTERNAL_URL. When it (or KEEPALIVE_URL) is set, GET <url>/health runs
every KEEPALIVE_SECONDS (default 600; Render sleeps after 15 min without traffic).
The GitHub Action in .github/workflows/keepalive.yml is a second, outside pinger.
"""
import asyncio
import os
import urllib.request


def _url():
    base = os.environ.get("KEEPALIVE_URL") or os.environ.get("RENDER_EXTERNAL_URL") or ""
    return base.rstrip("/") + "/health" if base else None


def _ping(url):
    with urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "nightwatch-keepalive"}),
                                timeout=10) as r:
        r.read()


async def _loop(url, every):
    while True:
        await asyncio.sleep(every)
        try:
            await asyncio.to_thread(_ping, url)
        except Exception as e:
            print(f"[keepalive] ping failed: {e!r}", flush=True)


def start():
    """Start the ping loop if a public URL is known. Returns the task, or None."""
    url = _url()
    if not url:
        return None
    every = float(os.environ.get("KEEPALIVE_SECONDS", "600"))
    print(f"[keepalive] pinging {url} every {every:.0f}s", flush=True)
    return asyncio.ensure_future(_loop(url, every))
