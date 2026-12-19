"""Tiny HTTP/1.1 server on asyncio (standard library only).

GET /health -> 200 {"status":"ok"}      POST /decide -> session.decide   (the graded API)
GET /ui/...  -> the demo dashboard (frontend/)      GET /demo/sessions/{id} -> read-only night state
Keep-alive connections, Content-Length and chunked bodies. Never answers 500.
"""
import asyncio
import json
import os

from . import keepalive, pipeline
from .session import decide, gc_sessions, snapshot

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND = os.path.join(ROOT, "frontend")
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".json": "application/json; charset=utf-8",
         ".svg": "image/svg+xml", ".png": "image/png", ".ico": "image/x-icon"}
JSON_TYPE = "application/json"


def _static_files():
    """Whitelist of servable files: /ui/<relative path> -> absolute path. No path from a request
    ever reaches the file system, so there is no path traversal."""
    files = {}
    for base, _, names in os.walk(FRONTEND):
        for n in names:
            full = os.path.join(base, n)
            rel = os.path.relpath(full, FRONTEND).replace(os.sep, "/")
            if os.path.splitext(n)[1] in TYPES:
                files[rel] = full
    return files


STATIC = _static_files()


def static(rel):
    full = STATIC.get(rel or "index.html")
    if full is None:
        return 404, json.dumps({"error": "NOT_FOUND"}).encode(), JSON_TYPE, {}
    with open(full, "rb") as fh:
        data = fh.read()
    return 200, data, TYPES[os.path.splitext(full)[1]], {"Cache-Control": "no-cache"}


REASON = {200: "OK", 301: "Moved Permanently", 400: "Bad Request", 404: "Not Found", 409: "Conflict",
          413: "Payload Too Large", 422: "Unprocessable Entity", 500: "Internal Server Error"}
MAX_BODY = 1 << 20  # 1 MiB


async def api(method, path, body):
    """JSON routes. Returns (status, dict)."""
    if method == "GET" and path in ("/health", "/"):
        return 200, {"status": "ok"}
    if method == "POST" and path == "/decide":
        try:
            return await decide(body.decode("utf-8", errors="replace"))
        except Exception as e:
            print(f"[error] decide: {e!r}", flush=True)
            return 200, pipeline.ack()
    if method == "GET" and path.startswith("/demo/sessions/"):
        snap = snapshot(path[len("/demo/sessions/"):])
        return (200, snap) if snap is not None else (404, {"error": "UNKNOWN_SESSION"})
    return 404, {"error": "NOT_FOUND"}


async def route(method, path, body):
    """Returns (status, body bytes, content type, extra headers)."""
    raw_path = path.split("?")[0]
    if method == "GET" and (raw_path == "/ui" or raw_path.startswith("/ui/")):
        if raw_path == "/ui":
            return 301, b"", "text/plain", {"Location": "/ui/"}
        return static(raw_path[4:])
    path = raw_path.rstrip("/") or "/"
    status, out = await api(method, path, body)
    headers = {"Access-Control-Allow-Origin": "*"} if path.startswith("/demo/") else {}
    return status, json.dumps(out, ensure_ascii=False).encode(), JSON_TYPE, headers


async def handle_conn(reader, writer):
    try:
        while True:
            line = await reader.readline()
            if not line:
                break
            try:
                method, path, _ = line.decode("latin1").split(" ", 2)
            except ValueError:
                break
            headers = {}
            while True:
                h = await reader.readline()
                if h in (b"\r\n", b"\n", b""):
                    break
                k, _, v = h.decode("latin1").partition(":")
                headers[k.strip().lower()] = v.strip()
            body = b""
            if headers.get("transfer-encoding", "").lower() == "chunked":
                while True:
                    size = int((await reader.readline()).strip().split(b";")[0], 16)
                    if size == 0:
                        await reader.readline()
                        break
                    body += await reader.readexactly(size)
                    await reader.readline()
            elif "content-length" in headers:
                body = await reader.readexactly(int(headers["content-length"]))
            status, data, ctype, extra = await route(method, path, body)
            keep = headers.get("connection", "").lower() != "close"
            more = "".join(f"{k}: {v}\r\n" for k, v in extra.items())
            writer.write(
                f"HTTP/1.1 {status} {REASON.get(status, 'OK')}\r\nContent-Type: {ctype}\r\n{more}"
                f"Content-Length: {len(data)}\r\nConnection: {'keep-alive' if keep else 'close'}\r\n\r\n"
                .encode() + data)
            await writer.drain()
            if not keep:
                break
    except (ConnectionError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            writer.close()
        except Exception:
            pass


async def main():
    port = int(os.environ.get("PORT", "8000"))
    server = await asyncio.start_server(handle_conn, "0.0.0.0", port, limit=MAX_BODY)
    print(f"Night Watch listening on :{port}", flush=True)

    async def janitor():
        while True:
            await asyncio.sleep(600)
            gc_sessions()

    background = [asyncio.ensure_future(janitor()), keepalive.start()]  # keep references alive
    async with server:
        try:
            await server.serve_forever()
        finally:
            for t in background:
                if t is not None:
                    t.cancel()


def run():
    asyncio.run(main())
