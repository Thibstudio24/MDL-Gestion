<!-- Ce fichier est généré par scripts/make_docs.py depuis core/help_content.py. -->
<!-- Ne pas modifier à la main : corriger core/help_content.py puis relancer le script. -->

# Installation sur alwaysdata (plan Free)

Déploiement de MDL Gestion sur l'offre gratuite d'alwaysdata : 1 Go de disque,
256 Mo de mémoire, 1/4 de CPU, sous-domaine `*.alwaysdata.net`, HTTPS, cron et
SMTP inclus. Comptez une demi-heure.

Les limites du plan Free sont suffisantes pour 10 à 25 comptes. Au-delà, passez
sur un plan payant ou découpez l'association en plusieurs installations.

## 3. Créer le compte alwaysdata

1. Créez un compte sur **alwaysdata** (plan Free).
2. Choisissez un sous-domaine : `mdl-lycee.alwaysdata.net` (pas de domaine personnel sur ce plan).
3. Vérifiez l'onglet **Limites** : 1 Go de disque, 256 Mo de mémoire, 1/4 de CPU. C'est suffisant
   pour 10 à 25 comptes.

## 4. Créer la base SQL

Dans le panneau alwaysdata → **Bases de données** → *Ajouter* :

* type **PostgreSQL** (recommandé) ou **MariaDB** ;
* nom : `mdl` ; utilisateur : `mdl` ; mot de passe généré → **recopiez-le** ;
* notez l'hôte affiché (souvent `localhost` en interne).

Décommentez la ligne correspondante dans `requirements.txt` (`psycopg[binary]` ou `PyMySQL`)
avant d'installer les dépendances.

## 5. Créer la boîte mail SMTP

Panneau → **Adresses e-mails** → créer `mdl@votredomaine.alwaysdata.net`.

* Serveur : `smtp.alwaysdata.com`
* Port : `465` (SSL) ou `587` (STARTTLS)
* Identifiant : **l'adresse e-mail complète**
* Mot de passe : celui de la boîte

La logique est inversée par rapport à un hébergeur classique : la boîte doit être marquée
« envoi autorisé ». Testez depuis Réglages → Envois (SMTP) → **Envoyer un e-mail de test**.

Dans l'application, l'enregistrement du formulaire écrit la section `mail` de
`config/instance.json` (mot de passe compris, fichier en droits 600) et applique les
réglages immédiatement, sans redémarrage. SSL = port 465, STARTTLS = port 587 ; au
moment de l'envoi, le mode est déduit du port, donc un vieux réglage incohérent ne
bloque plus rien.

Une pompe de fond vide la file automatiquement toutes les ~15 secondes, sans cron
ni bouton (désactivable par `mail.pump = false` ou `MDL_MAIL_PUMP=0`) ; le cron
`mdl_cron` et le bouton « Vider la file maintenant » restent disponibles en
secours. En cas d'échec, l'erreur exacte du serveur s'affiche dans la file, et le
courriel retente sa chance aux passages suivants. Les courriels unitaires
(invitation, mot de passe, alerte) tentent en plus un envoi immédiat.

Les liens contenus dans les courriels (invitation, réinitialisation, bilan,
messagerie…) sont absolus : `https://votre-site/page`. L'adresse de base est
détectée automatiquement à la première visite du site et mémorisée dans
`config/instance.json` (`app.base_url`) ; on peut aussi la poser à la main
(`app.base_url` ou `MDL_BASE_URL`), elle est alors prioritaire, ou la laisser
se déduire du premier hôte autorisé (`app.allowed_hosts`).

## 6. Monter le ZIP sur le serveur

Le code va dans `~/www/`. **N'utilisez pas `~/admin/`** : ce répertoire appartient à
alwaysdata (configurations en lecture seule, journaux, temporaires, sauvegardes) et n'est
pas destiné à recevoir vos fichiers.

En SFTP (FileZilla, WinSCP…), envoyez `MDL-Gestion-v1.0.1.zip` dans `~/www/` puis
décompressez-le, ou bien en SSH :

```bash
cd ~/www
git clone -b arena/01a0a9db-mdl-gestion https://github.com/Thibstudio24/MDL-Gestion.git mdl
cd mdl
```

Le ZIP contient un dossier `mdl/` : le projet se retrouve dans `~/www/mdl/`.

## 7. Créer l'application Python

Chez alwaysdata, on lance toujours `python`, jamais `python3`. La version se choisit dans
le panneau **Environnement → Python** (3.11 ou plus récent convient) ; `PYTHON_VERSION`
permet d'en forcer une autre ponctuellement.

```bash
cd ~/www/mdl
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python manage.py migrate
.venv/bin/python manage.py collectstatic --noinput
```
Puis panneau → **Web → Sites** → *Ajouter* : type **Python WSGI**, et

* **chemin de l'application** : `/www/mdl/config/wsgi.py` — c'est un chemin de fichier,
  pas un nom de module ;
* **répertoire de travail** : `/www/mdl/` ;
* **répertoire du virtualenv** : `/www/mdl/.venv/` ;
* **version de Python** : 3.11 ou plus.

Dans « Variables d'environnement », collez les `MDL_*`, ou laissez l'assistant écrire
`config/instance.json`. Les erreurs uWSGI s'inscrivent dans
`~/admin/logs/uwsgi/<id>.log`, l'identifiant du site étant affiché dans **Web → Sites**.

## 8. Lancer l'assistant d'installation

Ouvrez `https://votre-sous-domaine.alwaysdata.net/installation/` et suivez les quatre étapes :
prérequis techniques, identité de l'association, création du premier compte administrateur,
récapitulatif.

L'étape 1 liste huit contrôles. Seuls deux sont bloquants : **base de données joignable** et
**migrations appliquées**. Quand l'un des deux échoue, l'alerte le nomme et donne l'erreur
telle quelle — elle ne propose plus `python manage.py migrate` à l'aveugle. Les autres
contrôles (clé secrète, `DEBUG`, hôtes autorisés, dossiers accessibles en écriture, fuseau
horaire) sont signalés sans empêcher d'avancer.

La **clé secrète** est générée automatiquement à l'étape 2 : 50 caractères aléatoires écrits
dans `config/instance.json` (section `security.secret_key`, droits 600). Vous pouvez la poser
vous-même avant, via la variable `MDL_SECRET_KEY` ou ce même fichier ; une clé déjà en place
n'est jamais écrasée. Si vous servez l'application avec plusieurs processus, relancez le site
après l'installation pour que tous lisent la clé du fichier. Changer la clé invalide les
sessions ouvertes.

L'assistant disparaît dès qu'un compte existe : il redirige alors vers la page de connexion.
Il n'y a pas de commande de réinitialisation — pour le revoir, il faut supprimer tous les
comptes, ce qui n'est pas une opération courante.

## 9. Coller la ligne de cron

Panneau → **Tâches planifiées** → type *bash*. Une seule ligne suffit :

```
0 * * * * cd ~/www/mdl && .venv/bin/python manage.py mdl_cron >> ~/cron.log 2>&1
```

`mdl_cron` enchaîne toutes les tâches horaires dans cet ordre : vidage de la file SMTP,
envoi des diffusions programmées, relance des invitations, clôture des campagnes expirées,
rappels de ménage, génération du bilan à échéance, alertes de quota et purges. Chaque étape
est indépendante : un échec n'interrompt pas les suivantes.

Ajoutez une sauvegarde quotidienne si vous le souhaitez :

```
45 3 * * * cd ~/www/mdl && .venv/bin/python manage.py mdl_backup >> ~/backup.log 2>&1
```

En diagnostic, `manage.py mdl_health` affiche l'état de l'installation et
`manage.py mdl_purge tout --dry-run` compte ce que les purges supprimeraient.

## 10. Générer les clés VAPID et installer la PWA

Réglages → **PWA & push** → *Générer les clés*, puis redémarrez le service web.
Chaque membre ouvre l'application puis :

* **Android / PC** : bouton *Installer* (ou menu du navigateur → « Installer l'application »).
* **iPhone** (iOS ≥ 16.4) : Safari → Partager → **Sur l'écran d'accueil**, puis autoriser les
  notifications depuis l'icône installée.

Sans installation, les membres reçoivent un badge dans l'application et un e-mail.

**La fenêtre d'activation** : à l'ouverture de l'application, tout appareil qui n'a pas encore
accepté les notifications voit une fenêtre « Activer les notifications ». « Activer les
notifications » déclenche la demande du navigateur puis enregistre l'appareil. « Plus tard » la
ferme sans rien changer : elle revient à la prochaine ouverture. Cocher **« Ne plus me le
rappeler »** avant de la fermer la masque définitivement pour ce compte (le choix est mémorisé
par le serveur ; « Mes réglages → Notifications & e-mails » permet de se la faire reproposer).
Si le navigateur a bloqué les notifications, la fenêtre explique comment les autoriser.

**Réparation automatique** : quand la permission est déjà accordée, l'application vérifie à
chaque ouverture que l'appareil est bien enregistré et que sa clé est toujours celle du serveur.
Un abonnement absent, expiré, désactivé ou créé avec d'anciennes clés VAPID est recréé et
renvoyé sans aucune action du membre (« Notifications réactivées sur cet appareil »). Le
service worker fait de même quand le navigateur renouvelle l'abonnement en arrière-plan.
