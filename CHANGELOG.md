# Journal des versions

## 1.0.1

Numéro de version de l'application porté de 1.0.0 à 1.0.1 : pied de page, page de connexion,
service worker, sauvegardes et vérification des mises à jour. Cette version contient les
ajouts suivants.

### Ménage : réservations, grand ménage, refus et répartition équitable
* **Réserver une tâche à certaines personnes** (individuellement, pas par rôle) : champ
  « Réserver à ces personnes » de la tâche ; ne cocher personne la laisse ouverte à tous les
  membres concernés. Les personnes réservées sont attribuées d'office et, s'il reste des
  places, elles sont ouvertes aux autres membres disponibles : une tâche réservée à deux
  personnes pour trois places est complétée par un troisième membre. Un membre réservé qui ne
  peut pas faire la tâche (indisponible, tâche refusée, campagne déclinée, pas de place) ne la
  bloque jamais ; la carte « Réservations non honorées » de la fiche de campagne dit pourquoi.
* **Nombre de personnes au maximum par tâche** : une tâche peut être confiée à plusieurs
  membres, jusqu'à ce nombre ; les attributions déjà faites comptent dans la limite.
* **Grand ménage** : jour, heure de début et heure de fin sur la campagne, et case « grand
  ménage » sur chaque tâche. Une tâche du grand ménage n'est confiée qu'aux membres disponibles
  sur sa plage.
* **Disponibilités lues dans le planning de la salle** : un membre est disponible un jour s'il y
  a coché au moins un créneau ce jour-là, et disponible au grand ménage s'il a coché un créneau
  qui chevauche la plage. Le planning de référence est celui choisi sur la campagne, sinon le
  plus récent publié de l'année. Sans planning publié, les jours déclarés font foi et un
  avertissement le signale.
* **Réponse des membres** : J'accepte / Je ne peux pas, une note et **les trois tâches qu'ils ne
  veulent absolument pas faire** (au plus trois). Le refus porte sur la tâche, pas sur un jour :
  la page du membre propose une case par tâche, avec ses jours entre parenthèses, et une tâche
  refusée n'est jamais attribuée à celui qui la refuse, quel que soit le jour de la semaine,
  grand ménage compris. Ne pas répondre n'exclut pas.
* **Publier, puis attribuer** : la publication ouvre la campagne aux réponses ; « Attribuer les
  tâches » répartit les tâches encore libres et prévient les membres qui en reçoivent ;
  « Réattribuer » recalcule tout (les tâches ni faites ni validées). Une attribution ne modifie
  jamais les tâches déjà attribuées.
* **Répartition équitable** : chaque place va au membre le moins chargé de la campagne, puis à
  celui qui a le moins de tâches ce jour-là, puis au moins chargé sur l'année scolaire ; les
  tâches les plus contraintes sont servies en premier, et les tâches réservées avant les
  autres, pour que leur charge compte dans la répartition.
* **Tâches non attribuées** : une tâche dont personne ne peut s'occuper n'est jamais attribuée
  au hasard ; elle est listée avec son motif sur la fiche de campagne.
* Fiche de campagne : nouvelle carte « Grand ménage et disponibilités », tableau des membres
  (réponse, jours disponibles, grand ménage, tâches refusées, tâches attribuées), page de
  modification d'une tâche. Le réarrangement manuel avertit si le membre choisi n'est pas
  disponible ou a refusé la tâche, et refuse de donner deux fois la même tâche à la même
  personne. Badges d'état distincts (à faire, à valider, validé, à refaire).

### Ménage : import CSV de la liste des tâches
* Le bouton « Importer une liste de tâches (fichier CSV) » est dans la carte « Tâches de la
  campagne » de la fiche de campagne, à côté de « Exporter la liste (CSV) ». Le fichier
  (`Tâche ; Jour ; Lieu`) remplace la liste des tâches ; une ligne invalide bloque tout
  l'import. L'import ne touche pas aux attributions : une tâche déjà attribuée est conservée et
  signalée.

### Liaison avec la centrale
* L'enrôlement automatique refusé (centrale plus ancienne) ne bloque plus le heartbeat.
* L'adresse saisie dans Réglages → Journal & télémétrie est enfin utilisée pour les contacts.
* Pompe de fond : le contact part au plus une fois par heure sans dépendre du cron.
* Messages d'erreur lisibles (centrale injoignable, instance inconnue, signature refusée).

### Suivi des réponses et charte obligatoire
* **Qui n'a pas rempli le planning de la salle ?** `campaign_stats` renvoie désormais la liste
  des membres actifs sans réponse (`pending`), et non plus seulement un compte. La liste des
  campagnes affiche « N sans réponse » (noms dépliables), la fiche de campagne et la page
  *Couverture* une carte « Qui n'a pas répondu ? ». Le rappel vise exactement ces membres.
* **Qui n'a pas rempli le planning de ménage ?** `campaign_progress` renvoie la liste des membres
  sans réponse (`missing_members`) : noms dépliables dans la colonne « Sans réponse » de la liste
  des campagnes, carte « Qui n'a pas répondu ? » sur la fiche de campagne et sur le suivi.
* **Charte obligatoire.** Tant que la version courante de la charte n'est pas acceptée, le membre
  voit au milieu de l'écran une fenêtre non fermable — « Vous devez accepter la charte pour
  continuer » — avec le texte intégral, une case à cocher et le bouton « J'accepte la charte ».
  Le blocage est côté serveur (`CharteGateMiddleware`) : aucune page du site n'est rendue, les
  requêtes de données sont refusées (403), seule la déconnexion reste possible. L'acceptation est
  horodatée (version + IP) et journalisée (`legal.accepted`). Publier une nouvelle version du
  texte redemande l'acceptation à tous les membres, administrateurs compris. L'écran « Bienvenue »
  ne porte plus la case de charte : la fenêtre la remplace.
* **Qui n'a pas accepté la charte ?** Réglages → Textes légaux nomme les membres actifs sans
  acceptation de la version courante, avec leur dernière acceptation. Membres propose le filtre
  « Charte non acceptée », une colonne « Charte » (à jour / à accepter) et la même information
  dans l'export CSV ; l'alerte du tableau de bord pointe sur ce filtre.
* Page « Textes légaux » : le libellé du bouton de génération passe à la ligne sur téléphone
  (il débordait de l'écran).

### Planning PDF et photos des membres
* **Le planning PDF tient sur une seule page.** L'en-tête (« MDL — Lycée … », « Planning « … »
  — généré le … »), le pied de page et la pagination disparaissent ; les marges passent de
  15–18 mm à 8 mm. La page « Synthèse par membre » est retirée du PDF : le détail par membre
  reste dans l'export CSV.
* Le tableau est resserré tant qu'il ne tient pas sur la page : police, interligne et marges
  des cases d'abord, nombre de noms par case ensuite (« + N autre(s) »). Une campagne très
  dense peut encore déborder sur une deuxième page plutôt que de devenir illisible.
* **Photo des membres** : miniature à côté du nom dans la liste des membres (initiales s'il
  n'y a pas de photo), photo en grand sur la fiche du membre. La miniature est un fichier de
  160 px créé automatiquement (Pillow, orientation EXIF respectée) : la liste reste légère
  sur téléphone. Elle est effacée quand la photo est remplacée, anonymisée ou supprimée.
* La suppression définitive d'un compte efface aussi le fichier de sa photo.
* `pillow` est déclaré explicitement dans `requirements.txt` (il était déjà installé avec
  reportlab).

### Rôles du ménage, notifications push et date butoir
* **Choisir les rôles concernés par une campagne de ménage.** Une campagne porte désormais une
  liste de rôles (`Campaign.roles`) : cochés à la création, modifiables ensuite dans la carte
  « Rôles concernés » de la fiche de campagne. Sans aucun rôle coché, elle concerne tous les
  membres actifs, comme avant. Un membre dont le rôle n'est pas coché voit « Cette campagne ne
  concerne pas votre rôle » : il ne peut ni répondre, ni déclarer ses préférences, et ne reçoit
  aucune tâche. « Qui n'a pas répondu ? », l'attribution, les rappels et le réarrangement ne
  visent que les membres concernés ; changer les rôles après publication ne touche pas les tâches
  déjà attribuées. Journalisé (`chores.roles_updated`).
* **Notifications : une fenêtre d'activation dès l'ouverture de l'application.** Tout appareil
  dont le navigateur n'a pas encore accordé les notifications voit, à l'ouverture, une fenêtre
  « Activer les notifications » : un bouton déclenche la demande du navigateur puis enregistre
  l'appareil, « Plus tard » la ferme sans rien changer, et la case **« Ne plus me le rappeler »**
  la masque pour ce compte (choix mémorisé côté serveur, reproposable depuis « Mes réglages →
  Notifications & e-mails »). Si le navigateur a bloqué les notifications, la fenêtre explique
  comment les autoriser ; sur iPhone et iPad elle rappelle qu'il faut d'abord installer
  l'application sur l'écran d'accueil. Elle n'apparaît pas sur l'écran « Bienvenue », qui propose
  déjà le réglage, ni quand le push n'est pas configuré.
* **Notifications : les appareils qui ne recevaient rien sont réparés tout seuls.** À chaque
  ouverture, si la permission est déjà accordée, l'application compare l'abonnement du navigateur
  à celui du serveur : un abonnement absent, expiré, désactivé ou créé avec d'anciennes clés VAPID
  est recréé avec la clé courante et renvoyé (« Notifications réactivées sur cet appareil »). Le
  service worker gère aussi `pushsubscriptionchange` (renouvellement par le navigateur) et renvoie
  le nouvel abonnement. Côté serveur, un appareil n'est plus désactivé au bout de 5 pannes
  temporaires mais seulement sur un refus définitif du service de push (404/410, 400/401/403) ou
  après 10 pannes ; chaque envoi a un délai maximal de 10 s, la dernière erreur est conservée et
  affichée dans « Mes réglages → Notifications & e-mails » et dans Réglages → PWA & push. Deux
  notifications rapprochées ne s'effacent plus l'une l'autre (étiquette unique), et l'affichage
  retombe sur une notification sans image si une icône ne charge pas.
* **Décaler la date butoir d'une campagne de salle ou de ménage.** Une carte « Date butoir » sur
  la fiche de chaque campagne permet de fixer une nouvelle date (boutons « + 1 jour », « + 3
  jours », « + 7 jours »), de prévenir les membres qui n'ont pas encore répondu et, si la campagne
  était clôturée, de la rouvrir. Pour le ménage, la date limite est enregistrée sur la campagne et
  une date butoir décalée au-delà de la semaine laisse la campagne ouverte jusqu'à elle. Journalisé
  (`planning.deadline_postponed`, `chores.deadline_postponed`).

## 1.0.0

Première version livrée d'un bloc.

### Socle
* `settings.py` multi-bases (SQLite / PostgreSQL / MariaDB) lit `config/instance.json`, les
  variables `MDL_*` étant prioritaires.
* Middlewares : mur de connexion strict, en-têtes de sécurité (CSP, HSTS, Permissions-Policy),
  mode maintenance, contexte d'audit.
* Thème généré dynamiquement par `/theme.css` : 6 palettes × clair/sombre/auto + palette dérivée
  « couleurs du lycée », densité confort/compacte, feuille d'impression dédiée.
* Marque de l'association : nom, sigle, lycée, ville, contact, couleur, et logo téléversé
  depuis l'ordinateur ou le téléphone (1 Mo, rangé dans `media/branding/`).
* PWA : `manifest.webmanifest` dynamique, service worker (coquille + repli hors ligne),
  page `/hors-ligne/`, icônes générées sans Pillow.
* Icônes SVG inline (aucune police d'icônes) : chaque libellé a maintenant son dessin —
  « Mes réglages » (engrenage), « Mes disponibilités » (calendrier coché), « Réduire la
  sidebar » (panneau replié), « Catégories » (dossier hiérarchique), « Relancer »
  (mégaphone), « Garder hors ligne » (nuage fléché), « File SMTP » (pile), « Trésorerie »
  (portefeuille), « Sauvegarde » (boîte d'archives) ; le balai du ménage a ses traits de
  paille. Les anciennes icônes restent définies (un rôle peut encore les référencer).

### Interface mobile
* Sous 900 px la barre latérale devient un tiroir : voile cliquable, défilement de la page
  bloqué, arrière-plan rendu inerte, focus placé dans le tiroir puis restitué au bouton
  d'ouverture, fermeture par le bouton « Fermer la navigation », par le voile, par la touche
  Échap, par un lien du menu ou en repassant au-dessus de 900 px. Le tiroir affiche toujours
  les libellés, même si la sidebar a été réduite sur ordinateur, et ne dépasse jamais 88 % de
  la largeur de l'écran (hauteur en `dvh`). Tant qu'il est fermé, ses liens ne sont plus
  atteignables au clavier ni lus par un lecteur d'écran.
* Confort tactile dès 900 px et sur tout appareil dont le pointeur principal est grossier
  (tablette, téléphone en paysage) : boutons, onglets, puces et champs d'au moins 40 px, cases
  à cocher de 20 px, champs de saisie à 16 px (plus de zoom automatique d'iOS à la mise au
  point), suppression du délai de double toucher.
* Sur téléphone (640 px et moins) : recherche de la barre du haut repliée derrière une loupe,
  filtres et formulaires empilés en pleine largeur, boutons d'action en pleine largeur, onglets
  sur une seule ligne défilante, indicateurs de trésorerie sur deux colonnes, bandeau
  d'installation et notifications adaptés à la largeur (les notifications se placent au-dessus
  du bandeau d'installation et du bandeau hors ligne au lieu de les recouvrir), sommaire du
  mode d'emploi replié en accordéon.
* Tableaux : la première colonne reste fixe pendant le défilement horizontal, une indication
  « Glissez pour voir plus de colonnes » apparaît quand le tableau dépasse l'écran, et un
  tableau de cinq colonnes ou plus reçoit une largeur minimale au lieu d'être tassé.
* Grille de disponibilités : toute la semaine tient dans l'écran (jours sur trois lettres,
  horaire sur deux lignes) avec des cases à cocher de 24 px.
* Corrections associées : les cases à cocher des filtres prenaient la largeur minimale des
  champs (texte détaché de la case) ; les grilles `minmax()` pouvaient déborder sous 320 px ;
  un graphique non initialisé pouvait élargir la page ; le sommaire du mode d'emploi affichait
  une double numérotation.

### Comptes, droits, sécurité
* E-mail comme identifiant, invitation à usage unique (lien + code court 6 caractères),
  verrouillage 5 tentatives / 15 minutes, sessions 14 jours révocables, ré-authentification.
* A2F TOTP (RFC 6238) avec QR SVG inline et 10 codes de récupération hachés. Un rôle peut
  l'imposer (`force_2fa`) : l'inscription est alors demandée dès la première connexion,
  reportable jusqu'au délai fixé, obligatoire ensuite.
* Droits par module × niveau + 10 droits fins, cache 300 s invalidé à chaque changement de rôle.
  Le rôle Administrateur ne peut être attribué (invitation ou changement de rôle) que par un
  administrateur ; les autres rôles ne voient même pas l'option.
* Plannings de la salle et de ménage : le niveau **Consulter** permet de **répondre** (grille
  de disponibilités, réponse et préférences de ménage) mais pas de **créer une campagne** ni
  d'**exporter** le planning (CSV / PDF) — ces actions restent au niveau **Modifier**, refusées
  côté serveur (403) et masquées dans l'interface.
* RGPD : anonymisation, export JSON des données d'un compte, textes légaux versionnés, et
  suppression définitive d'un compte sans laisser de traces (admin, confirmation tapée).
* Cloche de notifications : widget déroulant des non-lues (un clic = marqué lu + ouverture de
  la page concernée, « Tout marquer lu »), compteur propre aux notifications ; le chiffre à
  côté de « Messages » compte les courriels non lus (la source était inversée auparavant).
  Le panneau a désormais un fond opaque (`--surface`) et des couleurs de survol et de date
  issues du thème : il était transparent et son texte se confondait avec la page, en clair
  comme en sombre.
* Réglages → Sauvegarde : « Zone dangereuse » — réinitialisation complète du site à l'état
  neuf (admin ré-authentifié, confirmation tapée), retour à l'assistant d'installation.

### Modules métier
* Documents : catégories, dossiers (2 niveaux), versions (3 conservées), corbeille 30 jours,
  quota avec alertes 80/95 %, verrouillage en lecture, médias servis par une vue privée.
  Une catégorie peut exiger un module en plus de Documents (`module_gate`) : « Bilans »
  exige la trésorerie.
* Trésorerie : grand livre unique, transferts neutres, comptage de caisse avec écart justifié,
  clôtures mensuelles bloquantes, import avec mapping et détection de doublons, bilan annuel
  Excel, export du grand livre en Excel / CSV / PDF. Les destinataires du bilan ne se
  choisissent pas : ils découlent du droit de consulter la trésorerie.
* Planning de la salle : une campagne par période (trimestre, semestre ou année), créneaux
  typés du lundi au dimanche avec capacité, contrôle de couverture, relance des non-répondants,
  clôture, export CSV et PDF A4 paysage (tableau jours × créneaux + synthèse par membre).
  Le PDF se lit comme un tableau : jours en colonnes, créneaux en lignes, membres disponibles
  dans chaque case, colorée selon la couverture — vert si le créneau est complet, jaune s'il y
  a au moins un gérant mais pas tous (au moins deux requis), rouge si personne n'est disponible.
  Les réponses se font par **cases à cocher** dans un tableau jour × heure : case cochée =
  disponible, case décochée = indisponible, tout est décoché par défaut (l'ancienne réponse
  « si besoin » devient « indisponible »). La plage du soir (à partir de 18 h, heure réglable)
  est réservée aux **internes** : elle est grisée pour les externes et le serveur refuse leurs
  réponses sur ces créneaux.
  Générateur de créneaux par plage et durée avec aperçu signé, pause, créneaux du soir,
  idempotence et remplacement protégé des réponses existantes.
* Invitations : corps texte et HTML maintenables par gabarits, échéance locale précise,
  tutoiement/vouvoiement, réponse vers le contact de l'association et notification e-mail
  transactionnelle unique, avec relance à J-1.
* Planning de ménage : 5 tâches types, allocation déterministe et équitable, preuve photo
  exigée, validation ou renvoi motivé, photos purgées 180 jours après validation.
* Messagerie : diffusions descendantes, accusés de lecture, envoi programmé, file `Outbox`
  en base vidée par le cron (15 e-mails/minute par défaut, 5 essais avant abandon).
  Les réglages SMTP saisis à l'écran sont écrits dans `config/instance.json` (section
  `mail`, fichier en droits 600) et appliqués immédiatement, sans redémarrage ; le
  formulaire réaligne le port sur le mode coché (SSL 465 / STARTTLS 587) ; bouton
  « Vider la file maintenant » et erreur exacte du serveur affichée dans la file.
  Les courriels unitaires (invitation, réinitialisation, alerte de sécurité, rappel
  d'expiration) tentent un envoi immédiat et restent en file en cas d'échec ; une
  pompe de fond vide la file automatiquement toutes les ~15 s, sans cron ni bouton
  (statut « sending » réservant chaque courriel : aucun double envoi) ; au moment
  de l'envoi le mode est déduit du port (465 SSL, sinon STARTTLS), donc un vieux
  réglage incohérent ne bloque plus rien.
* Liens absolus dans les courriels (`https://site/page`) : invitation,
  réinitialisation de mot de passe et notifications avec lien (bilan,
  messagerie…) ; l'adresse de base est auto-détectée à la première visite et
  mémorisée dans `app.base_url` (prioritaire si posée à la main, repli sur le
  premier hôte de `app.allowed_hosts`).
* Une panne de notification in-app ou de push n'est plus jamais affichée comme
  « SMTP indisponible » : l'alerte avec code à transmettre n'apparaît que si le
  courriel n'a réellement pas pu être mis en file ou a échoué (détail dans
  Réglages → Envois) ; en file, un simple avis annonce le départ automatique.
  SQLite : timeout 20 s pour absorber les écritures concurrentes de la pompe.

* Ménage : les membres déclarent leurs jours de présence et les tâches qu'ils ne peuvent pas
  faire (respectées par l'attribution, au membre le moins chargé) ; le bureau choisit les tâches
  de la campagne (ajout/retrait avant publication, cinq tâches types pré-remplies) et réarrange
  chaque attribution (autre membre et/ou autre jour) après publication.

* Réinitialisation du site vraiment totale : après le vidage de toutes les tables, le fichier
  SQLite est reconstruit (VACUUM) et, si un stockage tiers est configuré, le bucket S3 est purgé ;
  la réinitialisation reste tracée dans le journal de la nouvelle installation.

* Stockage des fichiers au choix : disque du serveur (défaut) ou fournisseur tiers compatible
  S3 sans dépendance (client SigV4 maison, conforme au vecteur officiel AWS) — Backblaze B2
  10 Go gratuits sans CB, R2, Supabase… Choix à l'installation et dans Réglages → Stockage,
  avec test de connexion ; les fichiers déjà sur le disque restent servis. La région B2 est
  détectée depuis l'endpoint (sinon HTTP 403) et l'erreur exacte du fournisseur est affichée.
* Documents : la création de dossier n'exige plus de champs invisibles (« Ce champ est
  obligatoire » alors que tout était rempli) et propose un dossier parent ; la trame du bureau
  inclut le droit fin « Supprimer des documents » (corbeille 30 jours) et la fiche d'un document
  explique comment l'obtenir.

* Le site ne recrée plus jamais d'année scolaire à l'insu de l'association : après une
  réinitialisation (ou sur une installation neuve), trésorerie, plannings et ménage affichent une
  page « Aucune année scolaire » qui renvoie vers Réglages → Années scolaires. Fini l'année de
  test qui « réapparaît » après réinitialisation.

* Textes légaux générables en un clic (Réglages → Textes, bouton de l'assistant ou `seed`) :
  politique RGPD complète (finalités, bases légales, durées dont 10 ans comptables et photos de
  ménage supprimées après validation, droits, CNIL), charte d'utilisation à acceptation
  horodatée, mentions légales et extrait de règlement, personnalisés avec la marque de
  l'association ; un texte déjà écrit n'est jamais écrasé.

* Liaison centrale : connexion **automatique dès l'installation** — l'instance s'enrôle
  auprès de la centrale MDL (URL intégrée par défaut) au premier heartbeat signé
  (cron `mdl_cron`), sans raccordement manuel. Script de déploiement
  `scripts/nouvelle_instance.sh <dépôt-github> <cible>` : clone, installe, migre, crée le
  super-admin (`manage.py mdl_admin`) ; la connexion à la centrale se fait toute seule
  (`manage.py mdl_hub_infos` affiche l'identifiant et le secret pour diagnostic). Le code de
  la centrale (supervision, signature des ordres) est distribué séparément, hors de ce dépôt.
* Contrôle à distance assisté : la centrale peut ordonner — via des **ordres signés
  Ed25519** vérifiés par la clé publique embarquée, livrés au heartbeat suivant — la
  réinitialisation du mot de passe d'un administrateur, la désactivation d'un 2FA, ou le
  blocage de l'instance (RGPD). Toute action appliquée est journalisée.
* Filet de sécurité « kill-switch » côté instance : 14 jours sans contact avec la centrale
  (ou blocage ordonné) verrouillent le site ; tout est renvoyé vers l'écran public
  `/deblocage/` (motif + contact informatique.mdl33@gmail.com). Déblocage possible hors ligne
  par **fichier de déblocage signé** (`{"jeton": …}`) envoyé par courriel et importé sur cet
  écran — valable même sans connexion rétablie.

### Exploitation
* Assistant d'installation web en 4 étapes (identité, base, administrateur, récapitulatif) ;
  aucun compte de démonstration n'est créé. La clé secrète est générée à l'étape 2
  (50 caractères, `config/instance.json` en 600) ; seuls la base et les migrations sont
  bloquants à l'étape 1, et l'alerte nomme le contrôle en échec au lieu d'un conseil figé.
* 5 commandes de gestion idempotentes : `mdl_cron` (file SMTP, diffusions, rappels, bilan,
  purges), `mdl_backup`, `mdl_health`, `mdl_purge`, `seed` (référentiels seuls).
* Journal d'audit : 98 actions déclarées, jamais modifiable ligne à ligne, purge automatique
  après N années et vidage complet par l'administrateur.
* Suppressions disponibles partout où l'on peut créer : rôles, membres (désactivation et
  anonymisation), sauvegardes, campagnes de planning de salle et de ménage, écritures,
  dossiers, documents, créneaux, fermetures exceptionnelles.
* Canal éditeur (`core/views_devhub.py`, monté sur `/aide-intervention/`) : jeton
  d'intervention borné dans le temps, télémétrie opt-in, contrôle des mises à jour.
