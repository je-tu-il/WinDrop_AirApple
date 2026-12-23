# WinDrop AirApple — version 3

Partage de fichiers entre navigateurs, hébergé par un PC Windows qui reste en
arrière-plan. Interface inspirée de macOS (Finder › AirDrop, Réglages Système)
et d’iOS sur téléphone.

## Lancer

- **Lancer_Projet.bat** : démarre `launch.py` avec `pythonw` (sans console).
  Une icône apparaît dans la zone de notification et la fenêtre s’ouvre avec
  Edge/Chrome en mode application (`--app`), sinon dans le navigateur par défaut.
  Un second lancement retrouve l’instance déjà ouverte.
- Menu de l’icône (clic droit) : Ouvrir, Visible depuis n’importe quel réseau,
  Ouvrir au démarrage de Windows (clé `HKCU\…\Run`), Quitter.
- Notification Windows quand un fichier arrive pour ce PC ; un clic l’ouvre.
- `launch.py --background` (utilisé au démarrage de Windows), `--console`, `--port`.
- `python server.py [--port 8091] [--host 0.0.0.0] [--internet]` : serveur seul.

Préférences et appareils associés : `%APPDATA%\WinDrop\` (`config.json`,
`devices.json`, `windrop.log`). `WINDROP_HOME` permet de changer ce dossier.

## Découverte

- Chaque appareil choisit « Me laisser découvrir par » :
  - **Tout le monde pendant 10 minutes** (par défaut à chaque ouverture) : visible
    par tous les appareils qui ont ouvert WinDrop sur ce PC ;
  - **Mes appareils uniquement** : visible seulement par les appareils associés ;
  - **Personne** : invisible, ne reçoit rien.
- Association : QR code / lien `#connect=CODE`, code à 6 chiffres, ou premier
  transfert accepté. Les associations sont conservées sur disque (30 jours
  d’inactivité maximum).
- Un appareil disparaît après 45 s sans actualisation. Un navigateur mobile en
  arrière-plan suspend l’actualisation : garder WinDrop à l’écran sur le téléphone.

## Depuis un autre réseau

1. **Tunnel Cloudflare (optionnel)** : le PC lance `cloudflared tunnel --url
   http://127.0.0.1:PORT` (« quick tunnel », sans compte) et obtient une adresse
   `https://….trycloudflare.com`. Le lien partagé contient `#join=CLÉ` : sans
   cette clé (renouvelée à chaque ouverture du tunnel), aucune session ne peut
   être créée depuis Internet. Les requêtes Internet sont reconnues aux en-têtes
   Cloudflare et ne peuvent pas modifier les réglages du PC (tunnel, démarrage).
   Le trafic est chiffré (HTTPS) jusqu’à Cloudflare, qui le relaie vers le PC.
2. **Tailscale / VPN** : les adresses `100.64.0.0/10` sont proposées comme
   « Tailscale / VPN (tous réseaux) » ; aucun tunnel public n’est alors nécessaire.

`cloudflared` est cherché dans le `PATH` ou à côté de `server.py`.

## Hors ligne

- **Réseau Wi-Fi WinDrop** (`offline.WifiHotspot`) : point d’accès Wi-Fi Direct « legacy »
  via WinRT (`requirements-offline.txt`). Nom et mot de passe fixes, enregistrés dans
  `config.json`, pour que les téléphones s’y reconnectent. Le PC prend l’adresse
  `192.168.137.1`. Deux QR codes : rejoindre le Wi-Fi (`WIFI:T:WPA;…`), puis ouvrir WinDrop.
  Le PC peut rester connecté à son Wi-Fi habituel en même temps si la carte le permet.
- **Bluetooth, iPhone** : iOS n’accepte pas de fichiers en Bluetooth, mais son
  Partage de connexion Bluetooth crée un réseau IP (172.20.10.x) sans Wi-Fi.
  WinDrop détecte la carte « Bluetooth Device (Personal Area Network) » et affiche le
  QR code correspondant. Débit faible (quelques centaines de Ko/s au mieux).
- **Bluetooth, Android** : boutons qui ouvrent l’outil de transfert Bluetooth de
  Windows (`fsquirt.exe -send / -receive`).
- Les adresses réseau sont lues avec `GetAdaptersAddresses` (ctypes) : les cartes
  virtuelles (WSL, Hyper-V) sont masquées.

## Transferts

- Les octets passent par le PC : l’expéditeur téléverse, le destinataire accepte
  puis télécharge. L’état « Envoyé » attend la réception complète.
- Aucune limite de taille ni de nombre de fichiers : seul l’espace disque libre du PC compte. Au-delà de 32 Mo, un fichier part en morceaux (Cloudflare refuse les requêtes de plus de 100 Mo) et un morceau perdu est simplement renvoyé. Les dossiers voyagent en ZIP64 au-delà de 4 Go.
- Fichiers temporaires supprimés après réception, refus, annulation, expiration
  (1 h) ou arrêt normal. Historique conservé en mémoire pendant la session.

## Limites

- Pas de protocole AirDrop natif, BLE, mDNS ou LocalSend : WinDrop n’apparaît pas
  dans le menu AirDrop d’iOS/macOS. Le style visuel n’implique aucune compatibilité.
- Sur le réseau local, connexion HTTP sans chiffrement : à utiliser sur un réseau
  de confiance. Le pare-feu Windows doit autoriser Python sur le port 8091.
- L’adresse du tunnel change à chaque ouverture : rescanner le QR code.

## Fichiers

- `index.html`, `app.css`, `app.js` : interface (sans police ni script externe).
- `server.py` : serveur HTTP multithread, sessions, visibilité, associations
  persistantes, transferts, tunnel Cloudflare.
- `launch.py` : instance unique, fenêtre application, démarrage avec Windows.
- `offline.py` : cartes réseau, réseau Wi-Fi Direct, outils Bluetooth.
- `tray.py` : icône de zone de notification et notifications (ctypes, sans dépendance).
- `icon.svg`, `app-icon.png`, `app.ico`, `manifest.webmanifest` : icônes et PWA.
- `vendor/qrcodegen.py` : générateur QR Nayuki 1.8.0, licence MIT.

## Vérifications

```powershell
python -m unittest discover -s tests -v
node --check app.js
```

Les tests couvrent le transfert binaire intégral, les permissions, la découverte
« Tout le monde » et son expiration, la visibilité « Personne », l’association
après un échange accepté, l’oubli d’un appareil, la clé d’invitation Internet,
l’interdiction des réglages depuis Internet, le QR du tunnel et la persistance
des associations après redémarrage.
