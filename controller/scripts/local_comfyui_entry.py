"""Reuse and prefetch eligible fingerprinted ComfyUI modules on Windows loopback."""
import asyncio
from concurrent.futures import ThreadPoolExecutor
import os
from pathlib import Path
import sqlite3
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from dataclasses import dataclass
import hashlib
from html.parser import HTMLParser
import re
from queue import Empty, Queue
from threading import Thread
import time

from aiohttp import ClientError, ClientSession, ClientTimeout, DummyCookieJar, WSMsgType, web
from multidict import CIMultiDict
from yarl import URL

if __package__:
    from .h3_asset_store import AssetStore
else:
    from h3_asset_store import AssetStore


LOOPBACK = "127.0.0.1"
TYPES = {"js": ("text/javascript", "application/javascript", "application/x-javascript"),
         "css": ("text/css",), "woff2": ("font/woff2",), "woff": ("font/woff",)}
MODULE_NAME = r"[A-Za-z0-9_.-]+-[A-Za-z0-9_-]{8,32}\.(?:js|css|woff2?)"
MODULE_PATH = re.compile(r"/assets/" + MODULE_NAME)
MODULE_REFERENCE = re.compile(rb"""["'](?:\./|/assets/)(""" + MODULE_NAME.encode() + rb""")["']""")
CSS_REFERENCE = re.compile(rb"""url\(\s*["']?(?:(?:\./|/assets/))?(""" + MODULE_NAME.encode() + rb""")["']?\s*\)""")
HOP_HEADERS = frozenset(("connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
                         "te", "trailer", "transfer-encoding", "upgrade"))
USER_HEADERS = frozenset(("authorization", "cookie", "comfy-user", "proxy-authorization"))
CACHE_HEADERS = USER_HEADERS.union(("range", "if-match", "if-modified-since",
                           "if-none-match", "if-range", "if-unmodified-since", "cache-control", "pragma"))
MODULE_LIMIT = 4 * 1024 * 1024
CACHE_BYTES = 64 * 1024 * 1024
CACHE_ITEMS = 512
PREFETCH_PARALLEL = 24


class ModuleLinks(HTMLParser):
    def __init__(self):
        super().__init__()
        self.paths = []

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        path = attrs.get("src") if tag == "script" and attrs.get("type") == "module" else None
        if tag == "link" and attrs.get("rel") in ("modulepreload", "stylesheet", "preload"):
            path = attrs.get("href")
        if path:
            if path.startswith("./"):
                path = path[1:]
            if MODULE_PATH.fullmatch(path):
                self.paths.append(path)


@dataclass(frozen=True)
class CachedModule:
    body: bytes
    headers: CIMultiDict
    digest: bytes
    expires: float


def filtered_headers(headers, extra=()):
    drop = HOP_HEADERS.union(extra)
    for connection in headers.getall("Connection", ()):
        drop = drop.union(name.strip().lower() for name in connection.split(","))
    return CIMultiDict((key, value) for key, value in headers.items() if key.lower() not in drop)


def is_anonymous_module_request(req):
    return (req.method == "GET" and not req.can_read_body and MODULE_PATH.fullmatch(req.raw_path)
            and "identity;q=0" not in req.headers.get("Accept-Encoding", "").lower().replace(" ", "")
            and not any(header in req.headers for header in CACHE_HEADERS))


def cache_lifetime(headers):
    directives = {}
    for value in headers.getall("Cache-Control", ()):
        for part in value.lower().split(","):
            name, _, value = part.strip().partition("=")
            directives[name] = value.strip('"')
    vary = {name.strip().lower() for value in headers.getall("Vary", ()) for name in value.split(",")}
    if ({"private", "no-cache", "no-store", "must-revalidate"} & directives.keys()
            or vary - {"accept-encoding"} or "Set-Cookie" in headers
            or "WWW-Authenticate" in headers or "Expires" in headers or "Content-Range" in headers):
        return 0
    if not ("ETag" in headers or "immutable" in directives or "public" in directives):
        return 0
    try:
        age = max(0, int(headers.get("Age", "0")))
        return max(0, min(1800, int(directives.get("max-age", "1800")) - age))
    except ValueError:
        return 0


class LocalEntry:
    def __init__(self, upstream_port, *, preload=True, cache_dir=None):
        if not 1024 <= upstream_port <= 65535:
            raise ValueError("Expected a high loopback upstream port")
        self.upstream = f"http://{LOOPBACK}:{upstream_port}"
        self.preload = preload
        self.disk = AssetStore(cache_dir) if cache_dir else None
        self.disk_failed = False
        self.build = None
        self.frontend = ()
        self.generation = 0
        self.cache = OrderedDict()
        self.cache_size = 0
        self.pending = {}
        self.known_modules = set()
        self.limit = asyncio.Semaphore(PREFETCH_PARALLEL)

    @property
    def app(self):
        app = web.Application()
        app.cleanup_ctx.append(self.connection_pool)
        app.router.add_route("*", "/{tail:.*}", self.handle)
        return app

    async def connection_pool(self, _):
        async with ClientSession(
            timeout=ClientTimeout(total=None, sock_connect=8),
            trust_env=False, auto_decompress=False, cookie_jar=DummyCookieJar(),
            skip_auto_headers={"Accept-Encoding", "User-Agent"},
        ) as self.client:
            if self.disk:
                self.io = ThreadPoolExecutor(max_workers=1)
                await self.disk_call("open")
            try:
                yield
            finally:
                pending = tuple(self.pending.values())
                for task in pending:
                    task.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                if self.disk:
                    await asyncio.get_running_loop().run_in_executor(self.io, self.disk.close)
                    self.io.shutdown()

    def observe_frontend(self, body, authority):
        parser = ModuleLinks()
        parser.feed(body.decode("utf-8", errors="replace"))
        frontend = tuple(parser.paths)
        build = hashlib.sha256(body).hexdigest()
        if build != self.build:
            self.build = build
            self.frontend = frontend
            self.generation += 1
            self.cache.clear()
            self.cache_size = 0
            self.known_modules = set(frontend)
        if self.preload:
            for path in frontend:
                self.queue_module(path, authority)

    def queue_module(self, path, authority):
        key = (self.generation, path)
        pending = self.pending.get(key)
        if pending is None and path not in self.cache and len(self.pending) < CACHE_ITEMS:
            pending = asyncio.create_task(self.fetch_module(path, authority, self.generation))
            self.pending[key] = pending
            pending.add_done_callback(lambda _: self.pending.pop(key, None))
        return pending

    async def disk_call(self, method, *args):
        if self.disk is None or self.disk_failed:
            return None
        try:
            return await asyncio.get_running_loop().run_in_executor(
                self.io, getattr(self.disk, method), *args)
        except (OSError, sqlite3.Error, ValueError, TypeError, OverflowError):
            self.disk_failed = True
            return None

    async def fetch_module(self, path, authority, generation):
        build = self.build
        hit = await self.disk_call("get", build, path, MODULE_LIMIT)
        if hit is not None:
            body, mime, ttl = hit
        else:
            try:
                async with self.limit, self.client.get(
                    self.upstream + path, headers={"Host": authority, "Accept-Encoding": "gzip"},
                    allow_redirects=False, timeout=ClientTimeout(total=30, sock_connect=8),
                ) as upstream:
                    ttl = cache_lifetime(upstream.headers)
                    mime = upstream.content_type
                    encoding = upstream.headers.get("Content-Encoding", "identity").lower()
                    if (upstream.status != 200 or not ttl or encoding not in ("identity", "gzip")
                            or (upstream.content_length or 0) > MODULE_LIMIT
                            or mime not in TYPES[path.rsplit(".", 1)[1]]):
                        return None
                    wire = bytearray()
                    async for chunk in upstream.content.iter_chunked(65536):
                        wire.extend(chunk)
                        if len(wire) > MODULE_LIMIT:
                            return None
                    if encoding == "gzip":
                        decoder = zlib.decompressobj(31)
                        body = decoder.decompress(wire, MODULE_LIMIT + 1)
                        if not decoder.eof or decoder.unused_data or len(body) > MODULE_LIMIT:
                            return None
                    else:
                        body = bytes(wire)
            except (ClientError, OSError, TimeoutError, zlib.error):
                return None
        if generation != self.generation or mime not in TYPES[path.rsplit(".", 1)[1]]:
            return None
        headers = CIMultiDict({"Content-Type": mime, "Cache-Control": f"max-age={int(ttl)}"})
        size = len(body)
        result = CachedModule(body, headers, hashlib.sha256(body).digest(), time.monotonic() + ttl)
        while self.cache and (len(self.cache) >= CACHE_ITEMS or self.cache_size + size > CACHE_BYTES):
            _, evicted = self.cache.popitem(last=False)
            self.cache_size -= len(evicted.body)
        self.cache[path] = result
        self.cache_size += size
        refs = CSS_REFERENCE if path.endswith(".css") else MODULE_REFERENCE
        for child in refs.findall(body) if path.endswith((".css", ".js")) else ():
            child_path = "/assets/" + child.decode("ascii")
            if child_path not in self.known_modules and len(self.known_modules) < CACHE_ITEMS:
                self.known_modules.add(child_path)
                if self.preload:
                    self.queue_module(child_path, authority)
        if hit is None:
            await self.disk_call("put", build, path, mime, ttl, body)
        return result if generation == self.generation else None

    async def serve_module(self, req):
        path = req.raw_path
        cached = self.cache.get(path)
        if cached is not None:
            if cached.expires > time.monotonic() and hashlib.sha256(cached.body).digest() == cached.digest:
                self.cache.move_to_end(path)
            else:
                self.cache_size -= len(self.cache.pop(path).body)
                cached = None
        if cached is None:
            pending = self.queue_module(path, req.host)
            if pending is not None:
                cached = await asyncio.shield(pending)
        if cached is not None:
            remaining = max(0, int(cached.expires - time.monotonic()))
            return web.Response(body=cached.body, headers={**cached.headers, "Cache-Control": f"max-age={remaining}"})
        return await self.forward_http(req)

    async def handle(self, req):
        # Bind loopback and require the literal loopback authority even on Host overrides.
        address = req.transport.get_extra_info("sockname")
        if req.host != f"{LOOPBACK}:{address[1]}" or not req.raw_path.startswith("/"):
            return web.Response(status=400)
        try:
            if req.headers.get("Upgrade", "").lower() == "websocket":
                return await self.forward_websocket(req)
            if req.raw_path in self.known_modules and is_anonymous_module_request(req):
                return await self.serve_module(req)
            return await self.forward_http(req)
        except (ClientError, OSError, TimeoutError):
            return web.Response(status=502, text="ComfyUI loopback upstream is unavailable.")

    async def forward_http(self, req):
        inspect = req.method == "GET" and req.raw_path == "/" and not any(h in req.headers for h in USER_HEADERS)
        headers = filtered_headers(req.headers)
        if inspect:
            # Keep HTML out of the cache. The response identifies the current entry module.
            headers["Accept-Encoding"] = "identity"
        source = URL(self.upstream + req.raw_path, encoded=True)
        async with self.client.request(req.method, source, headers=headers, allow_redirects=False,
                                       data=req.content if req.can_read_body else None) as upstream:
            response_headers = filtered_headers(upstream.headers)
            if (inspect and upstream.status == 200 and upstream.content_type == "text/html"
                    and upstream.headers.get("Content-Encoding", "identity") == "identity"
                    and "Set-Cookie" not in upstream.headers
                    and upstream.content_length is not None and upstream.content_length <= MODULE_LIMIT):
                body = await upstream.read()
                self.observe_frontend(body, req.host)
                return web.Response(body=body, status=upstream.status, headers=response_headers)
            if req.method == "GET" and req.path == "/":
                self.observe_frontend(b"", req.host)
            result = web.StreamResponse(status=upstream.status, headers=response_headers)
            await result.prepare(req)
            async for chunk in upstream.content.iter_any():
                await result.write(chunk)
            return result

    async def forward_websocket(self, req):
        extra = [name.lower() for name in req.headers if name.lower().startswith("sec-websocket-")]
        protocols = tuple(protocol.strip() for protocol in req.headers.get("Sec-WebSocket-Protocol", "").split(",")
                          if protocol.strip())
        destination = URL(self.upstream + req.raw_path, encoded=True)
        async with self.client.ws_connect(destination, headers=filtered_headers(req.headers, extra),
                                          protocols=protocols, max_msg_size=0) as upstream:
            accepted = (upstream.protocol,) if upstream.protocol else ()
            downstream = web.WebSocketResponse(protocols=accepted, max_msg_size=0)
            await downstream.prepare(req)

            async def relay(source, target):
                async for message in source:
                    if message.type == WSMsgType.TEXT:
                        await target.send_str(message.data)
                    elif message.type == WSMsgType.BINARY:
                        await target.send_bytes(message.data)

            pumps = [asyncio.create_task(relay(source, target))
                     for source, target in ((upstream, downstream), (downstream, upstream))]
            try:
                await asyncio.wait(pumps, return_when=asyncio.FIRST_COMPLETED)
            finally:
                for pump in pumps:
                    pump.cancel()
                await asyncio.gather(*pumps, return_exceptions=True)
                await downstream.close()
            return downstream


@contextmanager
def managed_entry(public_port, upstream_port):
    """Run a loopback listener inside the SSH bridge process for its lifetime."""
    if public_port == upstream_port or not 1024 <= public_port <= 65535:
        raise ValueError("Expected distinct high loopback ports")
    startup = Queue(maxsize=1)

    def worker():
        async def listen():
            root = Path(__file__).resolve().parents[1]
            cache = root / ".h3-frontend-cache" if root.drive.upper() == "D:" else None
            if os.getenv("H3_DISABLE_ASSET_CACHE") == "1":
                cache = None
            entry = LocalEntry(upstream_port, preload=os.getenv("H3_DISABLE_PREFETCH") != "1", cache_dir=cache)
            runner = web.AppRunner(entry.app, access_log=None, shutdown_timeout=2)
            shutdown = asyncio.Event()
            try:
                await runner.setup()
                await web.TCPSite(runner, LOOPBACK, public_port).start()
            except (OSError, ValueError) as exc:
                startup.put(exc)
            else:
                startup.put((asyncio.get_running_loop(), shutdown))
                await shutdown.wait()
            finally:
                await runner.cleanup()

        asyncio.run(listen())

    thread = Thread(target=worker, name="ComfyUI loopback", daemon=True)
    thread.start()
    try:
        result = startup.get(timeout=5)
    except Empty:
        raise OSError("ComfyUI loopback listener did not start") from None
    if isinstance(result, Exception):
        thread.join(timeout=5)
        raise result
    loop, shutdown = result
    try:
        yield
    finally:
        loop.call_soon_threadsafe(shutdown.set)
        thread.join(timeout=5)
