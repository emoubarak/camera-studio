#!/usr/bin/python3
"""Camera: the page (web/) and one WebSocket per page. Binary messages are preview pictures, text ones are JSON.
The web side lives in its own thread; every command is posted to the GLib loop that owns the state."""
import asyncio, json, os, pathlib, signal, sys, threading, traceback
R = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(R))
import settings
settings.apply()                                                # config.toml, before anything reads the environment
from aiohttp import WSMsgType, web
from gi.repository import GLib, GLibUnix
from core import Core
from util import post
PORT = int(os.environ.get("CAMERA_PORT", 8728))
ORIGINS = set(os.environ.get("CAMERA_ORIGINS", "").split()) | {f"http://127.0.0.1:{PORT}", f"http://localhost:{PORT}"}
FRAMES = os.environ.get("CAMERA_FRAMES", "")
COMMANDS = set("set pick turn swap set_gain set_camdelay set_lat unmute toggle_film film measure calibrate press toggle_play undo clear delete restore mute "
               "mute_n vol metro save load play_take show_take show_dir show_loops trash_take mark pause".split())
TYPES = {".html": "text/html", ".js": "text/javascript", ".css": "text/css", ".svg": "image/svg+xml", ".png": "image/png",
         ".woff2": "font/woff2", ".webmanifest": "application/manifest+json"}
HEADERS = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Content-Security-Policy":
           f"default-src 'none'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' blob: data:; media-src 'self'; font-src 'self'; connect-src 'self'; "
           f"manifest-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'self' {FRAMES}"}
pages, aio, core, last = {}, None, None, [None]


class Page:
    def __init__(self, ws):
        self.ws, self.look, self.pic, self.texts, self.new, self.ev = ws, False, None, [], {}, asyncio.Event()

    async def writer(self):
        """One sender per page. A slow page skips pictures and states, never a message, and only ever holds the newest."""
        while True:
            await self.ev.wait(); self.ev.clear()
            while self.texts:
                await self.ws.send_str(self.texts.pop(0))
            while self.new:
                await self.ws.send_str(self.new.pop(next(iter(self.new))))
            p, self.pic = self.pic, None
            if p and self.look:
                await self.ws.send_bytes(p)


def picture(b):                                                 # GStreamer thread
    def put():
        for p in pages.values():
            if p.look:
                p.pic = b; p.ev.set()
    aio.call_soon_threadsafe(put)


def send(obj):                                                  # any thread
    t = json.dumps(obj, separators=(",", ":"))
    def put():
        for p in pages.values():
            if p.look or "toast" in obj:
                if "toast" in obj:
                    p.texts = p.texts[-50:] + [t]
                else:
                    p.new[next(iter(obj))] = t
                p.ev.set()
    aio.call_soon_threadsafe(put)


def state(force=False):                                         # GLib thread
    s = core.snapshot()
    t = json.dumps(s, separators=(",", ":"))
    if force or t != last[0]:
        last[0] = t
        send(dict(s=s))


def looks():
    n = sum(p.look for p in pages.values())
    post(lambda: (core.view(n), n and state(True)))


async def socket(req):
    if req.headers.get("Origin") not in ORIGINS:
        raise web.HTTPForbidden(text="origin")
    ws = web.WebSocketResponse(heartbeat=10, max_msg_size=65536, compress=False)
    await ws.prepare(req)
    p = pages[id(ws)] = Page(ws)
    w = asyncio.create_task(p.writer())
    try:
        async for m in ws:
            if m.type != WSMsgType.TEXT:
                continue
            try:
                name, *args = json.loads(m.data)
            except (ValueError, TypeError, RecursionError):
                continue
            if not isinstance(name, str):
                continue
            if name == "look":
                p.look = bool(args and args[0]); looks()
            elif name == "ping":
                p.texts.append(json.dumps(dict(pong=args[:1]))); p.ev.set()
            elif name in COMMANDS:
                post(command, name, args)
    finally:
        w.cancel(); pages.pop(id(ws), None); looks()
    return ws


def command(name, args):
    try:
        getattr(core, name)(*args)
    except (TypeError, ValueError) as e:
        print("bad command:", name, e, file=sys.stderr, flush=True)
    except Exception as e:
        traceback.print_exc(); core.toast(f"Something went wrong: {e}")
    state()


async def take(req):
    """A take, or one of its tracks, played or downloaded in the page. The token only travels in the WebSocket, which checks
    the page's origin: the same trust as the commands that already delete takes."""
    from core import VIDEO
    name, track = req.match_info["name"], req.match_info.get("track")
    if not core or req.match_info["token"] != core.token or name not in core.takes:
        raise web.HTTPNotFound()
    p = base = pathlib.Path(VIDEO, name)
    if track:
        p = pathlib.Path(VIDEO, p.stem + " tracks", track)
        if track not in ("Microphone.wav", "Microphone 2.wav", "Loops.wav", "markers.txt"):
            raise web.HTTPNotFound()
    if not p.is_file():
        raise web.HTTPNotFound()
    h = {"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
    if "download" in req.query:
        h["Content-Disposition"] = "attachment; filename*=UTF-8''" + __import__("urllib.parse").parse.quote((base.stem + " " + track if track else name))
    return web.FileResponse(p, headers=h)


async def embed(req):
    """The origins the page may talk to when another page frames it (CAMERA_FRAMES, none by default)."""
    return web.json_response({"origins": [o.rstrip("/") for o in FRAMES.split()]}, headers=HEADERS)


async def static(req):
    name = req.match_info["name"] or "index.html"
    f = (R / "web" / name).resolve()
    if not f.is_relative_to(R / "web") or f.suffix not in TYPES or not f.is_file():
        raise web.HTTPNotFound()
    return web.Response(body=f.read_bytes(), headers={**HEADERS, "Content-Type": TYPES[f.suffix] + ("; charset=utf-8" if f.suffix in (".html", ".js", ".css") else "")})


def serve(ready):
    global aio
    aio = asyncio.new_event_loop(); asyncio.set_event_loop(aio)
    app = web.Application()
    app.add_routes([web.get("/healthz", lambda r: health()), web.get("/ws", socket), web.get("/embed.json", embed),
                    web.get("/take/{token}/{name}", take),
                    web.get("/take/{token}/{name}/{track}", take), web.get("/{name:.*}", static)])
    async def up():
        r = web.AppRunner(app, access_log=None, shutdown_timeout=1); await r.setup()
        await web.TCPSite(r, "127.0.0.1", PORT).start()
        ready.set()
    aio.run_until_complete(up()); aio.run_forever()


async def health():
    return web.Response(text="ok")


def main():
    global core
    ready = threading.Event()
    threading.Thread(target=serve, args=(ready,), daemon=True).start()
    if not ready.wait(10):
        sys.exit("port busy")
    core = Core(picture, send)
    loop = GLib.MainLoop()
    GLib.timeout_add(50, lambda: (core.viewers and send(dict(m=core.meter())), True)[1])
    GLib.timeout_add(200, lambda: (core.viewers and state(), True)[1])
    def stop():
        core.close(); loop.quit()
        return False
    for s in (signal.SIGTERM, signal.SIGINT):
        GLibUnix.signal_add(GLib.PRIORITY_HIGH, s, stop)
    print(f"camera on http://127.0.0.1:{PORT}/", flush=True)
    return loop, core


if __name__ == "__main__":
    main()[0].run()
    os._exit(0)
