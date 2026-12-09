# fx9-remote-controle

Interface web locale pour surveiller et piloter plusieurs Sony FX9 depuis une seule page,
sans passer par le navigateur de chaque caméra.

Projet **non officiel**, sans lien avec Sony. Sony et FX9 sont des marques de Sony Group Corporation.
Le protocole a été observé en regardant comment la page "Camera Control" intégrée aux caméras parle
à la caméra. Utilisation à tes propres risques : une caméra qui enregistre ou dont un réglage change
au mauvais moment peut coûter un plan. Fais d'abord des essais hors tournage.

## Ce qui fonctionne (vérifié sur de vraies FX9)

- État en direct de chaque caméra : REC / veille, timecode, clip, cadence, format, ISO, balance des blancs, ND, diaphragme, média restant, alimentation.
- REC / STOP, par caméra ou pour toute une sélection, avec relecture de l'état réel de la caméra (pas de commande envoyée si la caméra est déjà dans l'état voulu).
- ISO, température de couleur (K), tint, balance des blancs automatique, ND (activation et valeur).
- Recherche automatique des caméras sur le réseau, noms modifiables d'un clic (retenus par adresse IP).
- Onglet "Connexions" : utilisateur et mot de passe des caméras, ajout et retrait d'adresses IP, sans toucher au terminal ni au code.
- Onglet "Réglages" : comparaison côte à côte des réglages des caméras, avec option "différences seulement".
- Sélection des caméras, ordre des caméras (glisser-déposer, flèches, ordre alphabétique), raccourcis clavier (Espace = REC / STOP de la sélection).
- Mode partage pour le chef op : une page protégée par un code, avec un gros bouton REC / STOP et l'état des caméras en lecture seule.

## Ce qui n'est pas vérifié

- Onglet "Boutons" : appui sur les boutons ASSIGN 1 à 10 envoyé à toutes les caméras (touches 1 à 9 et 0). La commande utilisée (`Button.SendKeys`, valeur `Assignable.N`) vient d'une bibliothèque publique écrite pour une autre caméra Sony qui parle le même protocole. À essayer d'abord sur une seule caméra, avec un bouton sans risque.
- Espace disque en Go sur chaque carte (ligne "Espace", pages admin et chef op) : la valeur `Storage.Media.AvailableSize` vient de la même bibliothèque publique. Son unité est supposée en Mo, et l'espace utilisé ne s'affiche que si la caméra renvoie aussi une capacité totale (`Storage.Media.TotalSize`, clé non confirmée). Vérifier avec `python fx9_raw.py get Storage.Media.AvailableSize` sur une caméra, en comparant avec l'écran de la caméra.

## Ce qui ne fonctionne pas (retiré)

- Obturateur : l'angle et le passage ECS / Angle sont acceptés par la caméra ("OK") mais sans effet. Le format d'écriture attendu par la caméra n'est pas connu. L'obturateur n'est affiché qu'en lecture seule. Si tu le découvres, les contributions sont les bienvenues (voir `fx9_spy.py` plus bas).

## Installation (macOS, Terminal)

```
git clone https://github.com/LeVraiGrandCedre/fx9-remote-controle.git
cd fx9-remote-controle
python3 -m venv ~/fx9env
~/fx9env/bin/pip install -r requirements.txt
```

Sans git : télécharger le dépôt en ZIP depuis GitHub (bouton Code, puis Download ZIP).

## Utilisation

```
~/fx9env/bin/python fx9_multicam.py
```

Puis ouvrir http://127.0.0.1:8765/. Au premier lancement, la page s'ouvre sur l'onglet **Connexions** :
saisir l'utilisateur et le mot de passe de la page web des caméras (ceux du menu Network de la caméra),
puis ajouter des adresses IP, ou laisser la recherche automatique les trouver. Le programme cherche aussi
les caméras sur le réseau de l'ordinateur au démarrage (`--scan 192.168.1.0/24` pour un autre réseau,
`--no-scan` pour ne pas chercher).

Les adresses ajoutées à la main et l'utilisateur sont retenus dans `~/.fx9_multicam.json`. Le mot de passe
ne l'est que si la case "Retenir" est cochée, sinon il est à ressaisir à chaque lancement. Les variables
`FX9_USER` et `FX9_PASS` (ou `--user` et `--password`) fonctionnent toujours et passent avant le fichier.

L'application démarre en **lecture seule**. Les commandes ne partent qu'après activation de
l'interrupteur "Controle" en haut de la page. Chaque commande envoyée est notée dans
`fx9_multicam_journal_<date>.log`.

### Partager avec le chef op

```
~/fx9env/bin/python fx9_multicam.py --share
```

Le terminal affiche les adresses à donner et un code d'accès (4 chiffres tirés au hasard la première
fois, puis retenus ; `--pin` pour en choisir un). Les autres appareils du réseau ouvrent
`http://sony.local:8765/` ou l'adresse IP affichée, entrent le code, et ont un gros bouton
REC / STOP pour toutes les caméras en ligne et l'état des caméras. Rien d'autre n'est possible depuis
ces appareils. Le bouton ne fonctionne que si l'interrupteur "Controle" est activé sur l'ordinateur,
et le partage peut être mis en pause depuis la page de l'ordinateur.

Pour que le nom `sony.local` existe, donner ce nom au Mac :

```
sudo scutil --set LocalHostName sony
```

Si le pare-feu de macOS est activé, autoriser Python à recevoir des connexions (fenêtre de macOS au
premier lancement, ou Réglages Système, Réseau, Pare-feu).

## Sécurité

- Seules quelques méthodes du protocole sont autorisées par le programme (lecture de valeurs, REC / STOP, ISO, balance des blancs, ND, boutons ASSIGN). Formatage, redémarrage, réinitialisation et le reste sont refusés.
- La page complète n'est servie qu'à l'ordinateur lui-même (127.0.0.1). Les appareils du réseau n'ont accès qu'à la page du chef op, après saisie du code (5 essais ratés bloquent l'appareil 60 secondes).
- Les échanges sur le réseau local ne sont **pas chiffrés** (HTTP, pas HTTPS). À utiliser sur un réseau de confiance. Ne jamais exposer ce programme sur Internet.
- Les identifiants des caméras ne sont jamais écrits dans le code. Ils sont saisis dans la page ou donnés par variables d'environnement. Si tu coches "Retenir le mot de passe", il est écrit **en clair** dans `~/.fx9_multicam.json` (fichier lisible par ton utilisateur seulement). Ne coche pas cette case sur un ordinateur partagé.
- Les adresses et le mot de passe saisis dans la page ne sont jamais renvoyés au navigateur du chef op : l'onglet Connexions et ses commandes sont réservés à l'ordinateur.

## Le protocole, en bref

La caméra expose `ws://<adresse>/linear`. Les messages sont du MessagePack binaire :

- requête : `[0, id, méthode, [paramètre]]`
- réponse : `[1, id, erreur, résultat]`
- notification : `[2, nom, données]`

Authentification en trois temps : `Alternate.Authentication.GetNonce`, puis une requête HTTP Digest sur
`/cgi-bin/getsavonadigest.cgi?nonce=...`, puis `Alternate.Authentication.Digest` avec `{cnonce, response}`.
Une requête de maintien (`Property.GetValue` sur `Network.Access.Allow`) toutes les 3 secondes garde la session ouverte.

Méthodes utilisées : `Property.GetValue` (`{clé: ["*"]}`), `Property.GetStatus`, `Property.SetValue`,
`Property.UpdateValue`, `Notify.Subscribe`, `Clip.Recorder.Start`, `Clip.Recorder.Stop`,
`Process.Execute.AutomaticAdjustment` (balance des blancs automatique), `Button.SendKeys`.
Les valeurs liées à une caméra arrivent enveloppées sous la forme `{"cam": valeur}`.

## Outils de diagnostic

- `fx9_raw.py` : envoie une requête brute à une caméra (`probe`, `get`, `status`, `set`, `update`, `raw`, `watch`).
- `fx9_spy.py` : petit relais local qui journalise ce que la page web de la caméra envoie. Utile pour comprendre une commande inconnue.

## Remerciements

- [ckohen/savona](https://github.com/ckohen/savona) (bibliothèque Node.js pour une autre caméra Sony) : le nom de la méthode `Button.SendKeys` et son format.

## Licence

MIT, voir `LICENSE`.

---

## English summary

Unofficial local web dashboard to monitor and control several Sony FX9 cameras from one page, built on the
"Savona" WebSocket + MessagePack protocol used by the camera's built-in web remote ("Camera Control").
Verified on real FX9 units: live state, REC / STOP, ISO, white balance, ND, camera discovery, settings comparison,
and a PIN-protected operator page with one big REC / STOP button. Shutter writes are accepted by the camera but
ignored, so the shutter is read-only. ASSIGN button presses are implemented but untested on an FX9.
Not affiliated with Sony. Use at your own risk. MIT license.
