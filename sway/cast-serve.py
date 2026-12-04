#!/usr/bin/env python3
"""Serve a live fragmented-mp4 stream as one endless http(s) response.

usage: cast-serve.py BIND ALLOWED_IPS CERT KEY FIFO TOKEN

Reads fragmented mp4 (ftyp+moov, then moof+mdat fragments) from FIFO, keeps the
init segment and the last few fragments, and streams init + the newest complete
fragment onwards to each client. The only path served is /TOKEN/live.mp4; every
other path is a 404. Only clients in ALLOWED_IPS (comma separated) are accepted,
before any tls handshake. CERT/KEY of "-" serves plain http. Prints the port on
stdout once listening. Used by cast.sh.
"""
import socket
import ssl
import struct
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

bind, allowed, cert, key, fifo, token = sys.argv[1:7]
allowed = set(allowed.split(","))


class Live:
    """Splits the mp4 stream into an init segment and moof+mdat fragments."""

    def __init__(self):
        self.cond = threading.Condition()
        self.init = b""
        self.frags = []
        self.seq = 0
        self.closed = False

    @staticmethod
    def read_exact(f, n):
        data = b""
        while len(data) < n:
            chunk = f.read(n - len(data))
            if not chunk:
                raise EOFError
            data += chunk
        return data

    def feed(self):
        init = b""
        pending = b""
        try:
            with open(fifo, "rb", buffering=0) as f:
                while True:
                    hdr = self.read_exact(f, 8)
                    size, typ = struct.unpack(">I4s", hdr)
                    if size == 1:
                        ext = self.read_exact(f, 8)
                        hdr += ext
                        size = struct.unpack(">Q", ext)[0]
                        body = self.read_exact(f, size - 16)
                    else:
                        body = self.read_exact(f, size - 8)
                    box = hdr + body
                    if typ in (b"ftyp", b"moov"):
                        init += box
                        with self.cond:
                            self.init = init
                            self.cond.notify_all()
                    elif typ == b"moof":
                        pending = box
                    elif typ == b"mdat":
                        frag, pending = pending + box, b""
                        with self.cond:
                            self.seq += 1
                            self.frags.append((self.seq, frag))
                            del self.frags[:-4]
                            self.cond.notify_all()
        except (EOFError, OSError):
            pass
        with self.cond:
            self.closed = True
            self.cond.notify_all()


live = Live()


class Handler(BaseHTTPRequestHandler):
    timeout = 30
    server_version = "cast"

    def log_message(self, fmt, *args):
        # client address first: cast.sh greps for the device's ip
        sys.stderr.write(
            "%s - - [%s] %s\n"
            % (self.client_address[0], self.log_date_time_string(), fmt % args)
        )

    def cors(self):
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Headers", "*")

    def do_OPTIONS(self):
        self.send_response(204)
        self.cors()
        self.end_headers()

    def do_HEAD(self):
        self.stream(head=True)

    def do_GET(self):
        self.stream(head=False)

    def stream(self, head):
        if self.path.split("?")[0] != f"/{token}/live.mp4":
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", "video/mp4")
        self.send_header("Cache-Control", "no-store")
        self.cors()
        self.send_header("Connection", "close")
        self.end_headers()
        if head:
            return
        self.wfile.flush()
        self.connection.settimeout(10)
        with live.cond:
            live.cond.wait_for(lambda: live.init or live.closed, timeout=30)
            if not live.init:
                return
            init = live.init
            # start at the newest complete fragment (each begins with a keyframe)
            last = live.frags[-1][0] - 1 if live.frags else live.seq
        try:
            self.wfile.write(init)
            while True:
                with live.cond:
                    live.cond.wait_for(
                        lambda: live.closed or (live.frags and live.frags[-1][0] > last),
                        timeout=10,
                    )
                    pending = [(s, b) for s, b in live.frags if s > last]
                    done = live.closed and not pending
                if done:
                    return
                for s, b in pending:
                    self.wfile.write(b)
                    last = s
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, TimeoutError, socket.timeout, ssl.SSLError, OSError):
            return


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def verify_request(self, request, client_address):
        # the device, and this machine (catt probes the url before casting)
        return client_address[0] in allowed


server = Server((bind, 0), Handler)
if cert != "-":
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    ctx.load_cert_chain(cert, key)
    # handshake in the handler thread, not the accept loop, so one stalled
    # client cannot block the server
    server.socket = ctx.wrap_socket(
        server.socket, server_side=True, do_handshake_on_connect=False
    )
threading.Thread(target=live.feed, daemon=True).start()
print(server.server_address[1], flush=True)
server.serve_forever()
