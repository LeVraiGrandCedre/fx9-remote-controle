#!/usr/bin/env python3
"""
fx9_raw.py
Outil de diagnostic : parle directement a UNE camera FX9, commande par commande, et note tout dans
fx9_raw_<date>.log (a m'envoyer tel quel). Il reutilise la connexion de fx9_multicam*.py (le plus
recent du dossier), qui doit se trouver a cote de ce fichier.

Identifiants : variables FX9_USER / FX9_PASS (sinon le mot de passe est demande).

Commandes (en lecture seule sauf set, update, raw) :
  fx9_raw.py IP probe                lit tous les reglages d'obturateur, leurs verrous et les listes de choix
  fx9_raw.py IP watch 40             affiche pendant 40 s tout ce qui change sur la camera
                                     (change l'ECS A LA MAIN sur la camera ou sur la page Sony pendant ce temps)
  fx9_raw.py IP get CLE [CLE...]     lit une ou plusieurs cles
  fx9_raw.py IP status CLE [CLE...]  lit l'etat verrouille ou non
  fx9_raw.py IP set '{"CLE": valeur}'      ecrit (Property.SetValue)
  fx9_raw.py IP update '{"CLE": valeur}'   ecrit (Property.UpdateValue)
  fx9_raw.py IP raw METHODE '{json}' envoie une methode quelconque (le json est le parametre unique)
  fx9_raw.py IP angle-test [172.8]   essaie plusieurs facons de changer l'angle d'obturation, s'arrete a la premiere
                                     qui marche et l'indique (la camera doit etre en mode Angle, pas en ECS)
Option : --all (avec watch) montre aussi le timecode et les niveaux audio.
"""
import glob
import importlib.util
import json
import os
import sys
import time
from datetime import datetime
from getpass import getpass

HERE = os.path.dirname(os.path.abspath(__file__))
LOGFILE = os.path.join(HERE, "fx9_raw_%s.log" % datetime.now().strftime("%Y-%m-%d"))

SHUTTER_KEYS = [
    "Camera.Shutter.Enabled", "Camera.Shutter.Mode", "Camera.Shutter.Value",
    "Camera.Shutter.ECS.Enabled", "Camera.Shutter.ECS.Value", "Camera.Shutter.ECS.Number",
    "Camera.Shutter.Angle.Value", "Camera.Shutter.Speed.Value",
    "Camera.Shutter.Speed.CurrentPosition", "Camera.Shutter.Mode.Angle.Select",
    "Camera.Shutter.Mode.Speed.Select", "Camera.Shutter.SettingMethod",
    "Camera.Shutter.Slow.Enabled", "Camera.Shutter.Slow.Frames",
    "Camera.Gain.Mode", "Camera.Iris.SettingMethod", "Camera.NDFilter.SettingMethod",
]
CAPABILITY_KEYS = ["Camera.Shutter.Speed", "Camera.Shutter.Angle", "Camera.Shutter.Speed.Value",
                   "Camera.Shutter.Angle.Value", "Camera.Shutter.Slow.Frames", "Button.Assign"]
NOISY = ("TimeCode", "Audio.Level", "Remain", "AvailableTime", "Network.Access")


def log(text=""):
    print(text)
    with open(LOGFILE, "a", encoding="utf-8") as f:
        f.write(text + "\n")


def dump(x):
    return json.dumps(x, ensure_ascii=False, default=str)


def load_app():
    found = sorted(glob.glob(os.path.join(HERE, "fx9_multicam*.py")), key=os.path.getmtime, reverse=True)
    if not found:
        sys.exit("Je ne trouve pas fx9_multicam*.py a cote de fx9_raw.py")
    spec = importlib.util.spec_from_file_location("fx9app", found[0])
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod, found[0]


def call(sv, method, param=None, timeout=5.0):
    """Envoie n'importe quelle methode, sans la liste de garde de l'application."""
    import msgpack
    sv.msgid += 1
    mid = sv.msgid
    wire = [] if param is None else [param]
    sv.ws.send_binary(msgpack.packb([0, mid, method, wire], use_bin_type=False))
    log(">> %s %s" % (method, dump(param)))
    deadline = time.time() + timeout
    while mid not in sv.responses:
        left = deadline - time.time()
        if left <= 0:
            log("<< (pas de reponse)")
            return "timeout", None
        sv.pump(left)
    err, res = sv.responses.pop(mid)
    log("<< erreur=%s resultat=%s" % (dump(err), dump(res)))
    return err, res


def main():
    args = [a for a in sys.argv[1:] if a != "--all"]
    show_all = "--all" in sys.argv
    if len(args) < 2:
        print(__doc__)
        return
    host, cmd, rest = args[0], args[1], args[2:]
    mod, used = load_app()
    user = os.environ.get("FX9_USER", "admin")
    pwd = os.environ.get("FX9_PASS") or getpass("Mot de passe de la camera : ")
    log("=== %s  camera %s  commande %s  (connexion : %s)" % (datetime.now().isoformat(timespec="seconds"),
                                                              host, " ".join(args[1:]), os.path.basename(used)))

    def on_notify(name, data):
        if cmd != "watch":
            return
        items = data if isinstance(data, list) else [data]
        for item in items:
            if not isinstance(item, dict):
                continue
            for k, v in item.items():
                if show_all or not any(n in k for n in NOISY):
                    log("%s  CHANGE  %s  %s  = %s" % (datetime.now().strftime("%H:%M:%S.%f")[:-3], name, k, dump(v)))

    ws = mod.open_websocket(host, user, pwd, 5)
    sv = mod.Savona(ws, on_notify)
    mod.authenticate(sv, host, user, pwd)
    log("connecte.")
    try:
        if cmd == "probe":
            for k in SHUTTER_KEYS:
                call(sv, "Property.GetValue", {k: ["*"]})
            for k in SHUTTER_KEYS:
                call(sv, "Property.GetStatus", {k: None})
            for k in CAPABILITY_KEYS:
                call(sv, "Capability.GetValue", [k])
        elif cmd == "get":
            for k in rest:
                call(sv, "Property.GetValue", {k: ["*"]})
        elif cmd == "status":
            for k in rest:
                call(sv, "Property.GetStatus", {k: None})
        elif cmd in ("set", "update"):
            call(sv, "Property.SetValue" if cmd == "set" else "Property.UpdateValue", json.loads(rest[0]))
            time.sleep(0.5)
            for k in SHUTTER_KEYS[:6]:
                call(sv, "Property.GetValue", {k: ["*"]})
        elif cmd == "raw":
            call(sv, rest[0], json.loads(rest[1]) if len(rest) > 1 else None)
        elif cmd == "angle-test":
            target = float(rest[0]) if rest else 172.8

            def angle_now():
                e, r = call(sv, "Property.GetValue", {"Camera.Shutter.Angle.Value": ["*"]})
                v = r.get("Camera.Shutter.Angle.Value") if isinstance(r, dict) else None
                return v.get("cam") if isinstance(v, dict) else v

            e, r = call(sv, "Property.GetValue", {"Camera.Shutter.ECS.Enabled": ["*"]})
            ecs = r.get("Camera.Shutter.ECS.Enabled") if isinstance(r, dict) else None
            if (ecs.get("cam") if isinstance(ecs, dict) else ecs) is True:
                log("ARRET : cette camera est en ECS. Lance le test sur une camera en mode Angle.")
                return
            base = angle_now()
            raw = int(round(target * 1000))
            if base == raw:
                target = 144.0
                raw = 144000
            log("Angle de depart (brut) : %s ; cible : %s deg (brut %s)" % (base, target, raw))
            A, K = "Camera.Shutter.Angle.Value", "Camera.Shutter.Value"
            variants = [
                ("SetValue Angle.Value {cam: brut}  (celle du programme, temoin)", "Property.SetValue", {A: {"cam": raw}}),
                ("SetValue Angle.Value brut sans enveloppe", "Property.SetValue", {A: raw}),
                ("SetValue Angle.Value {cam: degres}", "Property.SetValue", {A: {"cam": target}}),
                ("SetValue Angle.Value degres sans enveloppe", "Property.SetValue", {A: target}),
                ("SetValue Shutter.Value texte", "Property.SetValue", {K: str(target)}),
                ("SetValue Shutter.Value nombre", "Property.SetValue", {K: target}),
                ("SetValue Shutter.Value {cam: brut}", "Property.SetValue", {K: {"cam": raw}}),
                ("SetValue Mode=Angle + Angle.Value {cam: brut} ensemble", "Property.SetValue", {"Camera.Shutter.Mode": "Angle", A: {"cam": raw}}),
                ("UpdateValue Angle.Value {cam: brut}", "Property.UpdateValue", {A: {"cam": raw}}),
                ("UpdateValue Angle.Value {cam: -1}  (pas relatif)", "Property.UpdateValue", {A: {"cam": -1}}),
                ("UpdateValue Angle.Value {cam: +1}  (pas relatif)", "Property.UpdateValue", {A: {"cam": 1}}),
            ]
            found = None
            for label, method, params in variants:
                log("--- essai : %s" % label)
                try:
                    call(sv, method, params)
                    time.sleep(1.0)
                    now = angle_now()
                except Exception as ex:
                    log("    la liaison avec la camera s'est coupee (%s). Je m'arrete ici." % ex)
                    break
                log("    angle lu apres l'essai : %s" % now)
                if now != base:
                    found = (label, now)
                    break
            if found:
                log("")
                log("RESULTAT : '%s' a change l'angle (brut %s -> %s). Remets l'angle voulu sur la camera ensuite." % (found[0], base, found[1]))
            else:
                log("")
                log("RESULTAT : aucune de ces ecritures n'a change l'angle.")
        elif cmd == "watch":
            seconds = float(rest[0]) if rest else 30.0
            call(sv, "Notify.Subscribe", ["Notify.Properties", "Notify.Process", "Notify.Property", "Notify.Capability"])
            log("J'ecoute %d s. Change maintenant l'ECS (a la main) ..." % seconds)
            end, next_ka = time.time() + seconds, time.time() + 3
            while time.time() < end:
                sv.pump(0.1)
                if time.time() >= next_ka:
                    sv.msgid += 1
                    import msgpack
                    sv.ws.send_binary(msgpack.packb([0, sv.msgid, "Property.GetValue", [{"Network.Access.Allow": ["*"]}]],
                                                    use_bin_type=False))
                    next_ka = time.time() + 3
            log("fin de l'ecoute.")
        else:
            log("Commande inconnue : %s" % cmd)
    finally:
        try:
            ws.close()
        except Exception:
            pass
    log("Journal : %s" % LOGFILE)


if __name__ == "__main__":
    main()
