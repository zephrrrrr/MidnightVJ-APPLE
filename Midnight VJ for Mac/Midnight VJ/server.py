#!/usr/bin/env python3
"""Midnight VJ for Mac: serves this folder on http://localhost, opens it in Chrome, and sends the picture out as
Syphon and NDI. Started by "Start Midnight VJ.command". Does the same job as server.ps1 + videoout.cs on Windows.
Only the Python standard library is needed; Syphon needs the syphon-python package (the launcher offers to add it)."""
import argparse, base64, ctypes as C, glob, hashlib, json, os, queue, shutil, socket, struct, subprocess, sys, threading, time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, unquote, urlsplit

ROOT = os.path.realpath(os.path.dirname(os.path.abspath(__file__)))
NAME = 'Midnight VJ'
MAC = sys.platform == 'darwin'
try:
    import numpy
except Exception:
    numpy = None

# ---------------------------------------------------------------- the app's files, and saving profiles / mapping
TYPES = {'.html': 'text/html; charset=utf-8', '.js': 'text/javascript', '.css': 'text/css', '.png': 'image/png', '.jpg': 'image/jpeg',
         '.svg': 'image/svg+xml', '.json': 'application/json', '.woff2': 'font/woff2'}


class App(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'

    def log_message(self, *a):
        pass

    def answer(self, code, body=b'', kind=None):
        self.send_response(code)
        if kind:
            self.send_header('Content-Type', kind)
        self.send_header('Cache-Control', 'no-cache')
        if code != 204:
            self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        if self.command != 'HEAD':
            self.wfile.write(body)

    def do_GET(self):
        rel = unquote(urlsplit(self.path).path).lstrip('/') or 'index.html'
        full = os.path.realpath(os.path.join(ROOT, rel))
        if not full.startswith(ROOT + os.sep) or not os.path.isfile(full):
            return self.answer(404)
        with open(full, 'rb') as f:
            self.answer(200, f.read(), TYPES.get(os.path.splitext(full)[1].lower(), 'application/octet-stream'))

    do_HEAD = do_GET

    def do_PUT(self):
        """Only these two files can be written, as valid JSON under 1 MB, with the app's own header (blocks other websites)."""
        rel, size = self.path.lstrip('/'), int(self.headers.get('Content-Length') or 0)
        if rel not in ('profiles.json', 'mapping.json') or self.headers.get('X-MidnightVJ') != '1' or not 0 < size < 1 << 20:
            self.close_connection = True
            return self.answer(400)
        body = self.rfile.read(size)
        try:
            json.loads(body.decode('utf-8'))
        except ValueError:
            return self.answer(400)
        dest = os.path.join(ROOT, rel)
        if os.path.exists(dest):
            shutil.copyfile(dest, dest + '.bak')
        with open(dest + '.tmp', 'wb') as f:
            f.write(body)
        os.replace(dest + '.tmp', dest)
        self.answer(204)


# ---------------------------------------------------------------- Syphon (Mac)
class Syphon:
    """The source is created on the main thread, which also keeps answering other apps that look for sources."""
    available, open, error = False, False, ''

    def __init__(self):
        self.server = self.texture = None
        self.size = None
        self.retry = 0
        try:
            import objc, Metal
            from Foundation import NSDate, NSRunLoop
            from syphon import SyphonMetalServer
            self.objc, self.metal, self.make, self.loop, self.date = objc, Metal, SyphonMetalServer, NSRunLoop, NSDate
            self.available = True
        except Exception as e:
            self.error = 'Syphon isn’t set up yet. Close Midnight VJ, start it again and answer Y when it offers to set up Syphon.'
            if not isinstance(e, ImportError):
                self.error = 'Syphon could not start: %s' % e

    def send(self, data, w, h, flip):
        if not self.available or (self.error and time.monotonic() < self.retry):
            return
        try:
            with self.objc.autorelease_pool():
                if not self.server:
                    self.server = on_main(lambda: self.make(NAME))
                    self.size = None
                M = self.metal
                if self.size != (w, h):
                    d = M.MTLTextureDescriptor.texture2DDescriptorWithPixelFormat_width_height_mipmapped_(M.MTLPixelFormatBGRA8Unorm, w, h, False)
                    self.texture = self.server.device.newTextureWithDescriptor_(d)
                    self.size = (w, h)
                self.texture.replaceRegion_mipmapLevel_withBytes_bytesPerRow_(M.MTLRegionMake2D(0, 0, w, h), 0, memoryview(data), w * 4)
                self.server.publish_frame_texture(self.texture, is_flipped=not flip)    # Syphon keeps pictures bottom row first
            self.open, self.error = True, ''
        except Exception as e:
            self.close()
            self.error, self.retry = 'Syphon: %s' % e, time.monotonic() + 3

    def close(self):
        s, self.server, self.texture, self.open, self.error = self.server, None, None, False, '' if self.available else self.error
        if s:
            try:
                s.stop()
            except Exception:
                pass

    def pump(self):
        with self.objc.autorelease_pool():
            self.loop.currentRunLoop().runUntilDate_(self.date.dateWithTimeIntervalSinceNow_(.02))


# ---------------------------------------------------------------- NDI (uses the NDI runtime that is already on this computer)
class NdiCreate(C.Structure):
    _fields_ = [('name', C.c_char_p), ('groups', C.c_char_p), ('clock_video', C.c_bool), ('clock_audio', C.c_bool)]


class NdiVideo(C.Structure):
    _fields_ = [('w', C.c_int), ('h', C.c_int), ('fourcc', C.c_uint32), ('rate_n', C.c_int), ('rate_d', C.c_int), ('aspect', C.c_float), ('format', C.c_int),
                ('timecode', C.c_int64), ('data', C.c_void_p), ('stride', C.c_int), ('meta', C.c_char_p), ('stamp', C.c_int64)]


class Ndi:
    open, error = False, ''

    def __init__(self):
        self.lib = self.sender = self.held = None
        self.checked = -9

    @property
    def available(self):
        if self.lib:
            return True
        if time.monotonic() - self.checked < 5:
            return False
        self.checked = time.monotonic()
        if MAC:
            names = ['/usr/local/lib/libndi.dylib', '/opt/homebrew/lib/libndi.dylib', '/Library/NDI SDK for Apple/lib/macOS/libndi.dylib']
            for v in ('NDI_RUNTIME_DIR_V6', 'NDI_RUNTIME_DIR_V5'):
                if os.environ.get(v):
                    names.insert(0, os.path.join(os.environ[v], 'libndi.dylib'))
            for d in ('/Applications/*.app', '/Applications/*/*.app'):
                names += sorted(glob.glob(d + '/Contents/Frameworks/libndi*.dylib'))
        else:
            names = [os.path.join(d, 'Processing.NDI.Lib.x64.dll') for d in (os.environ.get('NDI_RUNTIME_DIR_V6', ''), r'C:\Program Files\Resolume Arena')]
        for n in names:
            if not os.path.isfile(n):
                continue
            try:
                lib = C.CDLL(n)
                lib.NDIlib_initialize.restype = C.c_bool
                lib.NDIlib_send_create.restype, lib.NDIlib_send_create.argtypes = C.c_void_p, [C.POINTER(NdiCreate)]
                lib.NDIlib_send_destroy.argtypes = [C.c_void_p]
                lib.NDIlib_send_send_video_async_v2.argtypes = [C.c_void_p, C.POINTER(NdiVideo)]
                lib.NDIlib_send_get_no_connections.argtypes = [C.c_void_p, C.c_uint32]
                if lib.NDIlib_initialize():
                    self.lib = lib
                    return True
            except (OSError, AttributeError) as e:      # for example a library for the other kind of processor
                self.error = 'NDI could not start: %s' % e
        return False

    def send(self, data, w, h):
        if not self.available:
            return
        if not self.open:
            self.sender = self.lib.NDIlib_send_create(C.byref(NdiCreate(NAME.encode(), None, False, False)))
            if not self.sender:
                self.error = 'NDI could not create the source'
                return
            self.open, self.error = True, ''
        v = NdiVideo(w, h, 0x58524742, 60000, 1000, w / h, 1, 0x7fffffffffffffff, C.addressof(C.c_char.from_buffer(data)), w * 4, None, 0)
        self.lib.NDIlib_send_send_video_async_v2(self.sender, C.byref(v))
        self.held = data                                # NDI reads this picture in the background until the next one is sent

    @property
    def viewers(self):
        return self.lib.NDIlib_send_get_no_connections(self.sender, 0) if self.open else 0

    def close(self):
        if self.open:
            self.lib.NDIlib_send_destroy(self.sender)
        self.open, self.sender, self.held = False, None, None


# ---------------------------------------------------------------- video out: the app sends its finished pictures here
class Out:
    def __init__(self):
        self.gate, self.syphon, self.ndi = threading.RLock(), Syphon(), Ndi()
        self.want = {'syphon': False, 'ndi': False, 'flip': False}
        self.n = self.last = 0
        self.size, self.times = (0, 0), []

    def show(self, data, w, h, n):
        with self.gate:
            if n < self.n and self.n - n < 50000:       # an older picture overtaken on the way
                return
            self.n, self.last, self.size = n, time.monotonic(), (w, h)
            self.times = [t for t in self.times if self.last - t < 1] + [self.last]
            if self.want['syphon']:
                self.syphon.send(data, w, h, self.want['flip'])
            if self.want['ndi']:
                self.ndi.send(data, w, h)

    def set(self, q):
        with self.gate:
            for k in self.want:
                self.want[k] = q.get(k, ['0'])[0] == '1'
            for k in ('syphon', 'ndi'):
                if not self.want[k]:
                    getattr(self, k).close()

    def close(self):
        with self.gate:
            self.syphon.close()
            self.ndi.close()

    def tidy(self):                                     # no pictures for 15 s: take the sources away instead of showing a frozen one
        while True:
            time.sleep(1)
            if time.monotonic() - self.last > 15:
                self.close()

    def status(self):
        with self.gate:
            live, one = time.monotonic() - self.last < 2, lambda o, k, v: {'available': o.available, 'on': self.want[k], 'open': o.open, 'viewers': v, 'error': o.error}
            return {'platform': 'mac', 'fps': len(self.times) if live else 0, 'w': self.size[0], 'h': self.size[1],
                    'syphon': one(self.syphon, 'syphon', -1), 'ndi': one(self.ndi, 'ndi', self.ndi.viewers)}


def fill(s, view):
    while len(view):
        n = s.recv_into(view)
        if not n:
            raise ConnectionError
        view = view[n:]


def unmask(data, at, n, mask):
    """WebSocket masking, undone in place."""
    if numpy is not None and n >= 8:
        a = numpy.frombuffer(data, numpy.uint8, n, at)
        whole = n & ~7
        a[:whole].view(numpy.uint64)[:] ^= numpy.uint64(int.from_bytes(mask * 2, sys.byteorder))
        for i in range(whole, n):
            a[i] ^= mask[i & 3]
    elif n:
        view, block = memoryview(data)[at:at + n], 16384         # plain Python is fastest in small blocks
        key = int.from_bytes(mask * (block // 4), 'little')
        for i in range(0, n, block):
            part = view[i:i + block]
            m = len(part)
            part[:] = (int.from_bytes(part, 'little') ^ (key if m == block else key & ((1 << 8 * m) - 1))).to_bytes(m, 'little')


class Video(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    out, origins = None, ()

    def log_message(self, *a):
        pass

    def answer(self, code, obj=None):
        body = json.dumps(obj).encode() if obj is not None else b''
        self.send_response(code)
        if self.allowed():
            self.send_header('Access-Control-Allow-Origin', self.headers['Origin'])
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def allowed(self):
        return self.headers.get('Origin') in self.origins            # only the app itself, not other websites

    def do_POST(self):
        u = urlsplit(self.path)
        if not self.allowed() or u.path != '/set' or int(self.headers.get('Content-Length') or 0):
            self.close_connection = True
            return self.answer(403)
        self.out.set(parse_qs(u.query))
        self.answer(200, self.out.status())

    def do_GET(self):
        if not self.allowed():
            return self.answer(403)
        if self.path == '/status':
            return self.answer(200, self.out.status())
        key = self.headers.get('Sec-WebSocket-Key')
        if self.path != '/frames' or not key:
            return self.answer(404)
        self.close_connection = True
        token = base64.b64encode(hashlib.sha1((key + '258EAFA5-E914-47DA-95CA-C5AB0DC85B11').encode()).digest()).decode()
        self.wfile.write(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\nSec-WebSocket-Accept: %s\r\n\r\n' % token).encode())
        self.wfile.flush()
        try:
            self.pictures(self.connection)
        except (OSError, ValueError):
            pass

    def pictures(self, s):
        """For each picture: a text message "n,w,h", then the pixels (BGRA, top row first); answered with one byte."""
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        head, info, data, pos, kind, pool = bytearray(14), bytearray(64), None, 0, 0, []
        n = w = h = 0
        while True:
            fill(s, memoryview(head)[:2])
            fin, op, size = head[0] & 128, head[0] & 15, head[1] & 127
            if not head[1] & 128:
                return
            if size == 126:
                fill(s, memoryview(head)[2:4])
                size = struct.unpack_from('>H', head, 2)[0]
            elif size == 127:
                fill(s, memoryview(head)[2:10])
                size = struct.unpack_from('>Q', head, 2)[0]
            fill(s, memoryview(head)[10:14])
            mask = bytes(head[10:14])
            if op == 8:
                return
            if op > 8:
                if size > 125:
                    return
                fill(s, memoryview(bytearray(size)))
                continue
            if op:
                kind, pos = op, 0
            to = info if kind == 1 else data
            if to is None or size > len(to) - pos:
                return
            fill(s, memoryview(to)[pos:pos + size])
            unmask(to, pos, size, mask)
            pos += size
            if not fin:
                continue
            if kind == 1:
                n, w, h = (int(x) for x in info[:pos].decode('ascii').split(','))
                if not (16 <= w <= 4096 and 16 <= h <= 4096):
                    return
                if pool and len(pool[0]) != w * h * 4:
                    pool = []
                data = pool.pop(0) if len(pool) > 2 else bytearray(w * h * 4)      # three in turn: NDI may still be reading the previous one
            else:
                if pos != len(data):
                    return
                self.out.show(data, w, h, n)
                pool.append(data)
                data = None
                s.sendall(b'\x82\x01\x01')


# ---------------------------------------------------------------- start
jobs = queue.Queue()


def on_main(fn):
    """Run fn on the main thread and return its result."""
    done, box = threading.Event(), {}

    def job():
        try:
            box['v'] = fn()
        except Exception as e:
            box['e'] = e
        done.set()
    jobs.put(job)
    if not done.wait(5):
        raise RuntimeError('no answer from the main thread')
    if 'e' in box:
        raise box['e']
    return box['v']


def browser(url):
    """Chrome or another Chromium browser: Safari has no MIDI, so the APC40 can't work there."""
    if not MAC:
        return
    folder = os.path.expanduser('~/Library/Application Support/MidnightVJ/browser-profile')
    flags = ['--app=' + url, '--user-data-dir=' + folder, '--autoplay-policy=no-user-gesture-required', '--disable-background-timer-throttling',
             '--disable-renderer-backgrounding', '--disable-backgrounding-occluded-windows', '--start-maximized', '--no-first-run']
    for app in ('Google Chrome', 'Microsoft Edge', 'Brave Browser', 'Chromium'):
        for d in ('/Applications', os.path.expanduser('~/Applications')):
            if os.path.isdir('%s/%s.app' % (d, app)):
                subprocess.Popen(['open', '-na', '%s/%s.app' % (d, app), '--args'] + flags)
                return
    print('  Google Chrome was not found. Install it from google.com/chrome: Safari can\'t talk to the APC40.')
    subprocess.Popen(['open', url])


def serve(cls, port):
    s = ThreadingHTTPServer(('127.0.0.1', port), cls)
    s.daemon_threads = True
    threading.Thread(target=s.serve_forever, daemon=True).start()


def main():
    a = argparse.ArgumentParser()
    a.add_argument('--port', type=int, default=8777)
    a.add_argument('--no-browser', action='store_true')
    a = a.parse_args()
    url = 'http://localhost:%d/' % a.port
    try:
        serve(App, a.port)
    except OSError:
        print('  Port %d is already in use (Midnight VJ may already be running). Opening the browser anyway.' % a.port)
        if not a.no_browser:
            browser(url)
        return
    out = Video.out = Out()
    Video.origins = ('http://localhost:%d' % a.port, 'http://127.0.0.1:%d' % a.port)
    try:
        serve(Video, a.port + 1)
        threading.Thread(target=out.tidy, daemon=True).start()
    except OSError as e:
        print('  Video out is not available: %s' % e)
    print('\n  MIDNIGHT VJ is running at %s\n  Keep this window open while you play. Close it to stop.\n' % url, flush=True)
    if not a.no_browser:
        browser(url)
    try:
        while True:
            if out.syphon.server:
                out.syphon.pump()
            time.sleep(.02)
            while not jobs.empty():
                jobs.get()()
    except KeyboardInterrupt:
        pass
    finally:
        out.close()


if __name__ == '__main__':
    main()
