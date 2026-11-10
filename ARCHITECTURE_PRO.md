# WinDrop AirApple — version 2

Application web locale de partage de fichiers, avec une interface inspirée de
macOS : barre latérale translucide, onglets animés, fenêtres de dialogue,
anneaux AirDrop, apparences claire et sombre, et réduction des animations.

## Ouvrir l’application

Double-cliquer sur **Lancer_Projet.bat**. Le serveur démarre puis le navigateur
s’ouvre sur **http://localhost:8091**. Un second lancement retrouve le serveur
déjà ouvert. Garder la console ouverte pendant les transferts ; `Ctrl+C` l’arrête.

Python **3.11 ou ultérieur** suffit. Aucun téléchargement de police, CDN,
compte ou installation de module n’est nécessaire. La bibliothèque de QR codes
est incluse dans `vendor/`, avec sa licence MIT.

## Partager un fichier

1. Connecter les deux appareils au même réseau local.
2. Cliquer sur **Connecter un appareil**. Scanner le QR code avec le téléphone,
   ou ouvrir le lien indiqué dans le navigateur de l’autre appareil.
3. Si WinDrop est déjà ouvert sur les deux appareils, saisir le code de l’autre
   appareil. Chaque appareil n’affiche que ceux auxquels il a été connecté.
4. Déposer ou choisir les fichiers, vérifier le destinataire et cliquer sur
   **Envoyer**.
5. Sur le destinataire, ouvrir **Recevoir**, puis **Accepter et télécharger**.
   Le navigateur gère l’enregistrement. Il peut demander une confirmation ou
   l’emplacement selon ses réglages.

**Transferts** permet de suivre les échanges, filtrer les envois/réceptions et
annuler un envoi en attente. **Réglages** permet de renommer l’appareil et
personnaliser l’apparence. Les préférences sont conservées dans ce navigateur.

## Fonctionnement réel et limites

- Les appareils sont de vraies sessions de navigateur, sans appareils de démonstration.
- Les octets des fichiers sont transmis au PC hôte, puis au destinataire après
  acceptation. La progression d’envoi mesure le téléversement au PC ; l’état
  « Reçu » attend la réception complète dans le navigateur destinataire.
- Aucun protocole AirDrop natif Apple, BLE, mDNS ou LocalSend n’est implémenté.
  WinDrop n’apparaît donc pas dans le menu AirDrop d’iOS/macOS. Le style visuel
  AirDrop ne constitue pas une compatibilité avec ce protocole.
- Connexion HTTP sur un réseau de confiance : pas de chiffrement TLS ni de
  chiffrement de bout en bout. Aucun fichier ne passe par un service cloud.
- Maximum **100 Mo par fichier**, **20 fichiers par sélection**, **500 Mo** de
  stockage temporaire partagé. Le téléchargement utilise un Blob en mémoire.
- Les fichiers temporaires sont supprimés après réception, refus, annulation,
  expiration (une heure, nettoyage toutes les 30 secondes) ou arrêt normal.
  Un arrêt forcé du processus peut laisser son dossier `windrop-*` dans le
  répertoire temporaire du système.
- L’historique et les connexions vivent en mémoire, pendant la session serveur
  (rétention maximale de huit heures par transfert). Recharger un onglet
  conserve sa session ; fermer cet onglet ou redémarrer le serveur nécessite
  une nouvelle connexion. Les préférences d’apparence restent conservées.
- Un appareil cesse d’être disponible après 45 secondes sans actualisation.
  Les navigateurs mobiles en arrière-plan peuvent suspendre cette actualisation.
- Le pare-feu du PC, un VPN ou l’isolation d’un réseau invité peuvent empêcher
  l’accès au port **8091**. L’application ne modifie pas les réglages du pare-feu.
- En cas de plusieurs adresses réseau, choisir celle du réseau commun dans
  la fenêtre de connexion. La liste dépend des interfaces publiées par le système.

## Architecture

- `index.html` : structure, dialogues accessibles et icônes SVG locales.
- `app.css` : interface adaptative, thèmes, animations et réduction des mouvements.
- `app.js` : sélection/glisser-déposer, connexion, progression, réception et historique.
- `server.py` : serveur HTTP multithread, sessions avec jeton, connexion par code,
  transferts binaires, contrôle des destinataires, quotas et expiration.
- `launch.py` : démarrage et ouverture du navigateur une fois le serveur disponible.
- `vendor/qrcodegen.py` : générateur QR Nayuki 1.8.0, licence MIT.

Les fichiers statiques sont explicitement autorisés ; les sources, sauvegardes
et l’environnement Python ne sont pas servis. Les actions refusent les origines
web étrangères. Les noms de fichiers/appareils sont insérés comme texte dans
l’interface, et les fichiers sont stockés sous des identifiants aléatoires.

## Vérifications

Lancer **run_tests.bat**, ou :

```powershell
python -m unittest discover -s tests -v
node --check app.js
```

Les tests HTTP vérifient notamment le transfert binaire intégral, l’acceptation,
les permissions, les refus/annulations, l’expiration, les quotas, les appareils
hors ligne, les entrées invalides et le QR de connexion. Les tests de navigateur
et leurs résultats sont décrits dans `VERIFICATION.md`.

Pour utiliser un autre port : `python server.py --port 8092`.
Pour limiter l’écoute au PC : `python server.py --host 127.0.0.1`.

Les fichiers d’origine sont conservés localement dans `.review/original/`.
