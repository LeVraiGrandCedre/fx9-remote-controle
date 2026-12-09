#!/usr/bin/env python3
"""
fx9_multicam.py
Petite application locale pour surveiller et piloter plusieurs Sony FX9 depuis une page web.

Principe : ce programme se connecte a chaque camera comme le fait la page "Camera Control"
(protocole Savona, WebSocket + MessagePack), puis affiche tout dans une seule page, dans Safari.

Installation (une fois) :
  python3 -m venv ~/fx9env
  ~/fx9env/bin/pip install msgpack websocket-client requests

Utilisation :
  ~/fx9env/bin/python fx9_multicam.py                  (cherche les cameras sur le reseau de l'ordinateur)
  ~/fx9env/bin/python fx9_multicam.py --scan 192.168.1.0/24
  ~/fx9env/bin/python fx9_multicam.py 192.168.1.105   (adresse donnee a la main, sans recherche : --no-scan)

Recherche des cameras : au demarrage, le programme teste le port 80 des adresses du reseau
local puis garde celles qui se presentent comme l'interface web "Camera Control" de Sony.
Le bouton "Chercher des cameras" de la page relance la recherche sans redemarrer.

Noms : clique sur le nom d'une camera pour le changer. Les noms sont retenus (par adresse IP)
dans ~/.fx9_multicam.json

Identifiants et cameras : onglet "Connexions" de la page (utilisateur, mot de passe, adresses IP des cameras).
Ils peuvent aussi etre donnes par les variables FX9_USER / FX9_PASS. Les adresses ajoutees a la main et
l'utilisateur sont retenus dans ~/.fx9_multicam.json ; le mot de passe seulement si tu coches "Retenir".
Les commandes envoyees sont notees dans fx9_multicam_journal_<date>.log

Securite :
  - Au demarrage, l'application est en LECTURE SEULE. Les commandes ne partent qu'apres
    activation de l'interrupteur "Controle" en haut de la page.
  - Seules quelques commandes sont possibles (REC / STOP, ISO, balance des blancs, ND, boutons ASSIGN).
    Tout le reste (formatage, reboot, reset, etc.) est refuse par le programme.
  - La page complete n'est servie que sur cet ordinateur (127.0.0.1).

Partage avec le chef op (option --share) :
  ~/fx9env/bin/python fx9_multicam.py --share
  Les autres appareils du reseau ouvrent http://sony.local:8765/ (ou l'adresse IP affichee au demarrage),
  entrent un code a 4 chiffres (affiche au demarrage et dans la page), puis voient l'etat des cameras
  et un gros bouton REC / STOP pour toutes les cameras en ligne. Rien d'autre n'est possible depuis
  ces appareils (ni reglages, ni renommage, ni interrupteur de controle). Le bouton ne fonctionne
  que lorsque l'interrupteur "Controle" est active sur l'ordinateur. Le partage peut etre mis en pause
  depuis la page de l'ordinateur. Pour que le nom sony.local existe, sur le Mac :
  sudo scutil --set LocalHostName sony
"""

import argparse
import getpass
import hashlib
import hmac
import ipaddress
import json
import os
import queue
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from concurrent.futures import ThreadPoolExecutor
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

import msgpack
import requests
import websocket
from requests.auth import HTTPDigestAuth

# ----------------------------------------------------------------------------
# Methodes autorisees

READ_METHODS = {
    "Alternate.Authentication.GetNonce",
    "Alternate.Authentication.Digest",
    "Property.GetValue",
    "Property.GetStatus",
    "Notify.Subscribe",
}
WRITE_METHODS = {
    "Property.SetValue",
    "Property.UpdateValue",
    "Clip.Recorder.Start",
    "Clip.Recorder.Stop",
    "Process.Execute.AutomaticAdjustment",
    "Button.SendKeys",
}

# Valeurs lues au demarrage puis relues de temps en temps (les notifications les tiennent a jour)
CORE_KEYS = [
    "P.Clip.Mediabox.Status",
    "P.Clip.Mediabox.TimeCode.Value",
    "P.Clip.Mediabox.ClipName",
    "P.Clip.Mediabox.Video.Format.FrameRate",
    "Camera.Iris.SettingMethod",
    "Camera.Iris.FValue",
    "Camera.Iris.TValue",
    "Camera.NDFilter.Enabled",
    "Camera.NDFilter.SettingMethod",
    "Camera.NDFilter.Value",
    "Camera.Gain.Mode",
    "Camera.Gain.ISOCurrentNumValue",
    "Camera.Gain.dBCurrentNumValue",
    "Camera.Gain.BaseISO.Value",
    "Video.EIGain.Value",
    "Camera.Shutter.Mode",
    "Camera.Shutter.Value",
    "Camera.Shutter.Angle.Value",
    "Camera.Shutter.Enabled",
    "Camera.Shutter.ECS.Enabled",
    "Camera.Shutter.ECS.Value",
    "Camera.Shutter.Speed.Value",
    "Camera.Shutter.Slow.Enabled",
    "Camera.Shutter.SettingMethod",
    "Camera.WhiteBalance.Mode",
    "Camera.WhiteBalance.SettingMethod",
    "Camera.Gain.SettingMethod",
    "Camera.Gain.BaseSensitivity.Value",
    "Camera.ColorBar.Enabled",
    "Button.Assign",
    "Camera.SlowAndQuickMotion.Enabled",
    "Camera.ShootingMode",
    "Camera.ShootingMode.Cinema.ColorGamut.Value",
    "Camera.ShootingMode.TargetDisplay",
    "Camera.Lens.Mount",
    "Paint.Gamma.Enabled",
    "Paint.Gamma.Value",
    "Paint.Gamma.HDR.Value",
    "Video.MLUT.Category",
    "Video.MLUT.User3DLUT.Value",
    "P.Clip.Mediabox.Mode",
    "P.Clip.Mediabox.TimeCode.Type",
    "P.Clip.Mediabox.SimulRec.Enabled",
    "P.Clip.Mediabox.SimulRec.Mode",
    "P.Clip.Mediabox.Video.Format.Encoding",
    "P.Clip.Mediabox.Video.Format.Width",
    "P.Clip.Mediabox.Video.Format.Height",
    "P.Clip.Mediabox.Video.Format.BitRate.Value",
    "P.Clip.Mediabox.Video.Format.Chroma.Subsampling",
    "P.Clip.Mediabox.Video.Format.Scanning.Format",
    "Camera.WhiteBalance.ColorTemperature.CurrentValue",
    "Camera.WhiteBalance.Tint.CurrentValue",
    "Camera.Focus.SettingMethod",
    "Paint.Gamma.Type",
    "Video.MLUT.PresetLUT.Value",
    "Video.Format.ImagerScanMode",
    "System.Battery.Active.Remain.Percentage",
    "System.Battery.Active.Remain.Voltage",
    "Storage.Media.AvailableTime",
    "Storage.Media.AvailableSize",
    "Storage.Media.TotalSize",
    "Output.Audio.Level",
]

# Etats de verrouillage ("Locked" / "Unlocked") utiles pour griser les commandes
STATUS_KEYS = [
    "Camera.Gain.Mode",
    "Camera.Gain.SettingMethod",
    "Camera.Shutter.Mode",
    "Camera.Shutter.Angle.Value",
    "Camera.Shutter.ECS.Enabled",
    "Camera.Shutter.ECS.Number",
    "Camera.WhiteBalance.Mode",
    "Camera.WhiteBalance.ColorTemperature.CurrentValue",
    "Camera.WhiteBalance.Tint.CurrentValue",
    "Camera.NDFilter.Enabled",
    "Camera.NDFilter.Value",
    "Camera.NDFilter.SettingMethod",
    "Camera.Iris.Value",
]

KEEPALIVE_SECONDS = 3.0
STATUS_REFRESH_SECONDS = 5.0
FULL_REFRESH_SECONDS = 20.0
FLUSH_SECONDS = 0.1


# ----------------------------------------------------------------------------
# Connexion a la camera (meme sequence que la page web de Sony)

def md5(s):
    return hashlib.md5(s.encode("utf-8")).hexdigest()


def parse_challenge(header):
    return dict(re.findall(r'(\w+)="?([^",]+)"?', header))


def digest_header(method, uri, user, pwd, ch):
    ha1 = md5("%s:%s:%s" % (user, ch["realm"], pwd))
    ha2 = md5("%s:%s" % (method, uri))
    nc = "00000001"
    cnonce = os.urandom(8).hex()
    resp = md5("%s:%s:%s:%s:auth:%s" % (ha1, ch["nonce"], nc, cnonce, ha2))
    h = ('Digest username="%s", realm="%s", nonce="%s", uri="%s", algorithm=MD5, '
         'response="%s", qop=auth, nc=%s, cnonce="%s"'
         % (user, ch["realm"], ch["nonce"], uri, resp, nc, cnonce))
    if "opaque" in ch:
        h += ', opaque="%s"' % ch["opaque"]
    return h


def open_websocket(host, user, pwd, timeout):
    url = "ws://%s/linear" % host
    origin = "http://%s" % host
    try:
        return websocket.create_connection(url, origin=origin, timeout=timeout)
    except websocket.WebSocketBadStatusException as e:
        if e.status_code != 401:
            raise
        challenge = (getattr(e, "resp_headers", None) or {}).get("www-authenticate", "")
        if not challenge:
            raise
        hdr = digest_header("GET", "/linear", user, pwd, parse_challenge(challenge))
        try:
            return websocket.create_connection(
                url, origin=origin, header=["Authorization: " + hdr], timeout=timeout)
        except websocket.WebSocketBadStatusException as e2:
            if e2.status_code == 401:
                raise RuntimeError("Identifiant ou mot de passe refuse (HTTP 401)")
            raise


class Savona:
    """Client du protocole : [0, id, methode, params] -> [1, id, erreur, resultat] ; [2, nom, donnees] = notification."""

    def __init__(self, ws, on_notify):
        self.ws = ws
        self.on_notify = on_notify
        self.msgid = 0
        self.responses = {}
        self.unpacker = msgpack.Unpacker(raw=False, strict_map_key=False, unicode_errors="replace")

    def _handle(self, msg):
        if not isinstance(msg, (list, tuple)) or not msg:
            return
        if msg[0] == 1 and len(msg) >= 4:
            self.responses[msg[1]] = (msg[2], msg[3])
        elif msg[0] == 2 and len(msg) >= 3:
            self.on_notify(msg[1], msg[2])

    def pump(self, timeout):
        self.ws.settimeout(max(0.05, timeout))
        try:
            data = self.ws.recv()
        except websocket.WebSocketTimeoutException:
            return False
        if isinstance(data, str):
            import base64
            data = base64.b64decode(data)
        self.unpacker.feed(data)
        for msg in self.unpacker:
            self._handle(msg)
        return True

    def request(self, method, params=None, timeout=5.0, write=False):
        if method in WRITE_METHODS:
            if not write:
                raise RuntimeError("Commande d'ecriture refusee (non demandee explicitement) : " + method)
        elif method not in READ_METHODS:
            raise RuntimeError("Methode non autorisee : " + method)
        self.msgid += 1
        mid = self.msgid
        wire_params = [] if params is None else [params]
        # use_bin_type=False : chaines "raw" de l'ancienne spec MessagePack, comme la bibliotheque JS de Sony
        self.ws.send_binary(msgpack.packb([0, mid, method, wire_params], use_bin_type=False))
        deadline = time.time() + timeout
        while mid not in self.responses:
            left = deadline - time.time()
            if left <= 0:
                return ("timeout", None)
            self.pump(left)
        return self.responses.pop(mid)


def authenticate(sv, host, user, pwd):
    err, res = sv.request("Alternate.Authentication.GetNonce", None, timeout=3)
    if err or not isinstance(res, dict) or "nonce" not in res:
        raise RuntimeError("GetNonce a echoue : %r" % (err,))
    url = "http://%s/cgi-bin/getsavonadigest.cgi?nonce=%s" % (host, res["nonce"])
    r = requests.get(url, auth=HTTPDigestAuth(user, pwd), timeout=5)
    if r.status_code == 401:
        raise RuntimeError("Identifiant ou mot de passe refuse (HTTP 401)")
    if r.status_code != 200:
        raise RuntimeError("getsavonadigest.cgi : HTTP %d" % r.status_code)
    text = r.text
    c, nl, rp = text.find("cnonce="), text.find("\n"), text.find("response=")
    if c < 0 or rp < 0 or nl < 0:
        raise RuntimeError("Reponse inattendue de getsavonadigest.cgi")
    cnonce = text[c + 7:nl].strip()
    response = text[rp + 9:].strip()
    err, _ = sv.request("Alternate.Authentication.Digest", {"cnonce": cnonce, "response": response}, timeout=3)
    if isinstance(err, list) and err and err[0] in (403, 5001):
        raise RuntimeError("Authentification Savona refusee : %r" % (err,))


# ----------------------------------------------------------------------------
# Commandes autorisees. Chaque fonction valide la valeur et retourne
# (methode, parametres, cles_a_relire). Formats releves dans le JS de la page Sony.

class CmdError(Exception):
    pass


def num(value, lo, hi, label, integer=True):
    try:
        v = float(value)
    except (TypeError, ValueError):
        raise CmdError("%s : valeur invalide (%r)" % (label, value))
    if v != v or v < lo or v > hi:
        raise CmdError("%s : hors limites (%s a %s)" % (label, lo, hi))
    return int(round(v)) if integer else v


def act_rec_start(cam, v):
    return "Clip.Recorder.Start", None, ["P.Clip.Mediabox.Status"]


def act_rec_stop(cam, v):
    return "Clip.Recorder.Stop", None, ["P.Clip.Mediabox.Status"]


def act_awb(cam, v):
    return ("Process.Execute.AutomaticAdjustment", ["Camera.WhiteBalance"],
            ["Camera.WhiteBalance.ColorTemperature.CurrentValue", "Camera.WhiteBalance.Tint.CurrentValue"])


def act_iso(cam, v):
    n = num(v, 100, 25600, "ISO")
    return ("Property.SetValue", {"Camera.Gain.ISONumValue": {"cam": n}},
            ["Camera.Gain.ISOCurrentNumValue", "Video.EIGain.Value"])


def act_kelvin(cam, v):
    n = num(v, 2000, 15000, "Temperature de couleur")
    return ("Property.SetValue", {"Camera.WhiteBalance.ColorTemperature.CurrentValue": {"cam": n}},
            ["Camera.WhiteBalance.ColorTemperature.CurrentValue"])


def act_tint(cam, v):
    n = num(v, -99, 99, "Tint")
    return ("Property.SetValue", {"Camera.WhiteBalance.Tint.CurrentValue": {"cam": n}},
            ["Camera.WhiteBalance.Tint.CurrentValue"])


def act_nd_enabled(cam, v):
    return ("Property.SetValue", {"Camera.NDFilter.Enabled": {"cam": bool(v)}},
            ["Camera.NDFilter.Enabled", "Camera.NDFilter.Value"])


def act_nd_value(cam, v):
    n = num(v, 1, 512, "ND (denominateur)")
    return ("Property.SetValue", {"Camera.NDFilter.Value": {"cam": n}},
            ["Camera.NDFilter.Enabled", "Camera.NDFilter.Value"])


def act_assign(cam, v):
    """Appui sur un bouton ASSIGN (1 a 10) de la camera, comme dans l'onglet Assign de la page Sony."""
    try:
        n = int(v)
    except (TypeError, ValueError):
        raise CmdError("bouton ASSIGN inconnu")
    if not 1 <= n <= 10:
        raise CmdError("bouton ASSIGN : un numero de 1 a 10")
    return ("Button.SendKeys", ["Assignable.%d" % n], [])


def is_recording(status):
    t = str(status or "").lower()
    return t.startswith("rec") and "review" not in t


def unwrap(v):
    return v.get("cam") if isinstance(v, dict) and "cam" in v else v


ACTIONS = {
    "rec_start": act_rec_start,
    "rec_stop": act_rec_stop,
    "awb": act_awb,
    "iso": act_iso,
    "kelvin": act_kelvin,
    "tint": act_tint,
    "nd_enabled": act_nd_enabled,
    "nd_value": act_nd_value,
    "assign": act_assign,
}
GROUP_ACTIONS = {"rec_start", "rec_stop", "assign"}   # seules actions possibles sur "toutes les cameras"


# ----------------------------------------------------------------------------
# Une camera = un thread qui garde la connexion, lit l'etat et execute les commandes

class Job:
    def __init__(self, action, value):
        self.action, self.value = action, value
        self.done = threading.Event()
        self.result = None


class Camera:
    def __init__(self, cid, name, host, user, pwd, hub):
        self.id, self.name, self.host = cid, name, host
        self.user, self.pwd, self.hub = user, pwd, hub
        self.state, self.status = {}, {}
        self.conn, self.error = "connecting", ""
        self.jobs = queue.Queue()
        self.sv = None
        self.stop = threading.Event()
        self.hidden = False
        self.thread = threading.Thread(target=self.run, daemon=True, name="cam-" + name)

    def snapshot(self):
        return {"id": self.id, "name": self.name, "host": self.host, "conn": self.conn,
                "error": self.error, "state": dict(self.state), "status": dict(self.status)}

    def set_conn(self, conn, error=""):
        if (conn, error) != (self.conn, self.error):
            self.conn, self.error = conn, error
            self.hub.emit({"t": "conn", "id": self.id, "conn": conn, "error": error})

    # -- boucle de connexion
    def run(self):
        while not self.stop.is_set():
            try:
                self.session()
            except Exception as exc:
                self.sv = None
                self.fail_jobs("camera hors ligne")
                self.set_conn("offline", "%s: %s" % (type(exc).__name__, exc))
            self.stop.wait(3.0)

    def session(self):
        if not self.pwd:
            raise ConnectionError("mot de passe a saisir (onglet Connexions)")
        self.set_conn("connecting", "")
        ws = open_websocket(self.host, self.user, self.pwd, 5)
        try:
            self.sv = Savona(ws, self.on_notify)
            authenticate(self.sv, self.host, self.user, self.pwd)
            self.read_core()
            self.read_status()
            self.sv.request("Notify.Subscribe",
                            ["Notify.Properties", "Notify.Process", "Notify.Property", "Notify.Capability"], timeout=3)
            self.set_conn("online", "")
            now = time.time()
            next_ka, next_st, next_full = now + KEEPALIVE_SECONDS, now + STATUS_REFRESH_SECONDS, now + FULL_REFRESH_SECONDS
            misses = 0
            while not self.stop.is_set():
                self.run_jobs()
                self.sv.pump(0.1)
                now = time.time()
                if now >= next_ka:
                    err, _ = self.sv.request("Property.GetValue", {"Network.Access.Allow": ["*"]}, timeout=2)
                    misses = misses + 1 if err == "timeout" else 0
                    if misses >= 2:
                        raise ConnectionError("la camera ne repond plus")
                    next_ka = now + KEEPALIVE_SECONDS
                if now >= next_st:
                    self.read_status()
                    next_st = now + STATUS_REFRESH_SECONDS
                if now >= next_full:
                    self.read_core(skip_fast=True)
                    next_full = now + FULL_REFRESH_SECONDS
        finally:
            try:
                ws.close()
            except Exception:
                pass
            self.sv = None

    # -- lecture
    def merge(self, kv):
        changed = {}
        for k, v in kv.items():
            if self.state.get(k) != v:
                self.state[k] = v
                changed[k] = v
        if changed:
            self.hub.publish(self.id, changed)

    def read_one(self, key):
        err, res = self.sv.request("Property.GetValue", {key: ["*"]}, timeout=3)
        if err or not isinstance(res, dict):
            return None
        self.merge(res)
        return res.get(key)

    def read_core(self, skip_fast=False):
        for key in CORE_KEYS:
            if skip_fast and key in ("P.Clip.Mediabox.TimeCode.Value", "Output.Audio.Level"):
                continue
            self.read_one(key)

    def read_status(self):
        found = {}
        for key in STATUS_KEYS:
            err, res = self.sv.request("Property.GetStatus", {key: None}, timeout=3)
            if not err and isinstance(res, dict) and key in res:
                found[key] = res[key]
        changed = {k: v for k, v in found.items() if self.status.get(k) != v}
        if changed:
            self.status.update(changed)
            self.hub.emit({"t": "status", "id": self.id, "set": changed})

    def on_notify(self, name, data):
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict):
                    if "Status" in str(name):
                        self.status.update(item)
                        self.hub.emit({"t": "status", "id": self.id, "set": item})
                    else:
                        self.merge(item)

    # -- commandes
    def submit(self, action, value, timeout=10.0):
        if action in ("rec_start", "rec_stop"):
            timeout = max(timeout, 20.0)
        if self.conn != "online":
            return {"ok": False, "error": "camera hors ligne"}
        job = Job(action, value)
        self.jobs.put(job)
        if not job.done.wait(timeout):
            return {"ok": False, "error": "pas de reponse de la camera"}
        return job.result

    def fail_jobs(self, message):
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            job.result = {"ok": False, "error": message}
            job.done.set()

    def run_jobs(self):
        while True:
            try:
                job = self.jobs.get_nowait()
            except queue.Empty:
                return
            try:
                job.result = self.execute(job.action, job.value)
            except CmdError as e:
                job.result = {"ok": False, "error": str(e)}
            except Exception as e:
                job.result = {"ok": False, "error": "%s: %s" % (type(e).__name__, e)}
            job.done.set()

    def send_write(self, method, params):
        err, _ = self.sv.request(method, params, timeout=6, write=True)
        return err

    def wait_rec(self, want_rec, seconds):
        """Attend que la camera annonce Recording (want_rec vrai) ou autre chose (faux)."""
        end = time.time() + seconds
        while True:
            st = unwrap(self.read_one("P.Clip.Mediabox.Status"))
            if is_recording(st) == want_rec:
                return True, st
            if time.time() >= end:
                return False, st
            time.sleep(0.25)

    def do_rec(self, start):
        """REC ou STOP sans ambiguite : etat relu a la camera, rien n'est envoye si elle est deja dans l'etat voulu,
        et une seconde tentative est faite si la camera n'a pas bouge."""
        st = unwrap(self.read_one("P.Clip.Mediabox.Status"))
        if is_recording(st) == start:
            return {"ok": True, "readback": {"P.Clip.Mediabox.Status": st},
                    "note": "deja en enregistrement" if start else "deja arretee"}
        method = "Clip.Recorder.Start" if start else "Clip.Recorder.Stop"
        last_err = None
        for _ in range(2):
            err, _res = self.sv.request(method, None, timeout=6, write=True)
            if err:
                last_err = err
            ok, st = self.wait_rec(start, 3.0)
            if ok:
                return {"ok": True, "readback": {"P.Clip.Mediabox.Status": st}}
            time.sleep(0.4)
        msg = "la camera n'est pas passee en %s (etat lu : %s)" % ("enregistrement" if start else "veille", st)
        if last_err:
            msg += " ; reponse de la camera : %s" % json.dumps(last_err, ensure_ascii=False, default=str)
        return {"ok": False, "readback": {"P.Clip.Mediabox.Status": st}, "error": msg}

    def execute(self, action, value):
        if action in ("rec_start", "rec_stop"):
            return self.do_rec(action == "rec_start")
        builder = ACTIONS.get(action)
        if builder is None:
            raise CmdError("action inconnue : %s" % action)
        method, params, readback = builder(self, value)
        err, res = self.sv.request(method, params, timeout=6, write=True)
        if err:
            return {"ok": False, "error": "la camera a repondu : %s" % (json.dumps(err, ensure_ascii=False, default=str),)}
        time.sleep(0.4)
        back = {}
        for key in readback:
            val = self.read_one(key)
            if val is not None:
                back[key] = val
        return {"ok": True, "readback": back}


# ----------------------------------------------------------------------------
# Diffusion vers les pages ouvertes (Server-Sent Events)

class Config:
    """Noms des cameras, retenus par adresse IP dans ~/.fx9_multicam.json"""

    def __init__(self, path=None):
        self.path = path or os.path.join(os.path.expanduser("~"), ".fx9_multicam.json")
        self.names = {}
        self.pin = ""
        self.secret = ""
        self.user = ""
        self.pwd = ""          # seulement si l'utilisateur a coche "retenir le mot de passe"
        self.cameras = []      # cameras ajoutees a la main
        self.hidden = []       # cameras retirees de la liste (la recherche automatique les ignore)
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            if isinstance(data.get("names"), dict):
                self.names = {str(k): str(v) for k, v in data["names"].items()}
            self.pin = str(data.get("share_pin") or "")
            self.secret = str(data.get("secret") or "")
            self.user = str(data.get("user") or "")
            self.pwd = str(data.get("password") or "")
            for key in ("cameras", "hidden"):
                if isinstance(data.get(key), list):
                    setattr(self, key, [str(x) for x in data[key]])
        except (OSError, ValueError, AttributeError):
            pass

    def _write(self):
        data = {"names": self.names, "share_pin": self.pin, "secret": self.secret, "user": self.user,
                "cameras": self.cameras, "hidden": self.hidden}
        if self.pwd:
            data["password"] = self.pwd
        tmp = self.path + ".tmp"
        try:
            # fichier prive (lecture reservee a l'utilisateur) : il peut contenir le mot de passe des cameras
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f, ensure_ascii=False, indent=1)
            os.replace(tmp, self.path)
        except OSError:
            pass

    def set_credentials(self, user, pwd, remember):
        self.user = user
        self.pwd = pwd if remember else ""
        self._write()

    def add_host(self, host):
        if host not in self.cameras:
            self.cameras.append(host)
        if host in self.hidden:
            self.hidden.remove(host)
        self._write()

    def drop_host(self, host):
        if host in self.cameras:
            self.cameras.remove(host)
        if host not in self.hidden:
            self.hidden.append(host)
        self._write()

    def set_name(self, host, name):
        if name:
            self.names[host] = name
        else:
            self.names.pop(host, None)
        self._write()

    def ensure_share(self, pin=None):
        """Code d'acces du chef op (4 chiffres tires au hasard la premiere fois, ensuite retenu)."""
        changed = False
        if not self.secret:
            self.secret = secrets.token_hex(16)
            changed = True
        if pin and pin != self.pin:
            self.pin, changed = pin, True
        elif not self.pin:
            self.pin, changed = "%04d" % secrets.randbelow(10000), True
        if changed:
            self._write()


def default_name(host):
    ip = host.split(":")[0]
    return "CAM " + ip.split(".")[-1] if re.fullmatch(r"\d+\.\d+\.\d+\.\d+", ip) else host


def clean_name(text):
    return re.sub(r"[\x00-\x1f\x7f<>]", "", str(text or "")).strip()[:30]


# ----------------------------------------------------------------------------
# Recherche des cameras sur le reseau

def local_networks():
    """Reseaux IPv4 de l'ordinateur (reduits a un /24 s'ils sont plus grands)."""
    out = ""
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=4).stdout
    except Exception:
        pass
    nets = []
    for m in re.finditer(r"inet (\d+\.\d+\.\d+\.\d+) +netmask +(0x[0-9a-fA-F]+|\d+\.\d+\.\d+\.\d+)", out):
        ip, mask = m.groups()
        if ip.startswith(("127.", "169.254.")):
            continue
        if mask.startswith("0x"):
            mask = str(ipaddress.IPv4Address(int(mask, 16)))
        try:
            net = ipaddress.ip_network("%s/%s" % (ip, mask), strict=False)
        except ValueError:
            continue
        if net.prefixlen >= 31:
            continue
        if net.prefixlen < 24:
            net = ipaddress.ip_network("%s/24" % ip, strict=False)
        if net not in nets:
            nets.append(net)
    if not nets:
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.connect(("192.0.2.1", 9))
            nets.append(ipaddress.ip_network(s.getsockname()[0] + "/24", strict=False))
            s.close()
        except OSError:
            pass
    return nets


def valid_host(value):
    """Adresse IPv4 d'une camera, avec port facultatif (192.168.1.101 ou 192.168.1.101:8080)."""
    m = re.fullmatch(r"(\d{1,3})\.(\d{1,3})\.(\d{1,3})\.(\d{1,3})(?::(\d{1,5}))?", str(value or "").strip())
    if not m or any(int(g) > 255 for g in m.groups()[:4]) or (m.group(5) and not 0 < int(m.group(5)) < 65536):
        return None
    return str(value).strip()


def share_urls(port):
    """Adresses a donner au chef op : sony.local (nom du Mac) puis les adresses IP."""
    urls = []
    try:
        n = subprocess.run(["scutil", "--get", "LocalHostName"], capture_output=True, text=True, timeout=3).stdout.strip()
        if n:
            urls.append("http://%s.local:%d/" % (n, port))
    except Exception:
        pass
    try:
        out = subprocess.run(["ifconfig"], capture_output=True, text=True, timeout=4).stdout
    except Exception:
        out = ""
    for ip in re.findall(r"inet (\d+\.\d+\.\d+\.\d+) ", out):
        if not ip.startswith(("127.", "169.254.")):
            u = "http://%s:%d/" % (ip, port)
            if u not in urls:
                urls.append(u)
    return urls


def port_open(ip, port, timeout):
    s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    s.settimeout(timeout)
    try:
        return s.connect_ex((ip, port)) == 0
    except OSError:
        return False
    finally:
        s.close()


def is_sony_remote(ip, port):
    """Reconnait l'interface web de Sony : realm Digest "Please enter your ID and password."
    (ou page racine qui redirige vers rmt.html si la camera n'a pas de mot de passe)."""
    url = "http://%s/" % ip if port == 80 else "http://%s:%d/" % (ip, port)
    try:
        r = requests.get(url, timeout=2, allow_redirects=False)
    except requests.RequestException:
        return False
    if r.status_code == 401:
        return "Please enter your ID and password" in r.headers.get("WWW-Authenticate", "")
    return r.status_code == 200 and "rmt.html" in r.text[:3000]


def scan_networks(nets, port=80):
    ips = [str(h) for n in nets for h in n.hosts()]
    if len(ips) > 4096:
        raise ValueError("reseau trop grand (%d adresses)" % len(ips))
    with ThreadPoolExecutor(128) as ex:
        opened = [ip for ip, ok in zip(ips, ex.map(lambda i: port_open(i, port, 0.7), ips)) if ok]
    with ThreadPoolExecutor(16) as ex:
        found = [ip for ip, ok in zip(opened, ex.map(lambda i: is_sony_remote(i, port), opened)) if ok]
    return sorted(set(found), key=lambda s: tuple(int(x) for x in s.split(".")))


class Hub:
    def __init__(self, journal_path, config, user, pwd):
        self.cams = []
        self.control = False
        self.clients = []
        self.lock = threading.Lock()
        self.cam_lock = threading.Lock()
        self.pending = {}
        self.events = []
        self.journal_path = journal_path
        self.config, self.user, self.pwd = config, user, pwd
        self.scan_nets, self.scan_port = [], 80
        self.scan = {"running": False, "nets": [], "found": 0, "error": ""}
        threading.Thread(target=self.ticker, daemon=True).start()

    def snapshot(self):
        return {"t": "snap", "control": self.control, "scan": dict(self.scan),
                "cams": [c.snapshot() for c in self.cams if not c.hidden]}

    def add_camera(self, host, name=None):
        with self.cam_lock:
            if any(c.host == host and not c.hidden for c in self.cams):
                return None
            shown = self.config.names.get(host) or name or default_name(host)
            cam = Camera(len(self.cams), shown, host, self.user, self.pwd, self)
            self.cams.append(cam)
        self.emit({"t": "cam", "cam": cam.snapshot()})
        cam.thread.start()
        return cam

    def start_scan(self):
        if self.scan["running"] or not self.scan_nets:
            return False
        self.scan = {"running": True, "nets": [str(n) for n in self.scan_nets], "found": 0, "error": ""}
        self.broadcast(dict(self.scan, t="scan"))
        threading.Thread(target=self.scan_worker, daemon=True).start()
        return True

    def scan_worker(self):
        found = 0
        try:
            for ip in scan_networks(self.scan_nets, self.scan_port):
                host = ip if self.scan_port == 80 else "%s:%d" % (ip, self.scan_port)
                if host in self.config.hidden:
                    continue
                if self.add_camera(host):
                    found += 1
                    self.journal("scan", host, "camera trouvee", "")
        except Exception as exc:
            self.scan["error"] = "%s: %s" % (type(exc).__name__, exc)
        self.scan.update(running=False, found=found)
        self.broadcast(dict(self.scan, t="scan"))

    def cam_by_id(self, cid):
        cam = self.cams[int(cid)]
        if cam.hidden:
            raise IndexError(cid)
        return cam

    def add_manual(self, host, name=None):
        """Camera ajoutee a la main (onglet Connexions) : retenue pour les prochains lancements."""
        if name:
            self.config.set_name(host, clean_name(name))
        self.config.add_host(host)
        cam = self.add_camera(host, clean_name(name) or None)
        if cam is not None:
            self.journal("ajout-camera", host, "-", "")
        return cam

    def remove_camera(self, cid):
        try:
            cam = self.cam_by_id(cid)
        except (ValueError, IndexError, TypeError):
            return False
        cam.hidden = True
        cam.stop.set()
        self.config.drop_host(cam.host)
        self.journal("retrait-camera", cam.host, "-", "")
        self.broadcast({"t": "camdel", "id": cam.id})
        return True

    def cred_info(self):
        return {"user": self.user, "has_password": bool(self.pwd), "remember": bool(self.config.pwd)}

    def set_credentials(self, user, pwd, remember):
        self.user = user
        if pwd:
            self.pwd = pwd
        for c in self.cams:
            c.user, c.pwd = self.user, self.pwd
        self.config.set_credentials(user, self.pwd, remember)
        self.journal("identifiants", "-", "modifies (utilisateur %s)" % user, "")

    def rename(self, cid, name):
        try:
            cam = self.cam_by_id(cid)
        except (ValueError, IndexError, TypeError):
            return False
        name = clean_name(name)
        self.config.set_name(cam.host, name)
        cam.name = name or default_name(cam.host)
        self.journal("renommer", cam.host, cam.name, "")
        self.broadcast({"t": "name", "id": cam.id, "name": cam.name})
        return True

    def publish(self, cid, kv):
        with self.lock:
            self.pending.setdefault(cid, {}).update(kv)

    def emit(self, event):
        with self.lock:
            self.events.append(event)

    def ticker(self):
        while True:
            time.sleep(FLUSH_SECONDS)
            with self.lock:
                pending, events = self.pending, self.events
                self.pending, self.events = {}, []
            out = events + [{"t": "upd", "id": cid, "set": kv} for cid, kv in pending.items()]
            for ev in out:
                self.broadcast(ev)

    def broadcast(self, event):
        msg = json.dumps(event, ensure_ascii=False, default=str)
        with self.lock:
            clients = list(self.clients)
        for q in clients:
            if q.qsize() > 2000:
                continue
            q.put(msg)

    def add_client(self):
        q = queue.Queue()
        with self.lock:
            self.clients.append(q)
        return q

    def remove_client(self, q):
        with self.lock:
            if q in self.clients:
                self.clients.remove(q)

    def set_control(self, enabled):
        self.control = bool(enabled)
        self.journal("controle", "-", "active" if self.control else "verrouille", "")
        self.broadcast({"t": "control", "enabled": self.control})

    def journal(self, what, cam, value, result):
        line = "%s\t%s\t%s\t%s\t%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"), what, cam, value, result)
        try:
            with open(self.journal_path, "a", encoding="utf-8") as f:
                f.write(line)
        except OSError:
            pass

    def run_command(self, target, action, value):
        if not self.control:
            return 403, {"ok": False, "error": "Controle verrouille : active l'interrupteur en haut de la page."}
        if action not in ACTIONS:
            return 400, {"ok": False, "error": "action inconnue"}
        if target == "all":
            if action not in GROUP_ACTIONS:
                return 400, {"ok": False, "error": "cette action ne s'applique qu'a une camera"}
            cams = [c for c in self.cams if c.conn == "online" and not c.hidden]
            if not cams:
                return 409, {"ok": False, "error": "aucune camera en ligne"}
        elif isinstance(target, list):
            if action not in GROUP_ACTIONS:
                return 400, {"ok": False, "error": "cette action ne s'applique qu'a une camera"}
            try:
                picked = [self.cam_by_id(i) for i in dict.fromkeys(target)]
            except (ValueError, IndexError, TypeError):
                return 400, {"ok": False, "error": "camera inconnue"}
            cams = [c for c in picked if c.conn == "online"]
            if not cams:
                return 409, {"ok": False, "error": "aucune camera en ligne dans la selection"}
        else:
            try:
                cams = [self.cam_by_id(target)]
            except (ValueError, IndexError, TypeError):
                return 400, {"ok": False, "error": "camera inconnue"}
        results, threads = {}, []

        def work(c):
            results[c.id] = c.submit(action, value)
        for c in cams:
            t = threading.Thread(target=work, args=(c,))
            t.start()
            threads.append(t)
        for t in threads:
            t.join()
        out = []
        for c in cams:
            r = dict(results.get(c.id) or {"ok": False, "error": "inconnu"})
            r.update({"cam": c.id, "name": c.name})
            self.journal(action, c.name, json.dumps(value), "OK" if r.get("ok") else "ECHEC " + str(r.get("error")))
            out.append(r)
        return 200, {"ok": all(r.get("ok") for r in out), "results": out}


# ----------------------------------------------------------------------------
# Serveur web local

HUB = None
LOOPBACK_ONLY = True
ALLOWED_HOSTS = {"127.0.0.1", "localhost", "[::1]"}
SHARE = {"listening": False, "on": False, "urls": [], "port": 8765}
FAILS = {}            # adresse -> [echecs de code, bloque jusqu'a]
LOCAL_IPS = ("127.0.0.1", "::1", "::ffff:127.0.0.1")


def op_token():
    return hmac.new(HUB.config.secret.encode(), ("op:" + HUB.config.pin).encode(), hashlib.sha256).hexdigest()


class Handler(BaseHTTPRequestHandler):
    server_version = "fx9multicam"

    def log_message(self, fmt, *args):
        pass

    def is_local(self):
        return self.client_address[0] in LOCAL_IPS

    def host_name(self):
        h = self.headers.get("Host") or ""
        if h.startswith("["):
            return h.split("]")[0] + "]"
        return h.rsplit(":", 1)[0] if ":" in h else h

    def role(self):
        """admin : cet ordinateur ; op : chef op (code saisi) ; login : appareil du reseau pas encore identifie ;
        None : refuse."""
        name = self.host_name()
        if self.is_local():
            return "admin" if name in ALLOWED_HOSTS else None
        if not (SHARE["listening"] and SHARE["on"]):
            return None
        # un appareil du reseau doit utiliser une adresse IP ou un nom en .local (protection contre le "DNS rebinding")
        low = name.lower().strip("[]")
        try:
            ipaddress.ip_address(low)
            ok = True
        except ValueError:
            ok = low.endswith(".local") or low == socket.gethostname().lower()
        if not ok:
            return None
        try:
            ck = SimpleCookie(self.headers.get("Cookie") or "")
            tok = ck["fx9op"].value if "fx9op" in ck else ""
        except Exception:
            tok = ""
        return "op" if tok and hmac.compare_digest(tok, op_token()) else "login"

    def send_bytes(self, code, ctype, body, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, code, obj, headers=None):
        self.send_bytes(code, "application/json; charset=utf-8", json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8"), headers)

    def share_info(self):
        return {"listening": SHARE["listening"], "on": SHARE["on"], "urls": SHARE["urls"], "pin": HUB.config.pin if SHARE["listening"] else ""}

    def do_GET(self):
        role = self.role()
        if role is None:
            return self.send_bytes(403, "text/plain; charset=utf-8", b"acces refuse")
        path = urlparse(self.path).path
        if path == "/":
            if role == "login":
                self.send_bytes(200, "text/html; charset=utf-8", LOGIN_HTML.encode("utf-8"))
            else:
                self.send_bytes(200, "text/html; charset=utf-8", HTML.replace("__ROLE__", role).encode("utf-8"))
        elif path == "/favicon.ico":
            self.send_bytes(204, "image/x-icon", b"")
        elif role == "login":
            self.send_bytes(401, "text/plain; charset=utf-8", b"code requis")
        elif path == "/api/state":
            self.send_json(200, HUB.snapshot())
        elif path == "/events":
            self.stream(role)
        elif path == "/api/share" and role == "admin":
            self.send_json(200, self.share_info())
        elif path == "/api/config" and role == "admin":
            self.send_json(200, HUB.cred_info())
        else:
            self.send_bytes(404, "text/plain", b"introuvable")

    def stream(self, role="admin"):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        q = HUB.add_client()
        try:
            self.wfile.write(b"data: " + json.dumps(HUB.snapshot(), ensure_ascii=False, default=str).encode("utf-8") + b"\n\n")
            self.wfile.flush()
            while True:
                if role != "admin" and not SHARE["on"]:
                    break                                   # partage mis en pause : on coupe les appareils du reseau
                try:
                    msg = q.get(timeout=10)
                    self.wfile.write(b"data: " + msg.encode("utf-8") + b"\n\n")
                except queue.Empty:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            HUB.remove_client(q)

    def do_POST(self):
        role = self.role()
        if role is None:
            return self.send_bytes(403, "text/plain; charset=utf-8", b"acces refuse")
        # Protection contre les pages web tierces qui tenteraient d'envoyer des commandes
        if self.headers.get("X-FX9") != "1":
            return self.send_json(403, {"ok": False, "error": "requete refusee"})
        origin = self.headers.get("Origin")
        if origin and urlparse(origin).netloc != self.headers.get("Host"):
            return self.send_json(403, {"ok": False, "error": "origine refusee"})
        try:
            length = int(self.headers.get("Content-Length") or 0)
            body = json.loads(self.rfile.read(min(length, 10000)) or b"{}")
        except (ValueError, json.JSONDecodeError):
            return self.send_json(400, {"ok": False, "error": "JSON invalide"})
        path = urlparse(self.path).path
        ip = self.client_address[0]
        if role == "login":
            if path != "/api/login":
                return self.send_json(401, {"ok": False, "error": "code requis"})
            now = time.time()
            f = FAILS.get(ip, [0, 0])
            if f[1] > now:
                return self.send_json(429, {"ok": False, "error": "trop d'essais, attends %d secondes" % int(f[1] - now + 1)})
            if hmac.compare_digest(str(body.get("pin") or "").strip().encode(), HUB.config.pin.encode()):
                FAILS.pop(ip, None)
                HUB.journal("operateur-connecte", ip, "-", "")
                ck = "fx9op=%s; Path=/; HttpOnly; SameSite=Strict; Max-Age=2592000" % op_token()
                return self.send_json(200, {"ok": True}, {"Set-Cookie": ck})
            f[0] += 1
            if f[0] >= 5:
                f = [0, now + 60]
            FAILS[ip] = f
            HUB.journal("code-refuse", ip, "-", "")
            return self.send_json(403, {"ok": False, "error": "code incorrect"})
        if role == "op":
            # Le chef op ne peut qu'une chose : REC / STOP de toutes les cameras en ligne
            if path != "/api/cmd" or body.get("cam") != "all" or body.get("action") not in ("rec_start", "rec_stop"):
                return self.send_json(403, {"ok": False, "error": "non autorise"})
            HUB.journal("operateur", ip, body.get("action"), "")
            code, out = HUB.run_command("all", body.get("action"), None)
            return self.send_json(code, out)
        if path == "/api/credentials":
            user = str(body.get("user") or "").strip()
            pwd = body.get("password")
            pwd = pwd if isinstance(pwd, str) else ""
            if not user or len(user) > 64:
                return self.send_json(400, {"ok": False, "error": "utilisateur invalide"})
            if not pwd and not HUB.pwd:
                return self.send_json(400, {"ok": False, "error": "mot de passe a saisir"})
            if len(pwd) > 128:
                return self.send_json(400, {"ok": False, "error": "mot de passe trop long"})
            HUB.set_credentials(user, pwd, bool(body.get("remember")))
            return self.send_json(200, dict(HUB.cred_info(), ok=True))
        if path == "/api/camera/add":
            host = valid_host(body.get("host"))
            if not host:
                return self.send_json(400, {"ok": False, "error": "adresse invalide (exemple : 192.168.1.101)"})
            if HUB.add_manual(host, body.get("name")) is None:
                return self.send_json(409, {"ok": False, "error": "cette camera est deja dans la liste"})
            return self.send_json(200, {"ok": True})
        if path == "/api/camera/remove":
            if not HUB.remove_camera(body.get("cam")):
                return self.send_json(400, {"ok": False, "error": "camera inconnue"})
            return self.send_json(200, {"ok": True})
        if path == "/api/share":
            if not SHARE["listening"]:
                return self.send_json(409, {"ok": False, "error": "partage non demarre (option --share)"})
            SHARE["on"] = bool(body.get("on"))
            HUB.journal("partage", "-", "actif" if SHARE["on"] else "pause", "")
            return self.send_json(200, dict(self.share_info(), ok=True))
        if path == "/api/control":
            HUB.set_control(bool(body.get("enabled")))
            self.send_json(200, {"ok": True, "control": HUB.control})
        elif path == "/api/cmd":
            code, out = HUB.run_command(body.get("cam"), body.get("action"), body.get("value"))
            self.send_json(code, out)
        elif path == "/api/rename":
            ok = HUB.rename(body.get("cam"), body.get("name"))
            self.send_json(200 if ok else 400, {"ok": ok})
        elif path == "/api/scan":
            self.send_json(200, {"ok": True, "started": HUB.start_scan()})
        else:
            self.send_bytes(404, "text/plain", b"introuvable")


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


# ----------------------------------------------------------------------------
# La page web

LOGIN_HTML = r"""<!doctype html>
<html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FX9 Multicam</title>
<style>
body{margin:0;min-height:100vh;display:flex;align-items:center;justify-content:center;background:#121316;color:#e8e8ea;font:16px -apple-system,BlinkMacSystemFont,Helvetica,Arial,sans-serif}
form{width:min(340px,90vw);display:flex;flex-direction:column;gap:14px;text-align:center}
h1{font-size:20px;margin:0}
input{font:600 32px ui-monospace,Menlo,monospace;letter-spacing:10px;text-align:center;padding:12px;border-radius:12px;border:1px solid #2e323a;background:#1c1e23;color:#e8e8ea}
button{font:600 18px inherit;padding:14px;border-radius:12px;border:0;background:#ffaa00;color:#111;cursor:pointer}
#err{color:#f0b429;min-height:20px;font-size:14px}
</style></head><body>
<form id="f"><h1>FX9 Multicam</h1>
<div>Code d'acces</div>
<input id="pin" type="password" inputmode="numeric" autocomplete="off" maxlength="12" autofocus>
<button type="submit">Entrer</button><div id="err"></div></form>
<script>
document.getElementById('f').addEventListener('submit', async e => {
  e.preventDefault();
  const err = document.getElementById('err'); err.textContent = '';
  try {
    const r = await fetch('/api/login', {method:'POST', headers:{'Content-Type':'application/json','X-FX9':'1'}, body:JSON.stringify({pin:document.getElementById('pin').value})});
    const j = await r.json().catch(() => ({}));
    if (r.ok) location.reload(); else { err.textContent = j.error || ('Erreur ' + r.status); document.getElementById('pin').value = ''; }
  } catch (x) { err.textContent = 'Connexion impossible'; }
});
</script></body></html>
"""

HTML = r"""<!doctype html>
<html lang="fr">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>FX9 Multicam</title>
<style>
:root{--bg:#121316;--card:#1c1e23;--card2:#23262c;--line:#2e323a;--txt:#e8e8ea;--dim:#8b909a;--acc:#ffaa00;--red:#e5383b;--ok:#3ecf8e;--warn:#f0b429}
*{box-sizing:border-box}
body{margin:0;background:var(--bg);color:var(--txt);font:14px/1.4 -apple-system,BlinkMacSystemFont,"SF Pro Text",Helvetica,Arial,sans-serif}
header{position:sticky;top:0;z-index:5;display:flex;gap:16px;align-items:center;flex-wrap:wrap;padding:10px 16px;background:#0c0d0f;border-bottom:1px solid var(--line)}
h1{font-size:16px;margin:0;font-weight:600;letter-spacing:.3px}
#summary{color:var(--dim);flex:1}
.lock{display:flex;align-items:center;gap:8px;padding:6px 10px;border:1px solid var(--line);border-radius:8px;cursor:pointer;user-select:none}
.lock.on{border-color:var(--acc);color:var(--acc)}
.lock input{accent-color:var(--acc);width:16px;height:16px}
button{font:inherit;color:var(--txt);background:var(--card2);border:1px solid var(--line);border-radius:7px;padding:6px 10px;cursor:pointer}
button:hover:not(:disabled){border-color:var(--acc)}
button:disabled,select:disabled,input:disabled{opacity:.35;cursor:not-allowed}
button.rec{background:#5a1517;border-color:#8a2427}
button.rec:hover:not(:disabled){background:var(--red);border-color:var(--red)}
button.big{padding:10px 18px;font-weight:600;font-size:15px}
main{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(460px,100%),1fr));gap:14px;padding:14px;align-items:start}
[hidden]{display:none!important}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;display:flex;flex-direction:column;gap:12px}
.card.recording{border-color:var(--red);box-shadow:0 0 0 1px var(--red)}
.top{display:flex;align-items:center;gap:10px}
.name{font-weight:700;font-size:16px;cursor:text;border-bottom:1px dashed transparent}
.name:hover{border-bottom-color:var(--dim)}
.nameedit{font:inherit;font-weight:700;font-size:16px;width:180px;color:var(--txt);background:var(--card2);border:1px solid var(--acc);border-radius:6px;padding:2px 6px}
.host{color:var(--dim);font-size:12px}
.dot{width:10px;height:10px;border-radius:50%;background:var(--dim)}
.dot.online{background:var(--ok)}.dot.connecting{background:var(--warn)}.dot.offline{background:var(--red)}
.spacer{flex:1}
.badge{padding:3px 9px;border-radius:999px;font-size:12px;font-weight:600;background:var(--card2);border:1px solid var(--line)}
.badge.rec{background:var(--red);border-color:var(--red);color:#fff}
.err{color:var(--warn);font-size:12px;word-break:break-word}
.tc{font:600 34px/1 ui-monospace,SFMono-Regular,Menlo,monospace;letter-spacing:1px}
.row{display:flex;gap:8px;align-items:center;flex-wrap:wrap}
.meta{display:flex;gap:6px 14px;flex-wrap:wrap;color:var(--dim);font-size:12px}
.meta b{color:var(--txt);font-weight:600}
.ctl{display:grid;grid-template-columns:92px 1fr;gap:10px 10px;align-items:start;border-top:1px solid var(--line);padding-top:10px}
.ctl>label{color:var(--dim);font-size:12px;padding-top:7px}
.ctl .v{min-height:30px}
.ctl .v.col{flex-direction:column;align-items:flex-start;gap:8px}
.seg{display:inline-flex;gap:0}
.seg button{border-radius:0;margin-left:-1px}
.seg button:first-child{border-radius:7px 0 0 7px;margin-left:0}
.seg button:last-child{border-radius:0 7px 7px 0}
.seg button.on{border-color:var(--acc);color:var(--acc);background:#2a2415;position:relative}
.note{color:var(--dim);font-size:12px}
.unit{color:var(--dim)}
.ctl .v{display:flex;gap:6px;align-items:center;flex-wrap:wrap}
.cur{min-width:62px;font-weight:600;font-variant-numeric:tabular-nums}
select,input[type=number]{font:inherit;color:var(--txt);background:var(--card2);border:1px solid var(--line);border-radius:7px;padding:5px 7px}
input[type=number]{width:84px}
.lockic{color:var(--warn);font-size:11px}
.audio{display:flex;gap:4px;align-items:flex-end;height:26px}
.audio i{display:block;width:12px;background:var(--ok);border-radius:2px;min-height:2px;transition:height .08s}
details{border-top:1px solid var(--line);padding-top:8px}
summary{cursor:pointer;color:var(--dim);font-size:12px}
pre{margin:8px 0 0;max-height:240px;overflow:auto;font:11px/1.35 ui-monospace,Menlo,monospace;color:#b8bcc6;white-space:pre-wrap}
#toasts{position:fixed;right:14px;bottom:14px;display:flex;flex-direction:column;gap:8px;z-index:20;max-width:420px}
.toast{padding:9px 12px;border-radius:8px;background:#20242b;border:1px solid var(--line);box-shadow:0 4px 14px #0008;font-size:13px}
.toast.ok{border-color:var(--ok)}.toast.ko{border-color:var(--red)}
#empty{padding:40px;color:var(--dim);text-align:center}
.sel{width:20px;height:20px;accent-color:var(--acc);cursor:pointer;margin:0}
.pos{min-width:20px;text-align:center;font-size:12px;font-weight:700;color:#0c0d0f;background:var(--dim);border-radius:5px;padding:1px 5px}
.card.unsel{opacity:.5;border-style:dashed}
.card.unsel .pos{background:#444}
.mv{display:inline-flex;gap:4px;align-items:center}
.mv button{padding:1px 8px;font-size:15px;line-height:1.2}
.grip{cursor:grab;color:var(--dim);font-size:18px;padding:0 4px;user-select:none}
.grip:active{cursor:grabbing}
.card.dragging{opacity:.35}
.card.dropt{outline:2px dashed var(--acc);outline-offset:2px}
.hint{color:var(--dim);font-size:12px}
.kbd{font:600 11px ui-monospace,Menlo,monospace;border:1px solid var(--line);border-bottom-width:2px;border-radius:5px;padding:0 5px;color:var(--txt)}
body.op #lockbox,body.op #scan,body.op #selbar,body.op .hint,body.op .sel,body.op .mv,body.op [data-f=rectoggle],body.op .ctl,body.op details,body.op #sharebox{display:none!important}
body.op .name{cursor:default}
body.op header{gap:10px}
body.op header .row{width:100%}
body.op #allrec{width:100%;font-size:clamp(30px,9vw,72px);font-weight:800;letter-spacing:3px;padding:4vh 10px;border-radius:18px}
body.op #allrec:not(.rec){background:#f2f2f2;color:#111;border-color:#fff}
body.op #allrec:disabled{opacity:.35}
.lock.share{border-color:var(--ok);color:var(--ok)}
.lock.share.off{border-color:var(--line);color:var(--dim)}
#pad{padding:14px;display:flex;flex-direction:column;gap:14px}
#padcams{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
.chip{display:inline-flex;gap:8px;align-items:center;padding:6px 12px;border-radius:999px;border:1px solid var(--acc);background:var(--card);cursor:pointer}
.chip.unsel{border-style:dashed;border-color:var(--line);opacity:.45}
.chip.rec{border-color:var(--red);background:#3a1214}
.chip .dot{width:9px;height:9px}
#padbtns{display:grid;grid-template-columns:repeat(auto-fit,minmax(170px,1fr));gap:12px}
.ab{display:flex;flex-direction:column;align-items:center;justify-content:center;gap:8px;min-height:130px;padding:14px 8px;border-radius:16px;border:2px solid var(--acc);background:var(--card);cursor:pointer}
.ab:hover:not(:disabled){background:var(--card2)}
.ab .n{font:800 52px/1 ui-monospace,SFMono-Regular,Menlo,monospace}
.ab .nm{font-weight:600;font-size:15px;color:var(--acc);text-align:center}
.ab.mix .nm{color:var(--warn)}
.ab.none{border-color:var(--line);opacity:.4}
.ab.none .nm{color:var(--dim)}
.ab.pressed{background:#2a2415}
#padrec{width:100%;font-size:clamp(28px,6vw,64px);font-weight:800;letter-spacing:3px;padding:3vh 10px;border-radius:18px}
#padrec:not(.rec){background:#f2f2f2;color:#111;border-color:#fff}
body.op #tabs button[data-view=pad],body.op #tabs button[data-view=conn]{display:none}
#conn{padding:14px;display:flex;flex-direction:column;gap:12px;max-width:820px}
#conn h2{font-size:15px;margin:10px 0 0}
#conn .frow{display:flex;gap:8px;flex-wrap:wrap;align-items:center}
#conn input[type=text],#conn input[type=password]{background:var(--card);border:1px solid var(--line);color:var(--txt);padding:8px 10px;border-radius:8px;font:inherit;min-width:0}
#conn .chk{display:flex;gap:8px;align-items:flex-start;color:var(--dim);font-size:13px}
#ctable{border-collapse:collapse;width:100%}
#ctable td{padding:7px 8px;border-bottom:1px solid var(--line)}
#ctable td.err{color:var(--dim);font-size:12px}
#cnote.bad{color:var(--warn)}
#cmp{padding:14px}
.cmpbar{display:flex;gap:16px;align-items:center;margin-bottom:10px}
.cmpwrap{overflow:auto;border:1px solid var(--line);border-radius:12px;background:var(--card)}
#cmptable{border-collapse:collapse;width:100%;min-width:520px}
#cmptable th,#cmptable td{padding:6px 12px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}
#cmptable th{position:sticky;top:0;background:#15171b;font-weight:600}
#cmptable tr.grp td{background:#15171b;color:var(--acc);font-weight:700;letter-spacing:.4px;font-size:12px;text-transform:uppercase}
#cmptable td.lab{color:var(--dim)}
#cmptable tr.same td:not(.lab){color:var(--dim)}
#cmptable tr.diff td:not(.lab){color:var(--acc);font-weight:600}
#cmptable tr.diff td.lab{color:var(--txt)}
#cmptable td.nd{color:#5d626c!important;font-weight:400!important}
#cmptable tr.diff{background:#2a2415}
</style>
</head>
<body>
<header>
  <h1>FX9 Multicam</h1>
  <span class="seg" id="tabs"><button data-view="cams" class="on">Cameras</button><button data-view="pad">Boutons</button><button data-view="cmp">Reglages</button><button data-view="conn">Connexions</button></span>
  <div id="summary">connexion...</div>
  <span class="hint" id="hint2" hidden><span class="kbd">Espace</span> REC / STOP &nbsp; <span class="kbd">1</span>-<span class="kbd">9</span> <span class="kbd">0</span> boutons ASSIGN 1 a 10 sur toutes les cameras</span>
  <span class="hint" id="hint1"><span class="kbd">Espace</span> REC / STOP de la selection &nbsp; <span class="kbd">1</span>-<span class="kbd">9</span> choisir une camera &nbsp; <span class="kbd">A</span> toutes</span>
  <div class="row">
    <span class="seg" id="selbar"><button id="selall" title="Touche A">Toutes</button><button id="selnone">Aucune</button><button id="sortname" title="Remettre les cameras dans l'ordre alphabetique">A-Z</button></span>
    <button id="scan">Chercher des cameras</button>
    <button id="allrec" class="rec" disabled>REC selection</button>
  </div>
  <label class="lock share" id="sharebox" hidden><input type="checkbox" id="shareon"><span id="sharetxt"></span></label>
  <label class="lock" id="lockbox"><input type="checkbox" id="ctl"><span id="ctltxt">Controle verrouille (lecture seule)</span></label>
</header>
<main id="grid"><div id="empty">En attente des cameras...</div></main>
<section id="pad" hidden>
  <div id="padcams"></div>
  <div id="padbtns"></div>
  <button id="padrec" class="rec" disabled>REC selection</button>
  <div class="note">Un appui sur un bouton ASSIGN est envoye a toutes les cameras en ligne de la liste ci-dessus (clic sur un nom pour l'inclure ou l'exclure).
    Clavier : touches 1 a 9 et 0 (= bouton 10), Espace = REC / STOP.</div>
</section>
<section id="conn" hidden>
  <h2>Identifiants des cameras</h2>
  <div class="note">Ceux de la page web de la camera (menu Network, acces par mot de passe). Les memes pour toutes les cameras.</div>
  <div class="frow">
    <label>Utilisateur <input id="cuser" type="text" autocomplete="off" spellcheck="false" size="14"></label>
    <label>Mot de passe <input id="cpwd" type="password" autocomplete="off" size="18"></label>
    <button id="csave">Enregistrer</button>
  </div>
  <label class="chk"><input type="checkbox" id="cremember"><span>Retenir le mot de passe sur cet ordinateur (fichier prive dans ton dossier personnel, non chiffre). Sinon il faut le ressaisir a chaque lancement.</span></label>
  <div class="note" id="cnote"></div>
  <h2>Cameras</h2>
  <table id="ctable"></table>
  <div class="frow">
    <input id="chost" type="text" placeholder="Adresse IP, ex. 192.168.1.101" autocomplete="off" spellcheck="false" size="24">
    <input id="cname" type="text" placeholder="Nom (facultatif)" autocomplete="off" size="16">
    <button id="cadd">Ajouter</button>
    <button id="cscan">Chercher sur le reseau</button>
  </div>
</section>
<section id="cmp" hidden>
  <div class="cmpbar">
    <label><input type="checkbox" id="onlydiff"> Seulement les differences</label>
    <span id="cmpinfo" class="note"></span>
  </div>
  <div class="cmpwrap"><table id="cmptable"></table></div>
</section>
<div id="toasts"></div>

<script>
const ROLE = '__ROLE__', OP = ROLE === 'op';
if (OP) document.body.classList.add('op');
const S = {control:false, cams:{}, scan:{running:false, nets:[], found:0, error:''}};
const $ = (s, r=document) => r.querySelector(s);
const cv = v => (v && typeof v === 'object' && !Array.isArray(v) && 'cam' in v) ? v.cam : v;
const ISO_LIST = [400,500,640,800,1000,1250,1600,2000,2500,3200,4000,5000,6400,8000,10000,12800];
const ND_LIST = [4,8,16,32,64,128];
const isRecSt = v => { const t = String(v || '').toLowerCase(); return t.startsWith('rec') && !t.includes('review'); };
const LS = {
  get(k, d){ try { const v = localStorage.getItem(k); return v ? JSON.parse(v) : d; } catch (e) { return d; } },
  set(k, v){ try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} }
};
let ORDER = LS.get('fx9order', []);      // adresses des cameras, dans l'ordre voulu
let SEL = LS.get('fx9sel', {});          // adresse -> false si la camera est decochee
const isSel = c => SEL[c.host] !== false;
function ordered(){
  const idx = h => { const i = ORDER.indexOf(h); return i < 0 ? 1e6 : i; };
  return Object.values(S.cams).sort((a, b) => idx(a.host) - idx(b.host) || String(a.name).localeCompare(String(b.name), 'fr', {numeric: true}) || a.id - b.id);
}
function saveOrder(hosts){ ORDER = hosts; LS.set('fx9order', ORDER); paintAll(); }
function moveCam(srcId, dstId){
  const list = ordered().map(c => c.host), src = S.cams[srcId], dst = S.cams[dstId];
  if (!src || !dst || src === dst) return;
  const from = list.indexOf(src.host), dstIdx = list.indexOf(dst.host);
  list.splice(from, 1);
  const to = list.indexOf(dst.host);
  list.splice(from < dstIdx ? to + 1 : to, 0, src.host);   // vers la droite : apres la cible, vers la gauche : avant
  saveOrder(list);
}
function shiftCam(id, d){
  const list = ordered().map(c => c.host), i = list.indexOf(S.cams[id].host), j = i + d;
  if (j < 0 || j >= list.length) return;
  [list[i], list[j]] = [list[j], list[i]]; saveOrder(list);
}
function setSel(c, v){ SEL[c.host] = v; LS.set('fx9sel', SEL); paintAll(); }
function targets(){ return ordered().filter(c => c.conn === 'online' && (OP || isSel(c))); }
function globalToggle(){
  if (Object.keys(REC_BUSY).length) return;
  if (!S.control) { toast(OP ? 'Controle verrouille : demande de l\'activer sur l\'ordinateur' : 'Controle verrouille : active l\'interrupteur en haut a droite', false); return; }
  const t = targets();
  if (!t.length) { toast(OP ? 'Aucune camera en ligne' : 'Aucune camera selectionnee', false); return; }
  const action = t.some(c => isRecSt(c.state['P.Clip.Mediabox.Status'])) ? 'rec_stop' : 'rec_start';
  recCommand(OP ? 'all' : t.map(c => c.id), action);
}
const REC_BUSY = {};
async function recCommand(target, action){
  const ids = target === 'all' ? Object.keys(S.cams) : (Array.isArray(target) ? target.map(String) : [String(target)]);
  ids.forEach(i => { REC_BUSY[i] = true; }); paintAll();
  try { await send(target, action, null, action === 'rec_start' ? 'REC' : 'STOP'); }
  finally { ids.forEach(i => { delete REC_BUSY[i]; }); paintAll(); }
}

function toast(msg, ok){
  const d = document.createElement('div');
  d.className = 'toast ' + (ok ? 'ok' : 'ko');
  d.textContent = msg;
  $('#toasts').appendChild(d);
  setTimeout(() => d.remove(), ok ? 4000 : 8000);
}

async function post(path, body){
  const r = await fetch(path, {method:'POST', headers:{'Content-Type':'application/json','X-FX9':'1'}, body:JSON.stringify(body)});
  let j = {}; try { j = await r.json(); } catch(e) {}
  return {status:r.status, body:j};
}

async function send(cam, action, value, label){
  try {
    const r = await post('/api/cmd', {cam, action, value});
    const res = r.body.results;
    if (!res) { toast(OP && r.status === 403 ? 'Refuse : controle verrouille ou partage en pause' : (r.body.error || ('Erreur HTTP ' + r.status)), false); return; }
    if (res.length > 1 && res.every(x => x.ok)) { toast(label + ' envoye a ' + res.length + ' cameras', true); return; }
    res.forEach(x => {
      const c = S.cams[x.cam], rs = x.readback && x.readback['P.Clip.Mediabox.Status'];
      if (c && rs !== undefined) c.state['P.Clip.Mediabox.Status'] = rs;
    });
    res.forEach(x => {
      let txt = x.name + ' : ' + label + ' ';
      if (x.ok) {
        const back = Object.values(x.readback || {}).map(v => JSON.stringify(cv(v))).join(' / ');
        txt += 'envoye' + (back ? ' (lu : ' + back + ')' : '') + (x.note ? ' [' + x.note + ']' : '');
      } else txt += 'refuse : ' + x.error;
      toast(txt, x.ok);
    });
  } catch(e) { toast('Erreur reseau : ' + e, false); }
}

function fmtMinutes(m){
  if (typeof m !== 'number' || m <= 0) return 'vide';
  return Math.floor(m/60) + ' h ' + String(m % 60).padStart(2,'0');
}

// Storage.Media.AvailableSize est en octets (releve sur une vraie FX9 : 160121750000 pour environ 160 Go).
const SIZE_UNIT_TO_GO = 1e-9;
function fmtGo(n){
  const g = n * SIZE_UNIT_TO_GO;
  return (g >= 100 ? Math.round(g) : Math.round(g * 10) / 10) + ' Go';
}
function fmtSpace(av, tot){
  if (!av || typeof av !== 'object') return '-';
  const parts = [];
  Object.keys(av).sort().forEach(k => {
    const a = av[k];
    if (typeof a !== 'number' || a < 0) return;
    const t = tot && typeof tot === 'object' ? tot[k] : null;
    const lab = k.replace('media.', 'S');
    if (typeof t === 'number' && t > 0 && t >= a) parts.push(lab + ' ' + fmtGo(a) + ' restants, ' + fmtGo(t - a) + ' utilises');
    else if (a > 0) parts.push(lab + ' ' + fmtGo(a) + ' restants');
  });
  return parts.length ? parts.join(' | ') : '-';
}

function cardHtml(c){
  return `
  <div class="top">
    <input type="checkbox" class="sel" data-c="sel" title="Camera incluse dans REC / STOP de la selection">
    <span class="pos" data-f="pos">-</span>
    <span class="dot" data-f="dot"></span>
    <div><div><span class="name" data-f="name" title="Cliquer pour renommer"></span></div><div class="host" data-f="host"></div></div>
    <span class="spacer"></span>
    <span class="mv"><button data-a="mv_l" title="Decaler vers le debut">&lsaquo;</button><button data-a="mv_r" title="Decaler vers la fin">&rsaquo;</button><span class="grip" draggable="true" title="Glisser pour deplacer">&#10303;</span></span>
    <span class="badge" data-f="rec">-</span>
  </div>
  <div class="err" data-f="err"></div>
  <div class="tc" data-f="tc">--:--:--:--</div>
  <div class="row">
    <button class="rec big" data-a="rec_toggle" data-f="rectoggle">REC</button>
    <span class="meta"><span>Clip <b data-f="clip">-</b></span><span><b data-f="fps">-</b> fps</span></span>
  </div>
  <div class="meta">
    <span>Format <b data-f="scan">-</b></span><span>Gamma <b data-f="gamma">-</b></span><span>LUT <b data-f="lut">-</b></span>
    <span>Iris <b data-f="iris">-</b></span><span>EI <b data-f="ei">-</b></span><span>Gain <b data-f="db">-</b></span><span>Base <b data-f="base">-</b></span>
  </div>
  <div class="meta"><span>Obturateur <b data-f="shutcur">-</b></span><span>Media <b data-f="media">-</b></span><span>Espace <b data-f="space">-</b></span><span>Alim. <b data-f="power">-</b></span>
    <span class="audio" data-f="audio"><i></i><i></i><i></i><i></i></span></div>
  <div class="ctl">
    <label>ISO</label>
    <div class="v"><span class="cur" data-f="isocur">-</span><select data-c="iso"></select><span class="lockic" data-f="l_iso"></span></div>

    <label>Blancs</label>
    <div class="v"><span class="cur" data-f="kcur">-</span>
      <button data-a="k_m">-100</button><button data-a="k_p">+100</button>
      <input type="number" data-c="k" min="2000" max="15000" step="50"><button data-a="k_set">K</button>
      <button data-a="awb">AWB</button><span class="lockic" data-f="l_wb"></span></div>

    <label>Tint</label>
    <div class="v"><span class="cur" data-f="tintcur">-</span><button data-a="t_m">-1</button><button data-a="t_p">+1</button><span class="lockic" data-f="l_tint"></span></div>

    <label>ND</label>
    <div class="v"><span class="cur" data-f="ndcur">-</span>
      <label style="display:flex;gap:4px;align-items:center;color:var(--txt)"><input type="checkbox" data-c="nden"> actif</label>
      <select data-c="ndval"></select><span class="lockic" data-f="l_nd"></span></div>
  </div>
  <details><summary>Valeurs brutes</summary><pre data-f="raw"></pre></details>`;
}

const shutMode = st => {
  const ecs = cv(st['Camera.Shutter.ECS.Enabled']), en = cv(st['Camera.Shutter.Enabled']);
  if (ecs === true) return 'ECS';
  if (en === false) return 'Off';
  return cv(st['Camera.Shutter.Mode']) || null;
};

function startRename(id, span){
  const cam = S.cams[id]; if (!cam) return;
  const inp = document.createElement('input');
  inp.className = 'nameedit'; inp.value = cam.name; inp.maxLength = 30;
  span.replaceWith(inp); inp.focus(); inp.select();
  let done = false;
  const finish = async save => {
    if (done) return; done = true;
    const v = inp.value.trim();
    inp.replaceWith(span);
    if (save && v !== cam.name) {
      const r = await post('/api/rename', {cam: id, name: v});
      if (r.status !== 200) toast('Renommage impossible', false);
    }
  };
  inp.addEventListener('keydown', e => { if (e.key === 'Enter') finish(true); else if (e.key === 'Escape') finish(false); });
  inp.addEventListener('blur', () => finish(true));
}

function ensureCard(c){
  let el = document.getElementById('cam' + c.id);
  if (el) return el;
  $('#empty') && $('#empty').remove();
  el = document.createElement('div');
  el.className = 'card'; el.id = 'cam' + c.id;
  el.innerHTML = cardHtml(c);
  $('#grid').appendChild(el);
  const iso = $('[data-c=iso]', el);
  iso.innerHTML = ISO_LIST.map(v => `<option value="${v}">${v}</option>`).join('');
  iso.addEventListener('change', () => { send(c.id, 'iso', +iso.value, 'ISO ' + iso.value); iso.blur(); });
  const nd = $('[data-c=ndval]', el);
  nd.innerHTML = ND_LIST.map(v => `<option value="${v}">1/${v}</option>`).join('');
  nd.addEventListener('change', () => { send(c.id, 'nd_value', +nd.value, 'ND 1/' + nd.value); nd.blur(); });
  $('[data-c=nden]', el).addEventListener('change', e => { send(c.id, 'nd_enabled', e.target.checked, e.target.checked ? 'ND actif' : 'ND coupe'); e.target.blur(); });
  $('[data-c=sel]', el).addEventListener('change', e => { setSel(S.cams[c.id], e.target.checked); e.target.blur(); });
  el.addEventListener('click', ev => {
    if (!OP && ev.target.matches('[data-f=name]')) { startRename(c.id, ev.target); return; }
    const b = ev.target.closest('button[data-a]'); if (!b) return;
    const cam = S.cams[c.id], st = cam.state, a = b.dataset.a;
    const kNow = cv(st['Camera.WhiteBalance.ColorTemperature.CurrentValue']);
    const tNow = cv(st['Camera.WhiteBalance.Tint.CurrentValue']);
    if (a === 'mv_l') shiftCam(c.id, -1);
    else if (a === 'mv_r') shiftCam(c.id, 1);
    else if (a === 'rec_toggle') {
      if (REC_BUSY[c.id]) return;
      recCommand(c.id, isRecSt(st['P.Clip.Mediabox.Status']) ? 'rec_stop' : 'rec_start');
    }
    else if (a === 'awb') { if (confirm(cam.name + ' : lancer la balance des blancs automatique ? (carte blanche devant la camera)')) send(c.id, 'awb', null, 'AWB'); }
    else if (a === 'k_m' && typeof kNow === 'number') send(c.id, 'kelvin', kNow - 100, (kNow - 100) + ' K');
    else if (a === 'k_p' && typeof kNow === 'number') send(c.id, 'kelvin', kNow + 100, (kNow + 100) + ' K');
    else if (a === 'k_set') { const v = $('[data-c=k]', el).value; send(c.id, 'kelvin', +v, v + ' K'); }
    else if (a === 't_m' && typeof tNow === 'number') send(c.id, 'tint', tNow - 1, 'tint ' + (tNow - 1));
    else if (a === 't_p' && typeof tNow === 'number') send(c.id, 'tint', tNow + 1, 'tint ' + (tNow + 1));
  });
  return el;
}

const setText = (el, f, t) => { const n = $('[data-f=' + f + ']', el); if (n && n.textContent !== String(t)) n.textContent = t; };
const setVal = (n, v) => { if (n && document.activeElement !== n && String(n.value) !== String(v)) n.value = v; };

function paint(id){
  const c = S.cams[id]; if (!c) return;
  const el = ensureCard(c), st = c.state, lk = c.status;
  const locked = k => lk[k] === 'Locked';
  const on = c.conn === 'online';
  const rec = String(st['P.Clip.Mediabox.Status'] || '');
  const isRec = isRecSt(rec);
  el.classList.toggle('recording', isRec);
  el.classList.toggle('unsel', !isSel(c));
  { const cb = $('[data-c=sel]', el); if (cb.checked !== isSel(c)) cb.checked = isSel(c); }
  $('[data-f=dot]', el).className = 'dot ' + c.conn;
  setText(el, 'name', c.name); setText(el, 'host', c.host);
  setText(el, 'err', c.conn === 'online' ? '' : (c.conn === 'connecting' ? 'connexion en cours...' : 'hors ligne : ' + c.error));
  const badge = $('[data-f=rec]', el); badge.textContent = rec || '-'; badge.classList.toggle('rec', isRec);
  setText(el, 'tc', st['P.Clip.Mediabox.TimeCode.Value'] || '--:--:--:--');
  setText(el, 'clip', st['P.Clip.Mediabox.ClipName'] || '-');
  setText(el, 'fps', st['P.Clip.Mediabox.Video.Format.FrameRate'] || '-');
  setText(el, 'scan', cv(st['Video.Format.ImagerScanMode']) || '-');
  setText(el, 'gamma', st['Paint.Gamma.Type'] || '-');
  setText(el, 'lut', cv(st['Video.MLUT.PresetLUT.Value']) || '-');
  const f = cv(st['Camera.Iris.FValue']);
  setText(el, 'iris', (typeof f === 'number' && f > 0) ? 'F' + f : 'n/d');
  setText(el, 'ei', cv(st['Video.EIGain.Value']) ?? '-');
  setText(el, 'db', (cv(st['Camera.Gain.dBCurrentNumValue']) ?? '-') + ' dB');
  setText(el, 'base', cv(st['Camera.Gain.BaseISO.Value']) ?? '-');
  const m = st['Storage.Media.AvailableTime'];
  setText(el, 'media', m ? Object.keys(m).sort().map(k => k.replace('media.', 'S') + ' ' + fmtMinutes(m[k])).join(' | ') : '-');
  setText(el, 'space', fmtSpace(st['Storage.Media.AvailableSize'], st['Storage.Media.TotalSize']));
  const pct = st['System.Battery.Active.Remain.Percentage'], volt = st['System.Battery.Active.Remain.Voltage'];
  setText(el, 'power', (typeof pct === 'number' && pct >= 0 ? pct + ' %' : 'secteur / DC') + (typeof volt === 'number' ? ' ' + volt.toFixed(1) + ' V' : ''));
  const lv = st['Output.Audio.Level'];
  if (lv) {
    el._amax = Math.max(el._amax || 4, ...Object.values(lv));
    const bars = $('[data-f=audio]', el).children;
    ['ch.1','ch.2','ch.3','ch.4'].forEach((k, i) => { bars[i].style.height = Math.max(2, 26 * (lv[k] || 0) / el._amax) + 'px'; bars[i].title = k + ' : ' + (lv[k] ?? '-'); });
  }
  // ISO
  const iso = cv(st['Camera.Gain.ISOCurrentNumValue']);
  setText(el, 'isocur', iso ?? '-');
  const isoSel = $('[data-c=iso]', el);
  if (typeof iso === 'number' && ![...isoSel.options].some(o => +o.value === iso)) {
    const o = new Option(String(iso), iso); isoSel.add(o); [...isoSel.options].sort((a,b) => a.value - b.value).forEach(x => isoSel.add(x));
  }
  setVal(isoSel, iso);
  // obturateur
  const mode = shutMode(st), sv = st['Camera.Shutter.Value'];
  let shutTxt = '-';
  if (mode === 'Off') shutTxt = 'coupe';
  else if (mode === 'ECS') { const ev = cv(st['Camera.Shutter.ECS.Value']); shutTxt = typeof ev === 'number' ? 'ECS ' + (ev / 1000).toFixed(2) + ' Hz' : 'ECS'; }
  else if (sv) shutTxt = mode === 'Angle' ? sv + ' deg' : sv;
  setText(el, 'shutcur', shutTxt);
  // WB
  const k = cv(st['Camera.WhiteBalance.ColorTemperature.CurrentValue']), t = cv(st['Camera.WhiteBalance.Tint.CurrentValue']);
  setText(el, 'kcur', (k ?? '-') + ' K  ' + (st['Camera.WhiteBalance.Mode'] || ''));
  setVal($('[data-c=k]', el), k ?? '');
  setText(el, 'tintcur', t ?? '-');
  // ND
  const nden = cv(st['Camera.NDFilter.Enabled']), ndv = cv(st['Camera.NDFilter.Value']);
  setText(el, 'ndcur', nden ? 'ND 1/' + ndv : 'clair');
  $('[data-c=nden]', el).checked = !!nden;
  const ndSel = $('[data-c=ndval]', el);
  if (typeof ndv === 'number' && ![...ndSel.options].some(o => +o.value === ndv)) ndSel.add(new Option('1/' + ndv, ndv));
  setVal(ndSel, ndv);
  // verrouillages et droits
  const can = key => !OP && S.control && on && !locked(key);
  const dis = (sel, v) => el.querySelectorAll(sel).forEach(n => n.disabled = v);
  dis('[data-a=rec_toggle]', !(S.control && on) || !!REC_BUSY[id]);
  const tg = $('[data-f=rectoggle]', el), tgTxt = REC_BUSY[id] ? '...' : (isRec ? 'STOP' : 'REC');
  if (tg.textContent !== tgTxt) tg.textContent = tgTxt;
  tg.classList.toggle('rec', !isRec);
  dis('[data-c=iso]', !can('Camera.Gain.Mode'));
  dis('[data-c=k],[data-a=k_m],[data-a=k_p],[data-a=k_set]', !can('Camera.WhiteBalance.ColorTemperature.CurrentValue'));
  dis('[data-a=awb]', OP || !(S.control && on));
  dis('[data-a=t_m],[data-a=t_p]', !can('Camera.WhiteBalance.Tint.CurrentValue'));
  dis('[data-c=nden]', !can('Camera.NDFilter.Enabled'));
  dis('[data-c=ndval]', !can('Camera.NDFilter.Value'));
  const L = (f, bad, txt) => setText(el, f, bad ? txt : '');
  L('l_iso', locked('Camera.Gain.Mode'), 'verrouille par la camera');
  L('l_wb', locked('Camera.WhiteBalance.ColorTemperature.CurrentValue'), 'verrouille par la camera');
  L('l_tint', locked('Camera.WhiteBalance.Tint.CurrentValue'), 'verrouille par la camera');
  L('l_nd', locked('Camera.NDFilter.Value') && !nden, 'valeur verrouillee (ND clair)');
  const det = el.querySelector('details');
  if (det.open) $('[data-f=raw]', el).textContent = JSON.stringify({etat: st, verrous: lk}, null, 1);
  schedCmp();
}

function paintAll(){
  Object.keys(S.cams).forEach(paint);
  ordered().forEach((c, i) => { const el = document.getElementById('cam' + c.id); if (el) { el.style.order = i; setText(el, 'pos', i + 1); } });
  summary();
  const box = $('#ctl'); box.checked = S.control;
  $('#ctltxt').textContent = S.control ? 'Controle ACTIVE (les commandes partent)' : 'Controle verrouille (lecture seule)';
  $('#lockbox').classList.toggle('on', S.control);
  const online = Object.values(S.cams).filter(c => c.conn === 'online').length;
  updateGlobal();
  paintConn();
}

let padCamsHtml = '', padBtnsHtml = '';
const assignName = (c, n) => {
  const a = cv(c.state['Button.Assign']); if (!a || typeof a !== 'object') return null;
  let e = a['Assignable.' + n]; e = cv(e);
  return Array.isArray(e) ? String(e[0]) : (typeof e === 'string' ? e : null);
};
function paintPad(){
  if (VIEW !== 'pad') return;
  const chips = ordered().map(c => {
    const on = c.conn === 'online', rec = on && isRecSt(c.state['P.Clip.Mediabox.Status']);
    return '<button class="chip' + (rec ? ' rec' : '') + (!isSel(c) ? ' unsel' : '') + '" data-id="' + c.id + '"><span class="dot ' + c.conn + '"></span>' + esc(c.name) + (rec ? ' REC' : '') + (on ? '' : ' (hors ligne)') + '</button>';
  }).join('');
  if (chips !== padCamsHtml) { padCamsHtml = chips; $('#padcams').innerHTML = chips; }
  const t = targets();
  let btns = '';
  for (let n = 1; n <= 10; n++) {
    const names = t.map(c => assignName(c, n));
    const known = names.filter(x => x !== null), uniq = [...new Set(known)];
    const nothing = known.length > 0 && uniq.every(x => x === 'Off');
    const label = !known.length ? '' : (uniq.length === 1 ? uniq[0] : 'differents selon la camera');
    const tip = t.map((c, i) => c.name + ' : ' + (names[i] === null ? 'inconnu' : names[i])).join('\n');
    btns += '<button class="ab' + (uniq.length > 1 ? ' mix' : '') + (nothing ? ' none' : '') + '" data-n="' + n + '" title="' + esc(tip) + '"><span class="n">' + n + '</span><span class="nm">' + esc(label) + '</span></button>';
  }
  if (btns !== padBtnsHtml) { padBtnsHtml = btns; $('#padbtns').innerHTML = btns; }
}
const ASSIGN_LOCK = {};
function pressAssign(n){
  if (ASSIGN_LOCK[n]) return;
  if (!S.control) { toast('Controle verrouille : active l\'interrupteur en haut a droite', false); return; }
  const t = targets();
  if (!t.length) { toast('Aucune camera en ligne dans la liste', false); return; }
  const names = t.map(c => assignName(c, n)).filter(x => x !== null);
  if (names.length && names.every(x => x === 'Off')) { toast('Bouton ' + n + ' : aucune fonction (Off) sur ces cameras', false); return; }
  ASSIGN_LOCK[n] = true; setTimeout(() => { delete ASSIGN_LOCK[n]; }, 600);
  const el = document.querySelector('.ab[data-n="' + n + '"]');
  if (el) { el.classList.add('pressed'); setTimeout(() => el.classList.remove('pressed'), 250); }
  send(t.map(c => c.id), 'assign', n, 'ASSIGN ' + n);
}
function updateGlobal(){
  const t = targets(), busy = Object.keys(REC_BUSY).length > 0;
  const anyRec = t.some(c => isRecSt(c.state['P.Clip.Mediabox.Status']));
  const ab = $('#allrec'); ab.disabled = !S.control || !t.length || busy;
  ab.dataset.mode = anyRec ? 'stop' : 'rec';
  const label = OP
    ? (busy ? '...' : (!S.control ? 'VERROUILLE' : (!t.length ? 'Aucune camera en ligne' : (anyRec ? 'STOP' : 'REC') + ' (' + t.length + ' cam)')))
    : (busy ? '...' : (!t.length ? 'Aucune camera choisie' : (anyRec ? 'STOP' : 'REC') + ' selection (' + t.length + ')'));
  if (ab.textContent !== label) ab.textContent = label;
  ab.classList.toggle('rec', !anyRec);
  const pr = $('#padrec'); pr.disabled = ab.disabled; pr.classList.toggle('rec', !anyRec);
  if (pr.textContent !== label) pr.textContent = label;
  paintPad();
}

function emptyMsg(){
  const e = $('#empty'); if (!e) return;
  const nets = (S.scan.nets || []).join(', ');
  e.textContent = S.scan.running ? 'Recherche des cameras sur ' + nets + '...'
    : (S.scan.error ? 'Recherche impossible : ' + S.scan.error
    : 'Aucune camera trouvee' + (nets ? ' sur ' + nets : '') + '. Verifie le reseau, ou relance avec --scan 192.168.X.0/24 ou l\'adresse IP de la camera.');
}

function summary(){
  emptyMsg();
  const sb = $('#scan'); sb.disabled = !!S.scan.running; sb.textContent = S.scan.running ? 'Recherche...' : 'Chercher des cameras';
  const cams = Object.values(S.cams);
  const online = cams.filter(c => c.conn === 'online').length;
  const rec = cams.filter(c => isRecSt(c.state['P.Clip.Mediabox.Status'])).length;
  $('#summary').textContent = online + ' / ' + cams.length + ' en ligne, ' + rec + ' en enregistrement';
}

let dirty = new Set(), pending = false;
function mark(id){
  dirty.add(id);
  if (!pending) { pending = true; requestAnimationFrame(() => { pending = false; dirty.forEach(paint); dirty.clear(); summary(); updateGlobal(); }); }
}

function handle(m){
  if (m.t === 'snap') { S.control = m.control; S.scan = m.scan || S.scan; S.cams = {}; m.cams.forEach(c => S.cams[c.id] = c); paintAll(); return; }
  if (m.t === 'cam') { S.cams[m.cam.id] = m.cam; paint(m.cam.id); paintAll(); return; }
  if (m.t === 'camdel') { delete S.cams[m.id]; const el = document.getElementById('cam' + m.id); if (el) el.remove(); paintAll(); return; }
  if (m.t === 'scan') {
    const was = S.scan.running; S.scan = m; summary();
    if (was && !m.running) {
      if (m.error) toast('Recherche impossible : ' + m.error, false);
      else if (m.found) toast(m.found + ' camera(s) trouvee(s)', true);
      else if (Object.keys(S.cams).length) toast('Aucune nouvelle camera trouvee', true);
    }
    return;
  }
  if (m.t === 'control') { S.control = m.enabled; paintAll(); return; }
  const c = S.cams[m.id]; if (!c) return;
  if (m.t === 'upd') Object.assign(c.state, m.set);
  else if (m.t === 'status') Object.assign(c.status, m.set);
  else if (m.t === 'conn') { c.conn = m.conn; c.error = m.error; paintAll(); return; }
  else if (m.t === 'name') c.name = m.name;
  mark(m.id);
}


// ---- onglet Reglages : les cameras cote a cote, differences en evidence
let VIEW = 'cams';
const yn = v => v === true ? 'oui' : v === false ? 'non' : v;
const g = (st, k) => cv(st[k]);
const CMP_ROWS = [
  ['Enregistrement'],
  ['Mode capteur', st => g(st, 'Video.Format.ImagerScanMode')],
  ['Cadence', st => g(st, 'P.Clip.Mediabox.Video.Format.FrameRate')],
  ['Codec', st => g(st, 'P.Clip.Mediabox.Video.Format.Encoding')],
  ['Resolution', st => { const w = g(st, 'P.Clip.Mediabox.Video.Format.Width'), h = g(st, 'P.Clip.Mediabox.Video.Format.Height'); return (w && h) ? w + ' x ' + h : undefined; }],
  ['Debit', st => g(st, 'P.Clip.Mediabox.Video.Format.BitRate.Value')],
  ['Chroma', st => g(st, 'P.Clip.Mediabox.Video.Format.Chroma.Subsampling')],
  ['Balayage', st => g(st, 'P.Clip.Mediabox.Video.Format.Scanning.Format')],
  ['Mode d\'enregistrement', st => g(st, 'P.Clip.Mediabox.Mode')],
  ['Slow & Quick', st => yn(g(st, 'Camera.SlowAndQuickMotion.Enabled'))],
  ['Simul rec', st => { const e = g(st, 'P.Clip.Mediabox.SimulRec.Enabled'); return e === undefined ? undefined : (e ? 'oui ' + (g(st, 'P.Clip.Mediabox.SimulRec.Mode') || '') : 'non'); }],
  ['Type de timecode', st => g(st, 'P.Clip.Mediabox.TimeCode.Type')],
  ['Image'],
  ['Mode de prise de vue', st => g(st, 'Camera.ShootingMode')],
  ['Gamut', st => g(st, 'Camera.ShootingMode.Cinema.ColorGamut.Value')],
  ['Gamma', st => g(st, 'Paint.Gamma.Type')],
  ['Valeur de gamma', st => g(st, 'Paint.Gamma.Value')],
  ['Gamma HDR', st => g(st, 'Paint.Gamma.HDR.Value')],
  ['Affichage cible', st => g(st, 'Camera.ShootingMode.TargetDisplay')],
  ['LUT moniteur', st => g(st, 'Video.MLUT.PresetLUT.Value')],
  ['Barres de couleur', st => yn(g(st, 'Camera.ColorBar.Enabled'))],
  ['Exposition'],
  ['Base ISO', st => g(st, 'Camera.Gain.BaseISO.Value')],
  ['Sensibilite de base', st => g(st, 'Camera.Gain.BaseSensitivity.Value')],
  ['Gain (mode)', st => g(st, 'Camera.Gain.Mode')],
  ['ISO', st => g(st, 'Camera.Gain.ISOCurrentNumValue')],
  ['EI', st => g(st, 'Video.EIGain.Value')],
  ['Gain en dB', st => g(st, 'Camera.Gain.dBCurrentNumValue')],
  ['Gain auto', st => g(st, 'Camera.Gain.SettingMethod')],
  ['Iris (mode)', st => g(st, 'Camera.Iris.SettingMethod')],
  ['Iris', st => { const f = g(st, 'Camera.Iris.FValue'); return (typeof f === 'number' && f > 0) ? 'F' + f : undefined; }],
  ['ND (mode)', st => g(st, 'Camera.NDFilter.SettingMethod')],
  ['ND', st => { const e = g(st, 'Camera.NDFilter.Enabled'); return e === undefined ? undefined : (e ? '1/' + g(st, 'Camera.NDFilter.Value') : 'clair'); }],
  ['Obturateur (mode)', st => shutMode(st)],
  ['Obturateur', st => {
    const m = shutMode(st), sv = st['Camera.Shutter.Value'];
    if (m === 'Off') return 'coupe';
    if (m === 'ECS') { const ev = g(st, 'Camera.Shutter.ECS.Value'); return typeof ev === 'number' ? 'ECS ' + (ev / 1000).toFixed(2) + ' Hz' : 'ECS'; }
    return sv ? (m === 'Angle' ? sv + ' deg' : sv) : undefined; }],
  ['Obturateur lent', st => yn(g(st, 'Camera.Shutter.Slow.Enabled'))],
  ['Obturateur auto', st => g(st, 'Camera.Shutter.SettingMethod')],
  ['Blancs'],
  ['Mode', st => g(st, 'Camera.WhiteBalance.Mode')],
  ['Temperature', st => { const k = g(st, 'Camera.WhiteBalance.ColorTemperature.CurrentValue'); return k === undefined ? undefined : k + ' K'; }],
  ['Tint', st => g(st, 'Camera.WhiteBalance.Tint.CurrentValue')],
  ['Blancs auto (ATW)', st => g(st, 'Camera.WhiteBalance.SettingMethod')],
  ['Optique'],
  ['Monture', st => g(st, 'Camera.Lens.Mount')],
  ['Mise au point', st => g(st, 'Camera.Focus.SettingMethod')],
];
const esc = t => String(t).replace(/[&<>"]/g, ch => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}[ch]));
let cmpPending = false;
function schedCmp(){ if (VIEW === 'cmp' && !cmpPending) { cmpPending = true; setTimeout(() => { cmpPending = false; paintCmp(); }, 300); } }
function paintCmp(){
  const cams = ordered();
  const live = cams.filter(c => c.conn === 'online');
  const only = $('#onlydiff').checked;
  let html = '<tr><th>Reglage</th>' + cams.map(c => '<th>' + esc(c.name) + '<div class="host">' + esc(c.host) + (c.conn === 'online' ? '' : ' (hors ligne)') + '</div></th>').join('') + '</tr>';
  let nDiff = 0, nRows = 0, pendingGrp = null, grpShown = false;
  for (const row of CMP_ROWS) {
    if (row.length === 1) { pendingGrp = row[0]; grpShown = false; continue; }
    const vals = cams.map(c => { try { const v = row[1](c.state); return (v === undefined || v === null || v === '') ? null : String(v); } catch (e) { return null; } });
    const seen = new Set(live.map(c => vals[cams.indexOf(c)]).filter(v => v !== null));
    const missing = live.some(c => vals[cams.indexOf(c)] === null) && seen.size > 0;
    if (seen.size === 0) continue;                    // aucune camera ne connait ce reglage : on ne l'affiche pas
    const diff = live.length > 1 && (seen.size > 1 || missing);
    nRows++; if (diff) nDiff++;
    if (only && !diff) continue;
    if (!grpShown) { html += '<tr class="grp"><td colspan="' + (cams.length + 1) + '">' + esc(pendingGrp) + '</td></tr>'; grpShown = true; }
    html += '<tr class="' + (diff ? 'diff' : 'same') + '"><td class="lab">' + esc(row[0]) + '</td>' +
      vals.map(v => v === null ? '<td class="nd">n/d</td>' : '<td>' + esc(v) + '</td>').join('') + '</tr>';
  }
  $('#cmptable').innerHTML = html;
  $('#cmpinfo').textContent = live.length < 2 ? 'Il faut au moins 2 cameras en ligne pour comparer.' :
    (nDiff ? nDiff + ' difference(s) sur ' + nRows + ' reglages (en orange).' : 'Aucune difference sur ' + nRows + ' reglages.');
}
function setView(v){
  VIEW = v;
  $('#grid').hidden = v !== 'cams'; $('#cmp').hidden = v !== 'cmp'; $('#pad').hidden = v !== 'pad'; $('#conn').hidden = v !== 'conn';
  if (v !== 'conn') LS.set('fx9view', v);
  document.querySelectorAll('#tabs button').forEach(b => b.classList.toggle('on', b.dataset.view === v));
  if (v === 'cmp') paintCmp();
  $('#hint1').hidden = v === 'pad' || v === 'conn'; $('#hint2').hidden = v !== 'pad';
  if (v === 'conn') { connHtml = ''; paintConn(); loadConn(); }
  if (v === 'pad') { padCamsHtml = padBtnsHtml = ''; paintPad(); }
}
$('#tabs').addEventListener('click', e => { const b = e.target.closest('button[data-view]'); if (b) setView(b.dataset.view); });
$('#onlydiff').addEventListener('change', paintCmp);

// ---- onglet Connexions : identifiants et adresses des cameras
let connHtml = '', retireId = null, retireTimer = null;
function paintConn(){
  if (OP || VIEW !== 'conn') return;
  const html = ordered().map(c => '<tr><td>' + esc(c.name) + '</td><td>' + esc(c.host) + '</td><td><span class="dot ' + c.conn + '"></span> ' +
    (c.conn === 'online' ? 'en ligne' : c.conn === 'connecting' ? 'connexion...' : 'hors ligne') + '</td><td class="err">' + (c.conn === 'online' ? '' : esc(c.error || '')) +
    '</td><td><button data-rm="' + c.id + '">' + (retireId === c.id ? 'Confirmer' : 'Retirer') + '</button></td></tr>').join('') ||
    '<tr><td class="err">Aucune camera. Ajoute une adresse ou lance la recherche.</td></tr>';
  if (html !== connHtml) { connHtml = html; $('#ctable').innerHTML = html; }
}
async function loadConn(){
  if (OP) return;
  try {
    const j = await (await fetch('/api/config')).json();
    if (document.activeElement !== $('#cuser')) $('#cuser').value = j.user || '';
    $('#cremember').checked = !!j.remember;
    const n = $('#cnote');
    n.textContent = j.has_password ? 'Mot de passe renseigne. Laisse le champ vide pour le garder, ou saisis-en un nouveau.' : 'Mot de passe non renseigne : les cameras ne peuvent pas se connecter.';
    n.classList.toggle('bad', !j.has_password);
    return j;
  } catch (e) {}
}
$('#csave').addEventListener('click', async () => {
  const r = await post('/api/credentials', {user: $('#cuser').value, password: $('#cpwd').value, remember: $('#cremember').checked});
  if (r.status === 200) { $('#cpwd').value = ''; toast('Identifiants enregistres', true); loadConn(); }
  else toast(r.body.error || 'Enregistrement impossible', false);
});
$('#cadd').addEventListener('click', async () => {
  const r = await post('/api/camera/add', {host: $('#chost').value, name: $('#cname').value});
  if (r.status === 200) { $('#chost').value = ''; $('#cname').value = ''; toast('Camera ajoutee', true); }
  else toast(r.body.error || 'Ajout impossible', false);
});
$('#chost').addEventListener('keydown', e => { if (e.key === 'Enter') $('#cadd').click(); });
$('#cscan').addEventListener('click', () => $('#scan').click());
$('#ctable').addEventListener('click', async e => {
  const b = e.target.closest('button[data-rm]'); if (!b) return;
  const id = +b.dataset.rm;
  if (retireId !== id) { retireId = id; clearTimeout(retireTimer); retireTimer = setTimeout(() => { retireId = null; connHtml = ''; paintConn(); }, 3000); connHtml = ''; paintConn(); return; }
  retireId = null; clearTimeout(retireTimer);
  const r = await post('/api/camera/remove', {cam: id});
  if (r.status === 200) toast('Camera retiree de la liste', true); else toast('Retrait impossible', false);
});
$('#padcams').addEventListener('click', e => {
  const b = e.target.closest('button[data-id]'); if (!b) return;
  const c = S.cams[b.dataset.id]; if (c) setSel(c, !isSel(c));
  b.blur();
});
$('#padbtns').addEventListener('click', e => {
  const b = e.target.closest('button[data-n]'); if (!b) return;
  pressAssign(+b.dataset.n); b.blur();
});
$('#padrec').addEventListener('click', e => { globalToggle(); e.target.blur(); });
{ const v0 = LS.get('fx9view', 'cams'); if (v0 === 'pad' && !OP) setView('pad'); else if (v0 === 'cmp') setView('cmp'); }

const es = new EventSource('/events');
es.onmessage = e => handle(JSON.parse(e.data));
es.onerror = () => { $('#summary').textContent = 'connexion au programme perdue, nouvelle tentative...'; };

$('#ctl').addEventListener('change', async e => {
  const want = e.target.checked;
  const r = await post('/api/control', {enabled: want});
  if (r.status !== 200) { e.target.checked = !want; toast('Impossible de changer le mode controle', false); }
});
$('#allrec').addEventListener('click', globalToggle);
async function loadShare(){
  if (OP) return;
  try {
    const j = await (await fetch('/api/share')).json();
    if (!j.listening) return;
    const box = $('#sharebox'); box.hidden = false;
    $('#shareon').checked = j.on; box.classList.toggle('off', !j.on);
    const first = (j.urls[0] || '').replace('http://', '').replace(/\/$/, '');
    $('#sharetxt').textContent = j.on ? 'Chef op : ' + first + '  code ' + j.pin : 'Partage en pause';
    box.title = 'Adresses : ' + j.urls.join('  ') + '   Code : ' + j.pin;
  } catch (e) {}
}
$('#shareon').addEventListener('change', async e => {
  const r = await post('/api/share', {on: e.target.checked});
  if (r.status !== 200) toast('Impossible de changer le partage', false);
  loadShare();
});
loadShare();
if (!OP) loadConn().then(j => { if (j && !j.has_password && VIEW !== 'conn') setView('conn'); });
$('#selall').addEventListener('click', () => { Object.values(S.cams).forEach(c => { SEL[c.host] = true; }); LS.set('fx9sel', SEL); paintAll(); });
$('#selnone').addEventListener('click', () => { Object.values(S.cams).forEach(c => { SEL[c.host] = false; }); LS.set('fx9sel', SEL); paintAll(); });
$('#sortname').addEventListener('click', () => saveOrder([]));

// ---- raccourcis clavier : Espace = REC / STOP de la selection, 1 a 9 = choisir une camera, A = toutes
const typing = t => !!t && (t.matches && t.matches('input,select,textarea') || t.isContentEditable);
document.addEventListener('keydown', e => {
  if (OP || e.metaKey || e.ctrlKey || e.altKey || typing(e.target)) return;
  if (e.code === 'Space') {
    e.preventDefault();
    if (e.repeat) return;
    if (e.target && e.target.tagName === 'BUTTON') e.target.blur();
    globalToggle();
  } else if (VIEW === 'pad' && /^[0-9]$/.test(e.key)) {
    if (!e.repeat) pressAssign(e.key === '0' ? 10 : +e.key);
  } else if (/^[1-9]$/.test(e.key)) {
    const c = ordered()[+e.key - 1]; if (c) setSel(c, !isSel(c));
  } else if (e.key === 'a' || e.key === 'A') { $('#selall').click(); }
});
document.addEventListener('keyup', e => { if (e.code === 'Space' && !typing(e.target)) e.preventDefault(); });

// ---- glisser-deposer pour changer l'ordre (par la poignee de chaque carte)
let dragId = null;
const clearDrop = () => document.querySelectorAll('.dropt').forEach(n => n.classList.remove('dropt'));
$('#grid').addEventListener('dragstart', e => {
  const grip = e.target.closest && e.target.closest('.grip'); if (!grip) return;
  const card = grip.closest('.card'); dragId = card.id.slice(3);
  e.dataTransfer.setData('text/plain', dragId); e.dataTransfer.effectAllowed = 'move';
  try { e.dataTransfer.setDragImage(card, 20, 20); } catch (x) {}
  card.classList.add('dragging');
});
$('#grid').addEventListener('dragend', () => { dragId = null; clearDrop(); document.querySelectorAll('.dragging').forEach(n => n.classList.remove('dragging')); });
$('#grid').addEventListener('dragover', e => {
  if (dragId === null) return; e.preventDefault();
  const card = e.target.closest('.card'); clearDrop(); if (card && card.id.slice(3) !== dragId) card.classList.add('dropt');
});
$('#grid').addEventListener('drop', e => {
  e.preventDefault(); const card = e.target.closest('.card');
  if (card && dragId !== null) moveCam(dragId, card.id.slice(3));
  dragId = null; clearDrop();
});
$('#scan').addEventListener('click', async () => {
  const r = await post('/api/scan', {});
  if (!r.body.started) toast('Recherche deja en cours, ou aucun reseau a explorer', false);
});
</script>
</body>
</html>
"""


# ----------------------------------------------------------------------------

def parse_cameras(specs):
    cams = []
    for spec in specs:
        if "=" in spec:
            name, host = spec.split("=", 1)
        else:
            name, host = "", spec
        host = host.strip()
        if not re.fullmatch(r"[A-Za-z0-9._-]+(:\d+)?", host):
            raise SystemExit("Adresse invalide : %r" % host)
        cams.append((clean_name(name), host))
    return cams


def parse_networks(specs):
    nets = []
    for spec in specs:
        try:
            net = ipaddress.ip_network(spec, strict=False)
        except ValueError:
            raise SystemExit("Reseau invalide : %r (exemple : 192.168.1.0/24)" % spec)
        if net.version != 4 or net.prefixlen < 22:
            raise SystemExit("Reseau trop grand ou non IPv4 : %s (minimum /22)" % spec)
        nets.append(net)
    return nets


def main():
    global HUB, LOOPBACK_ONLY
    ap = argparse.ArgumentParser(description="Interface web multicam pour Sony FX9")
    ap.add_argument("cameras", nargs="*", help='IP des cameras (facultatif), ex. 192.168.1.105 ou "Cam A=192.168.1.105"')
    ap.add_argument("--user", default=os.environ.get("FX9_USER"))
    ap.add_argument("--password", default=os.environ.get("FX9_PASS"))
    ap.add_argument("--scan", action="append", default=[], metavar="RESEAU",
                    help="reseau a explorer, ex. 192.168.1.0/24 (repetable). Defaut : reseau de cet ordinateur")
    ap.add_argument("--no-scan", action="store_true", help="ne pas chercher les cameras sur le reseau")
    ap.add_argument("--scan-port", type=int, default=80, help="port web des cameras (defaut 80)")
    ap.add_argument("--port", type=int, default=8765, help="port de la page web locale (defaut 8765)")
    ap.add_argument("--host", default="127.0.0.1", help="adresse d'ecoute (defaut 127.0.0.1 : cet ordinateur seulement)")
    ap.add_argument("--no-browser", action="store_true", help="ne pas ouvrir le navigateur automatiquement")
    ap.add_argument("--share", action="store_true", help="partager la page avec les autres appareils du reseau (chef op) : gros bouton REC / STOP, code d'acces")
    ap.add_argument("--pin", default=os.environ.get("FX9_PIN"), help="code d'acces du chef op (4 chiffres ou plus). Defaut : tire au hasard la premiere fois puis retenu")
    ap.add_argument("--enable-control", action="store_true", help="demarrer avec le controle deja active (deconseille)")
    args = ap.parse_args()
    cfg = Config()
    if args.no_scan and not args.cameras and not cfg.cameras:
        raise SystemExit("Avec --no-scan, donne au moins une adresse de camera.")

    # identifiants : ligne de commande ou variables d'environnement, sinon ceux retenus par l'onglet Connexions
    user = args.user or cfg.user or "admin"
    pwd = args.password or cfg.pwd or ""
    specs = [(None, h) for h in cfg.cameras] + parse_cameras(args.cameras)
    if args.pin and len(args.pin) < 4:
        raise SystemExit("Le code d'acces doit faire au moins 4 caracteres.")
    listen = args.host
    if args.share and listen in ("127.0.0.1", "localhost", "::1"):
        listen = "0.0.0.0"
    LOOPBACK_ONLY = listen in ("127.0.0.1", "localhost", "::1")

    journal = "fx9_multicam_journal_%s.log" % time.strftime("%Y%m%d")
    HUB = Hub(journal, cfg, user, pwd)
    SHARE["listening"], SHARE["on"], SHARE["port"] = (not LOOPBACK_ONLY), bool(args.share), args.port
    if SHARE["listening"]:
        HUB.config.ensure_share(args.pin)
        SHARE["urls"] = share_urls(args.port)
    HUB.scan_port = args.scan_port
    HUB.scan_nets = parse_networks(args.scan) if args.scan else local_networks()
    for name, host in specs:
        HUB.add_camera(host, name)
    if args.enable_control:
        HUB.set_control(True)

    server = Server((listen, args.port), Handler)
    url = "http://127.0.0.1:%d/" % args.port
    print("FX9 Multicam")
    if not pwd:
        print("Mot de passe des cameras non renseigne : a saisir dans l'onglet Connexions de la page.")
    for cam in HUB.cams:
        print("  %-10s %s" % (cam.name, cam.host))
    if not args.no_scan:
        print("Recherche des cameras sur : %s" % (", ".join(str(n) for n in HUB.scan_nets) or "aucun reseau detecte"))
    print("Page : %s   (Ctrl+C pour arreter)" % url)
    print("Controle : %s" % ("ACTIVE" if HUB.control else "verrouille, a activer dans la page"))
    if SHARE["listening"]:
        print("Partage chef op : %s" % ("ACTIF" if SHARE["on"] else "en pause (a activer dans la page)"))
        for u in SHARE["urls"]:
            print("  %s" % u)
        print("  Code d'acces : %s" % HUB.config.pin)
        print("  (cette page-ci reste reservee a cet ordinateur : %s)" % url)
    if not args.no_scan:
        HUB.start_scan()
    if not args.no_browser:
        threading.Timer(0.8, lambda: webbrowser.open(url)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nArret.")
    finally:
        for cam in HUB.cams:
            cam.stop.set()
        server.server_close()


if __name__ == "__main__":
    main()
