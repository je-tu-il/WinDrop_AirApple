# WinDrop AirApple

> Le partage façon AirDrop entre Windows, iPhone, iPad, Mac et Android — à proximité ou depuis un autre réseau.

WinDrop tourne en arrière-plan sur le PC (icône près de l’horloge). Les autres appareils l’ouvrent simplement dans leur navigateur : aucun compte, aucune application à installer.

---

## Fonctionnalités

- **Interface Apple** : fenêtre de type Finder/AirDrop sur PC, style iOS sur téléphone (grand titre, barre d’onglets), thème clair/sombre automatique.
- **Détection automatique** : « Me laisser découvrir par : Tout le monde pendant 10 minutes / Mes appareils uniquement / Personne », comme sur iPhone.
- **Appareils mémorisés** : après une association (QR code, code à 6 chiffres ou premier échange accepté), les appareils se retrouvent même après un redémarrage du PC.
- **Depuis n’importe quel réseau** : un iPhone en 4G/5G ou sur un autre Wi-Fi rejoint le PC via un tunnel HTTPS Cloudflare (optionnel) ou via Tailscale.
- **Hors ligne** : le PC crée son propre réseau Wi-Fi (Wi-Fi Direct, rapide) ou passe par le Bluetooth (Partage de connexion de l’iPhone, ou transfert Bluetooth natif avec Android), sans box ni Internet.
- **Arrière-plan** : icône dans la zone de notification, notification Windows à chaque fichier reçu, option « Ouvrir au démarrage de Windows ».
- **Envoi façon AirDrop** : touchez un appareil ou glissez des fichiers sur son icône, anneau de progression, alerte « … souhaite partager … » avec Refuser/Accepter.
- Python 3.11+ uniquement, bibliothèque standard, aucune dépendance.

---

## Démarrage

Double-cliquer sur **`Lancer_Projet.bat`**. WinDrop démarre sans console, son icône apparaît près de l’horloge et sa fenêtre s’ouvre (Edge en mode application).

- Clic sur l’icône : ouvrir WinDrop. Clic droit : accès Internet, démarrage avec Windows, Quitter.
- `python launch.py --background` : démarrer sans ouvrir de fenêtre.
- `python launch.py --console` : ancien mode console (Ctrl+C pour arrêter).

### Ajouter un appareil

Bouton **+** puis :

- **Même réseau** : scanner le QR code avec l’appareil photo.
- **Autre réseau** : activer « Visible depuis n’importe quel réseau » (nécessite [cloudflared](https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/), gratuit et sans compte : `winget install Cloudflare.cloudflared`), puis scanner le QR code. Le lien contient une invitation secrète, renouvelée à chaque ouverture du tunnel.

- **Hors ligne** : onglet « Hors ligne ». « Créer le réseau Wi-Fi » affiche deux QR codes : rejoindre le Wi-Fi WinDrop, puis ouvrir WinDrop. En Bluetooth, l’iPhone active son Partage de connexion et le PC s’y connecte (clic droit sur l’iPhone › Se connecter via › Point d’accès). Le réseau Wi-Fi nécessite `pip install -r requirements-offline.txt`.

Avec **Tailscale** installé sur le PC et le téléphone, l’adresse « Tailscale / VPN » fonctionne aussi depuis n’importe quel réseau, sans tunnel public.

Voir [ARCHITECTURE_PRO.md](ARCHITECTURE_PRO.md) pour le fonctionnement détaillé et les limites.

---

## Tests

```powershell
python -m unittest discover -s tests -v
```

---

Projet personnel de Jules R. ([@je-tu-il](https://github.com/je-tu-il)).
