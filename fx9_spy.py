#!/usr/bin/env python3
"""
fx9_spy.py
Relais local entre ton navigateur et UNE camera : la page "Camera Control" de Sony s'affiche
normalement, et ce programme note, decodes en clair, les commandes que la page envoie a la camera.
Il sert a decouvrir la commande exacte d'un bouton (par exemple celui qui quitte l'ECS).

Installation : rien de plus que pour fx9_multicam.py (msgpack suffit).

Utilisation :
  ~/fx9env/bin/python fx9_spy.py 192.168.1.102
  puis ouvre http://127.0.0.1:8090/ dans Safari, identifie-toi comme d'habitude (admin),
  clique sur ce que tu veux observer. Les echanges s'affichent ici et dans fx9_spy_<date>.log.
  Les lignes d'ecriture sont marquees ">>> ECRITURE". Arret : Ctrl+C.

Securite : le relais n'ecoute que sur 127.0.0.1 et ne parle qu'a la camera indiquee.
Il ne modifie aucune commande : il ne fait que les copier.
"""
import base64
import json
import os
import socket
import sys
import threading
import time
from datetime import datetime
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import msgpack

HERE = os.path.dirname(os.path.abspath(__file__))
LOGFILE = os.path.join(HERE, "fx9_spy_%s.log" % datetime.now().strftime("%Y-%m-%d"))
NOISY_KEYS = ("TimeCode", "Audio.Level", "Remain", "AvailableTime")
WRITE_WORDS = ("SetValue", "UpdateValue", "Recorder", "Automatic", "SendKeys", "Execute", "Button")
HOP = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization", "te", "trailers",
       "transfer-encoding", "upgrade", "content-length"}

CAMERA = {"host": "", "port": 80}
LOCK = threading.Lock()


def log(text):
    line = "%s  %s" % (datetime.now().strftime("%H:%M:%S.%f")[:-3], text)
    with LOCK:
        print(line, flush=True)
        with open(LOGFILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")


def short(x, n=600):
    s = json.dumps(x, ensure_ascii=False, default=str)
    return s if len(s) <= n else s[:n] + "...(%d caracteres)" % len(s)


class FrameParser:
    """Relit les trames WebSocket d'un flux (sans le modifier) et rend les messages complets."""

    def __init__(self):
        self.buf = b""
        self.msg = b""
        self.op = None

    def feed(self, data):
        self.buf += data
        out = []
        while True:
            b = self.buf
            if len(b) < 2:
                break
            b0, b1 = b[0], b[1]
            fin, op, masked, ln, idx = b0 & 0x80, b0 & 0x0F, b1 & 0x80, b1 & 0x7F, 2
            if ln == 126:
                if len(b) < 4:
                    break
                ln, idx = int.from_bytes(b[2:4], "big"), 4
            elif ln == 127:
                if len(b) < 10:
                    break
                ln, idx = int.from_bytes(b[2:10], "big"), 10
            total = idx + (4 if masked else 0) + ln
            if len(b) < total:
                break
            payload = b[idx + (4 if masked else 0):total]
            if masked:
                key = b[idx:idx + 4]
                payload = bytes(c ^ key[i % 4] for i, c in enumerate(payload))
            self.buf = b[total:]
            if op in (1, 2):
                self.op, self.msg = op, payload
            elif op == 0:
                self.msg += payload
            else:
                continue  # trames de controle (ping, pong, fermeture)
            if fin:
                out.append((self.op, self.msg))
        return out


class Decoder:
    def __init__(self, label, quiet_ids):
        self.label = label
        self.quiet_ids = quiet_ids
        self.unpacker = msgpack.Unpacker(raw=False, strict_map_key=False, unicode_errors="replace")

    def handle(self, op, payload):
        if op == 1:
            try:
                payload = base64.b64decode(payload)
            except Exception:
                log("%s texte non decodable : %r" % (self.label, payload[:200]))
                return
        self.unpacker.feed(payload)
        for msg in self.unpacker:
            self.show(msg)

    def show(self, msg):
        if not isinstance(msg, (list, tuple)) or not msg:
            return log("%s ? %s" % (self.label, short(msg)))
        kind = msg[0]
        if kind == 0 and len(msg) >= 4:
            _, mid, method, params = msg[:4]
            if method == "Property.GetValue" and "Network.Access.Allow" in short(params):
                self.quiet_ids.add(mid)
                return
            mark = ">>> ECRITURE  " if any(w in method for w in WRITE_WORDS) else ""
            log("%s%s demande #%s  %s  %s" % (mark, self.label, mid, method, short(params)))
        elif kind == 1 and len(msg) >= 4:
            if msg[1] in self.quiet_ids:
                return
            log("%s reponse #%s  erreur=%s  resultat=%s" % (self.label, msg[1], short(msg[2]), short(msg[3], 300)))
        elif kind == 2 and len(msg) >= 3:
            text = short(msg[2], 300)
            if any(k in text for k in NOISY_KEYS):
                return
            log("%s notification %s  %s" % (self.label, msg[1], text))
        else:
            log("%s message %s" % (self.label, short(msg, 300)))


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def log_message(self, *a):
        pass

    def fwd_headers(self, ws=False):
        out = []
        for k, v in self.headers.items():
            kl = k.lower()
            if kl == "host":
                continue
            if kl == "origin":
                v = "http://%s" % CAMERA["host"]
            if kl == "referer":
                v = v.replace(self.headers.get("Host", ""), CAMERA["host"])
            if ws and kl == "sec-websocket-extensions":
                continue  # pas de compression, pour pouvoir lire les trames
            if not ws and kl in HOP:
                continue
            out.append((k, v))
        return out

    def do_GET(self):
        if self.headers.get("Upgrade", "").lower() == "websocket":
            return self.websocket()
        self.proxy()

    do_POST = do_HEAD = do_PUT = do_GET

    def proxy(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length) if length else None
        try:
            conn = HTTPConnection(CAMERA["host"], CAMERA["port"], timeout=15)
            host = CAMERA["host"] if CAMERA["port"] == 80 else "%s:%d" % (CAMERA["host"], CAMERA["port"])
            headers = dict(self.fwd_headers())
            headers["Host"] = host
            conn.request(self.command, self.path, body=body, headers=headers)
            r = conn.getresponse()
            data = r.read()
        except Exception as e:
            self.send_error(502, "camera injoignable : %s" % e)
            return
        self.send_response(r.status, r.reason)
        for k, v in r.getheaders():
            kl = k.lower()
            if kl in HOP:
                continue
            if kl == "location":
                u = urlparse(v)
                if u.netloc:
                    v = (u.path or "/") + ("?" + u.query if u.query else "")
            self.send_header(k, v)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def websocket(self):
        host = CAMERA["host"] if CAMERA["port"] == 80 else "%s:%d" % (CAMERA["host"], CAMERA["port"])
        try:
            cam = socket.create_connection((CAMERA["host"], CAMERA["port"]), timeout=10)
        except OSError as e:
            self.send_error(502, "camera injoignable : %s" % e)
            return
        cam.settimeout(None)
        lines = ["GET %s HTTP/1.1" % self.path, "Host: %s" % host]
        lines += ["%s: %s" % kv for kv in self.fwd_headers(ws=True)]
        cam.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
        log("(page) ouvre la liaison WebSocket %s" % self.path)
        browser = self.connection
        quiet = set()
        dec_page, dec_cam = Decoder("PAGE -> CAMERA", quiet), Decoder("CAMERA -> PAGE", quiet)
        fp_page, fp_cam = FrameParser(), FrameParser()
        state = {"head": True, "buf": b""}

        def pump(src, dst, fp, dec, is_cam):
            try:
                while True:
                    data = src.recv(65536)
                    if not data:
                        break
                    dst.sendall(data)
                    if is_cam and state["head"]:
                        state["buf"] += data
                        i = state["buf"].find(b"\r\n\r\n")
                        if i < 0:
                            continue
                        first = state["buf"].split(b"\r\n", 1)[0].decode("latin-1")
                        log("(camera) repond a l'ouverture : %s" % first)
                        data, state["head"] = state["buf"][i + 4:], False
                        if not data:
                            continue
                    for op, payload in fp.feed(data):
                        try:
                            dec.handle(op, payload)
                        except Exception as e:
                            log("decodage impossible : %s" % e)
            except OSError:
                pass
            finally:
                for s in (src, dst):
                    try:
                        s.shutdown(socket.SHUT_RDWR)
                    except OSError:
                        pass

        t = threading.Thread(target=pump, args=(cam, browser, fp_cam, dec_cam, True), daemon=True)
        t.start()
        pump(browser, cam, fp_page, dec_page, False)
        t.join(2)
        cam.close()
        log("(page) liaison WebSocket fermee")


def main():
    if len(sys.argv) < 2 or sys.argv[1] in ("-h", "--help"):
        print(__doc__)
        return
    target = sys.argv[1]
    port = 8090
    if "--port" in sys.argv:
        port = int(sys.argv[sys.argv.index("--port") + 1])
    if ":" in target:
        CAMERA["host"], p = target.rsplit(":", 1)
        CAMERA["port"] = int(p)
    else:
        CAMERA["host"] = target
    server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
    server.daemon_threads = True
    print("FX9 Spy : camera %s" % target)
    print("Ouvre http://127.0.0.1:%d/ dans ton navigateur (Ctrl+C pour arreter)" % port)
    print("Journal : %s" % LOGFILE)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArret.")


if __name__ == "__main__":
    main()
