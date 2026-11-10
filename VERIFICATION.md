# Vérification de WinDrop — 9 novembre 2026

## Problèmes de départ corrigés

- Appareils fictifs, avec adresses et versions système codées en dur.
- Bouton d’envoi sans sélection de fichier ni transmission d’octets.
- Réussite et vitesse fictives affichées immédiatement.
- Zone annoncée comme glisser-déposer sans gestion du dépôt.
- Sélection par alerte bloquante, absence d’états d’erreur et d’adaptation mobile.
- Serveur de fichiers générique qui exposait les sources du projet.

## Vérifications automatiques

**14 tests HTTP réussis** avec Python 3.13, via
`python -m unittest discover -s tests -v`.

Ils couvrent la connexion mutuelle, l’absence d’appareils fictifs, le transfert
binaire d’un fichier de 1 Mo (comparaison de tous les octets), les fichiers vides,
les droits du destinataire, l’acceptation, le refus, l’annulation, l’expiration,
les appareils déconnectés, les quotas, les noms invalides, les requêtes malformées,
les origines étrangères, les sources non exposées, le QR local, la conservation
de la session et le nettoyage d’un envoi interrompu.

La syntaxe de `app.js` a été vérifiée avec Node ; les fichiers Python ont été
compilés. Le lanceur a également été vérifié avec un serveur déjà actif : il
réutilise l’instance existante.

## Vérifications dans le navigateur

- Connexion entre deux onglets distincts via le lien contenant le code.
- Code invalide : erreur lisible dans la fenêtre, sans alerte bloquante.
- Sélection d’un véritable fichier texte, envoi, attente d’acceptation,
  réception, téléchargement et confirmation auprès de l’expéditeur.
- Fichier téléchargé de 95 octets comparé à l’original par SHA-256 : identique.
- Envoi de deux fichiers, annulation d’un fichier et refus de l’autre :
  états « Annulé » et « Refusé » visibles dans l’historique.
- Filtre des réceptions vide sur un expéditeur, puis filtre des envois.
- Modification du nom de l’appareil et actualisation sur l’autre session.
- Mode sombre, retour au mode clair, réduction des animations puis réactivation.
- QR code généré et chargé dans la fenêtre de connexion.
- Formats de téléphone 390 × 844 et 320 × 740 : navigation fixe accessible,
  dialogues utilisables, absence de défilement horizontal après correction.
- Retour au format de bureau avec les commandes principales visibles.
- Aucun avertissement ni erreur JavaScript dans la dernière session de test.

L’aperçu final est conservé dans `.review/apercu-windrop.jpg`.
Les fichiers d’origine et fichiers de test sont dans `.review/`.

## Limites de cette vérification

Les essais du navigateur ont été effectués sur ce PC avec plusieurs sessions
et des tailles d’écran mobiles. Le partage vers un iPhone/iPad/Mac physique,
le scan par sa caméra, Safari et le passage du pare-feu n’ont pas été testés.
Le glisser-déposer est implémenté ; le sélecteur de fichiers a été utilisé pour
les essais de transfert. Aucun protocole AirDrop Apple natif n’est implémenté.

Les limites opérationnelles (HTTP local, quotas et durée de conservation) sont
précisées dans `ARCHITECTURE_PRO.md` et dans les réglages de l’application.
