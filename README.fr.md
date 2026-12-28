# Delta Dore Tydom

[English](README.md) | **Français**

[![Licence][license-shield]](LICENSE)

[![BuyMeCoffee][buymecoffeebadge]][buymecoffee]

Ce dépôt contient un *composant personnalisé* pour
[Home Assistant](https://www.home-assistant.io/).

L'intégration `Delta Dore Tydom` permet de surveiller et de piloter votre
[passerelle domotique Delta Dore Tydom](https://www.deltadore.fr/).

Elle peut fonctionner en mode local ou cloud, selon sa configuration. La
passerelle Delta Dore peut être détectée par découverte DHCP.

![Version GitHub](https://img.shields.io/github/release/CyrilP/hass-deltadore-tydom-component)
[![hacs_badge](https://img.shields.io/badge/HACS-Default-orange.svg)](https://github.com/hacs/integration)

## Sommaire

- [Fonctionnalités principales](#fonctionnalités-principales)
- [Matériel testé](#matériel-testé)
- [Prérequis](#prérequis)
- [Installation](#installation)
- [Configuration](#configuration)
- [Dépannage](#dépannage)
- [Association, identification et dissociation radio](#association-identification-et-dissociation-radio)
- [Guides d'association illustrés](#guides-dassociation-illustrés)
- [Capturer les données d'un appareil non pris en charge](#capturer-les-données-dun-appareil-non-pris-en-charge)
- [Gestion à distance TYXAL+](#gestion-à-distance-tyxal)
- [Lecture de la programmation TYDOM — expérimentale](#lecture-de-la-programmation-tydom--expérimentale)
- [Limites connues](#limites-connues)
- [Sécurité](#sécurité)
- [Contribuer](#contribuer)

**Cette intégration configure les plateformes suivantes.**

Plateforme | Description
-- | --
`alarm_control_panel` | Pilote une alarme TYXAL.
`binary_sensor` | Indique les états binaires, les diagnostics et le drapeau de mise à jour de la passerelle.
`button` | Fournit des commandes sans état, notamment pour les portails, portes de garage et alarmes.
`climate` | Pilote le chauffage, la climatisation et la ventilation.
`cover` | Pilote les volets, stores et bannes.
`event` | Signale les appuis sur les télécommandes et interrupteurs physiques.
`light` | Pilote les éclairages et variateurs, y compris la couleur et la température de blanc des ampoules qui les annoncent.
`lock` | Pilote une serrure.
`number` | Modifie les paramètres numériques réglables exposés par un appareil.
`scene` | Active les scénarios TYDOM.
`select` | Modifie les paramètres à choix multiple exposés par un appareil.
`sensor` | Indique les mesures et informations des appareils.
`switch` | Pilote les sorties binaires, prises et moments TYDOM.
`update` | Signale les mises à jour du micrologiciel annoncées par TYDOM et permet de lancer l’installation ; la version cible n’étant pas fournie, Home Assistant affiche `latest`.
`weather` | Indique les informations météorologiques.

### Fonctionnalités principales

- Reçoit les changements d'état publiés en direct par la passerelle et utilise
  l'intervalle de rafraîchissement configuré pour réconcilier les données qui
  ne sont pas envoyées automatiquement.
- Expose les véritables groupes TYDOM d'éclairage, de prises, de volets et de
  bannes sous forme d'entités Home Assistant natives, y compris les groupes
  globaux fournis par la passerelle lorsqu'ils existent.
- Regroupe les scénarios `TWC_UP`, `TWC_DOWN` et `TWC_STOP` générés par Tywell
  dans un seul volet natif, en utilisant le retour des volets ciblés lorsqu'il
  est disponible.
- Conserve les capteurs du boîtier mural Tywell, la régulation par zone et les
  commandes météo ou volets associées sur le même appareil physique, quelle
  que soit la disposition des points de terminaison annoncée par TYDOM.
- Expose les modes et zones d'alarme, l'historique et l'acquittement des
  événements, les produits signalés par la centrale comme empêchant
  l'armement, l'auteur de la dernière transition d'état, les opérations de
  maintenance à distance et d'armement forcé confirmées, ainsi que les
  événements d'automatisation natifs des interrupteurs et télécommandes
  compatibles.
- Ajoute, identifie et dissocie proprement les produits radio compatibles
  depuis la page de la passerelle, avec des guides propres à chaque modèle et
  une actualisation automatique de l'inventaire après succès.

- Expose l'humidité actuelle sur les entités de climat lorsque TYDOM annonce
  `hygroIn`, ainsi qu'un capteur d'humidité natif lorsque cette mesure est
  fournie. Le mode Absence de TYDOM correspond à la présélection Away de Home
  Assistant lorsqu'il est annoncé ou reçu ; les commandes ne sont permises que
  si les métadonnées l'indiquent comme modifiable. `ANTI_FROST` correspond
  à Frost sur les thermostats de zone réversibles.
- Préserve les consignes de climat modifiables des zones Tywell Control et
  Typass ATL lorsque les données arrivent avant les métadonnées facultatives.
  Regroupe les scénarios de volets par contrôleur et cibles exactes, afin qu'un
  Tywell Control ne remplace pas les commandes d'un autre.
- Partage un seul appareil météo lorsque plusieurs Tywell Control utilisent le
  même point de terminaison, avec l'entité météo et ses capteurs associés.
  Les relevés comprennent la température extérieure, les conditions météo,
  les puissances actuelle et quotidienne et la température extérieure maximale
  du jour.
- Expose une entité de mise à jour Home Assistant lorsque la passerelle signale
  une mise à jour du micrologiciel. L'installation utilise la commande de mise
  à jour TYDOM ; la version cible n'étant pas fournie, Home Assistant affiche
  `latest`.
- Télécharge les diagnostics de l'intégration et de chaque appareil. Ils
  utilisent les données déjà détenues par l'intégration ; Home Assistant masque
  les champs sensibles connus.
- Utilise `deltadore_tydom.set_mode_using_stored_pin` dans les automatisations
  pour armer ou désarmer TYXAL+ avec le PIN enregistré pour cette entrée. Le
  panneau d'alarme manuel continue de demander le PIN.

### Matériel testé

L'intégration s'appuie sur les capacités des appareils : les équipements
compatibles sont découverts à partir des types d'utilisation et métadonnées
annoncés par TYDOM, et non à partir d'une liste figée de modèles. Le matériel
et les configurations ci-dessous ont été testés par des contributeurs ; cette
liste de compatibilité n'est pas exhaustive.

Catégorie | Matériel ou configuration confirmés | Prise en charge dans Home Assistant
-- | -- | --
Alarme et sécurité | TYXAL+, CS8000, CSX40 et détecteurs de fumée DFR TYXAL+ | Pilotage de l'alarme, modes par zone, diagnostics, état de détection de fumée, historique et acquittement des événements, ainsi que la gestion à distance des produits et zones compatibles.
Chauffage et régulation | Tybox 5101 avec Typass ATL, Tywell Control, Tywell 2050, têtes thermostatiques TRV 1.0, TYXIA 1137, Calybox et RF 6600 FP | Régulation par zone, températures, consignes de chauffage et de refroidissement, modes de fonctionnement, humidité, batterie et commandes de chauffage ou de fil pilote annoncées par l'appareil.
Suivi énergétique | TYWATT 1000, TYWATT 2000 et TYWATT 5400 avec EMIC ; Delta Dore Easy Plug | Mesures de puissance, courant et énergie, y compris les canaux de chauffage, d'eau chaude sanitaire et de refroidissement lorsqu'ils sont annoncés. Les points de terminaison Easy Plug qui publient des données énergétiques exposent aussi la puissance instantanée et l'énergie cumulée utilisables dans le tableau de bord Énergie de Home Assistant.
Portails et portes de garage | Récepteurs à contact sec TYXIA 4620, et points de terminaison de portail ou garage annonçant un retour `level` lisible | Les récepteurs à contact sec utilisent un bouton impulsionnel reproduisant la séquence ouverture/arrêt/fermeture. Les points de terminaison disposant d'un retour exposent une entité `cover` native avec état ouvert/fermé et position lorsqu'ils sont fournis.
Éclairage et commutation | Récepteurs TYXIA 4910 à sortie fixe et TYXIA 4940 à variation configurés dans l'usage `Autres` de TYDOM, TYXIA 6610, Delta Dore Easy Plug, équipements X3D compatibles et ampoules Zigbee Hue `LCA008` et `LCA016` | Éclairages, luminosité, couleur et température de blanc, interrupteurs et prises selon les capacités annoncées par le point de terminaison.
Ouvertures et protections solaires | Volets roulants TYMOOV et Well'com, installations BSO, volets Zigbee Profalux `MOT-C1Z06F` et `MOT-C1Z10F`, bannes TYXIA 5731, ouvrants K-Line DVI et portes K-Line POD | Volets natifs avec montée, descente, arrêt et position lorsqu'ils sont annoncés ; les commandes et positions des bannes sont converties selon la sémantique ouverture/fermeture de Home Assistant ; l'état d'ouverture ou de contact est exposé lorsqu'un retour est fourni.
Commandes physiques | Interrupteurs muraux TYXIA 2600, télécommandes TYXIA 1410 et télécommandes TL 2000 Tyxal+ | Événements Home Assistant natifs utilisables dans les automatisations, avec diagnostic de batterie lorsqu'il est fourni.
Capteurs | Tysense Sun et Tysense Thermo/SE 2000 | Irradiance solaire en W/m², température extérieure et diagnostics associés lorsqu'ils sont fournis.
Groupes et automatisation | Groupes d'éclairage, de prises, de volets et de bannes fournis par la passerelle ; scénarios et moments TYDOM ; scénarios de volets Tywell | Éclairages, interrupteurs et volets groupés natifs, activation des scénarios, interrupteurs de moments et un volet unique regroupant les commandes Tywell.
Ventilation | Naviclim Atlantic 875311 | Régulation, modes de fonctionnement et vitesses de ventilation prises en charge.

Les appareils absents de cette liste peuvent néanmoins fonctionner entièrement
ou exposer une partie utile de leurs attributs. Lorsque vous signalez un
appareil non testé, joignez des données de débogage anonymisées afin d'étendre
la prise en charge sans coder en dur une installation particulière.

## Prérequis

- Home Assistant 2024.7.0 ou version ultérieure.
- HACS 2.0.1 ou version ultérieure pour une installation ou une mise à jour
  effectuée avec HACS.
- Un accès réseau depuis Home Assistant vers la passerelle TYDOM locale ou
  `mediation.tydom.com`, selon l'hôte configuré.

## Installation

La méthode recommandée consiste à installer l'intégration Delta Dore Tydom
avec HACS.

Ajoutez l'intégration depuis la page **Paramètres > Appareils et services** de
Home Assistant.

[![Ouvrir votre instance Home Assistant et commencer à configurer une nouvelle intégration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=deltadore_tydom)

### Installation manuelle

1. Ouvrez le répertoire de configuration Home Assistant contenant
   `configuration.yaml`.
1. Créez le répertoire `custom_components` s'il n'existe pas encore.
1. Dans `custom_components`, créez un répertoire nommé `deltadore_tydom`.
1. Téléchargez tous les fichiers du répertoire
   `custom_components/deltadore_tydom` de ce dépôt.
1. Placez les fichiers téléchargés dans le nouveau répertoire
   `custom_components/deltadore_tydom`.
1. Redémarrez Home Assistant.
1. Ouvrez **Paramètres > Appareils et services**, sélectionnez
   **Ajouter une intégration**, puis recherchez **Delta Dore Tydom**.

### Mise à jour

Pour une installation HACS, installez la mise à jour proposée par HACS. Chaque
version publiée fournit une archive `deltadore_tydom.zip` générée, contenant
une version cohérente de l'intégration.

Pour une installation manuelle, remplacez la totalité du répertoire
`custom_components/deltadore_tydom` par les fichiers d'une même version, puis
redémarrez Home Assistant. Ne mélangez pas des fichiers individuels provenant
de versions ou de branches de test différentes.

## Configuration

La configuration s'effectue depuis l'interface de Home Assistant.

### Modes de connexion

Le mode de configuration sélectionné détermine la manière dont le mot de passe
de la passerelle TYDOM est obtenu. L'hôte détermine si la connexion elle-même
est locale ou utilise le service de médiation Delta Dore.

Mode | Identifiants | Connexion
-- | -- | --
Cloud | Saisissez l'adresse e-mail et le mot de passe du compte Delta Dore. L'intégration récupère automatiquement le mot de passe de la passerelle correspondante. | Utilisez le nom d'hôte ou l'adresse IP de la passerelle pour une connexion locale, ou `mediation.tydom.com` pour une connexion cloud.
Manuel | Saisissez directement le mot de passe de la passerelle TYDOM. Aucun compte Delta Dore n'est nécessaire pendant la configuration. | Normalement le nom d'hôte ou l'adresse IP de la passerelle locale ; tout hôte compatible explicitement configuré est accepté.
Appairer en local avec le bouton de la passerelle | Saisissez le nom d'hôte ou l'adresse IP locale de la passerelle et son adresse MAC. Aucun mot de passe de passerelle ni compte Delta Dore n'est nécessaire. | Connexion LAN locale directe uniquement ; ni la médiation ni le cloud Delta Dore ne sont utilisés.

Home Assistant conserve le mot de passe de la passerelle dans la configuration
de l’intégration pour pouvoir se reconnecter après un redémarrage. En mode cloud,
l’adresse e-mail du compte est également conservée pour la reconfiguration, mais
pas le mot de passe du compte Delta Dore. Les sauvegardes de configuration Home
Assistant doivent être traitées comme des données sensibles.

### Champs de configuration

Champ | Obligatoire | Description
-- | -- | --
Hôte | Oui | Nom d'hôte ou adresse IP du TYDOM local, ou `mediation.tydom.com` pour une connexion cloud.
Adresse MAC | Oui | Adresse MAC de la passerelle sous la forme de 12 caractères hexadécimaux sans séparateurs.
E-mail et mot de passe Delta Dore | Mode cloud | Identifiants du compte Delta Dore contenant la passerelle. Ils servent à récupérer son mot de passe de passerelle ; le mot de passe du compte n'est pas conservé. Après un changement de mot de passe Delta Dore, utilisez **Reconfigurer** sur l'intégration pour le saisir à nouveau.
Mot de passe TYDOM | Mode manuel | Mot de passe de la passerelle, différent du mot de passe ordinaire du compte Delta Dore.
Intervalle de rafraîchissement | Oui | Intervalle de rafraîchissement périodique compris entre 1 et 1 440 minutes ; la valeur par défaut est de 30 minutes. Les événements transmis en temps réel restent actifs entre les rafraîchissements.
Zones Présent, Absent et Nuit | Non | Identifiants de zones TYXAL compris entre 0 et 8, séparés par des virgules, par exemple `1,2,4`. Chaque champ définit les zones armées par le mode d'alarme Home Assistant correspondant.
Code PIN de l'alarme | Non | Nécessaire pour modifier le mode de l'alarme depuis Home Assistant ; inutile pour consulter uniquement son état.
Mode des entités | Oui | **Complet (toutes les entités)** par défaut, ou **Simplifié (entités essentielles)** pour désactiver les entités techniques.

Après la configuration, ouvrez le menu **Configurer** de l'intégration pour
modifier l'intervalle de rafraîchissement, les zones d'alarme, le code PIN ou le mode des entités.

### Mode complet ou simplifié

Choisissez ce mode pendant la configuration initiale ou ensuite dans
**Configurer → Configurer**. Il s'applique à tous les appareils de cette entrée
d'intégration.

- **Complet** conserve les réglages habituels des entités ; une mise à jour ne
  modifie pas les installations existantes.
- **Simplifié** conserve les commandes quotidiennes et les mesures utiles :
  éclairages, volets, réglages du chauffage, événements des boutons de
  télécommande, détection d'ouverture, de fumée et de fuite, températures et
  mesures d'énergie. L'état de l'alarme, les événements en attente, les défauts
  de pile et de transmission restent disponibles, ainsi que les alertes de pile
  des détecteurs de fumée. Les registres techniques, informations de firmware et
  commandes de maintenance/configuration sont désactivés.

Les entités désactivées restent dans le registre Home Assistant avec les mêmes
identifiants. Réactivez celles dont vous avez besoin dans **Paramètres → Appareils
et services → Entités**, avec le filtre des entités désactivées. Les changements
individuels sont conservés lors d'un rechargement des appareils ou d'un
redémarrage de Home Assistant.

Passer une installation existante en mode simplifié désactive aussi ses entités
techniques : vérifiez auparavant les automatisations et tableaux de bord qui
les utilisent. Revenir au mode complet réactive uniquement les entités
désactivées par ce mode, pas celles désactivées manuellement ni les commandes
désactivées par défaut.

### Appairer en local avec le bouton de la passerelle

Utilisez ce mode lorsque la passerelle est joignable sur le réseau local mais
que son mot de passe local est inconnu. Il nécessite un accès physique à la
passerelle :

1. Sélectionnez **« Appairer en local avec le bouton de la passerelle »** et remplissez tous les champs.
1. Effectuez un appui **bref** sur le bouton physique de la passerelle.
1. Validez immédiatement le formulaire déjà rempli dans Home Assistant.

L'appui bref ouvre une courte fenêtre d'appairage local. Pendant cette fenêtre,
l'intégration récupère une seule fois le secret local de la passerelle, le
valide avec la connexion Digest locale normale, puis l'enregistre dans l'entrée
de configuration. Le secret n'est ni affiché ni journalisé. Les connexions
ultérieures de cette entrée restent locales et ne nécessitent plus d'appui sur
le bouton.

Cette fonctionnalité ne réinitialise pas la passerelle, ne modifie pas son mot
de passe, ne supprime aucun produit et n'altère aucune association. Elle
n'utilise pas le cloud Delta Dore. Une entrée distincte configurée en
cloud/médiation continue à utiliser sa propre connexion configurée.

### Noms des entités

Les mesures, réglages, diagnostics et commandes de la passerelle portent des
noms explicites pour toutes les familles d’appareils prises en charge. Les noms
sont traduits pour toutes les familles en français, anglais britannique,
allemand, espagnol, italien, portugais, néerlandais et polonais, selon la langue
de Home Assistant. Les ressources en tchèque et en norvégien bokmål ajoutent
aussi l'appareil météo partagé de Tywell et ses relevés, ainsi que certains noms
de capteurs et d'entités de diagnostic courants. La couverture varie selon
l'entité parmi les dix locales ; les libellés sans traduction restent en
anglais.

Les huit capteurs de distribution et d'index du TYWATT 1000 RT 2012
utilisent la terminologie Delta Dore en français, anglais, allemand, espagnol,
italien et portugais ; le néerlandais et le polonais utilisent les libellés
anglais. Ces noms ne modifient ni les attributs du protocole ni les identifiants
des entités.

Les noms des appareils et scènes choisis dans TYDOM, ainsi que les noms
personnalisés dans Home Assistant, sont conservés. Les identifiants existants et
les références des automatisations restent valides. Les attributs inconnus
annoncés par un nouveau micrologiciel conservent un nom technique lisible
jusqu’à l’ajout d’un libellé adapté.

### Commandes des thermostats et limites de consigne

L’entité climate utilise les limites actuelles de chauffage ou de refroidissement de l’appareil, y compris les limites installateur remontées par TYDOM. Les températures hors limites sont refusées avant l’envoi d’une commande.

L’Arrêt général est prioritaire sur les commandes de zone. Lorsqu’il est actif, Home Assistant désactive les changements de mode, de préréglage et de consigne des zones ; une commande de zone ne relance jamais le chauffage de toute l’installation. Réactivez d’abord le mode général dans TYDOM. Pour les zones pilotées par `localMode`, l’état Arrêt correspond à `localMode: STOP` ou `ANTI_FROST`. Un état distinct `thermicLevel: ANTI_FROST` sur une zone activée (`localMode: NORMAL`) conserve le mode Chauffage avec l’action Inactif. Les valeurs de hors-gel ne sont pas affichées comme une consigne normale de chauffage, y compris la valeur trompeuse de 30 °C remontée par certaines zones.

Si une zone activée reste en hors-gel après la reprise du chauffage général, une demande explicite de mode Chauffage peut réutiliser sa dernière consigne de chauffage confirmée. Cela ne change jamais le mode général et n’envoie aucune température par défaut. Si aucune consigne valide n’a été reçue depuis le démarrage ou la reconstruction de l’inventaire, choisissez-en une explicitement avec `climate.set_temperature`. Un retour réel de température reste nécessaire pour confirmer cette demande de consigne.

Le capteur binaire de diagnostic **Commande en attente** s’active lorsque Home Assistant envoie une demande de mode, de consigne ou de préréglage. Pour toutes les entités climate, chauffage et climatisation compris, la consigne demandée s’affiche immédiatement pendant l’attente de confirmation. La consigne réelle reste accessible dans l’attribut climate `reported_temperature` : la fin de l’envoi réseau ne confirme pas le changement physique. L’indicateur se désactive lorsqu’une mise à jour TYDOM rapporte la valeur demandée, ou si l’envoi échoue. Plusieurs demandes en attente sont confirmées séparément.

Les demandes de mode et de préréglage publient leur état d’attente sur ce capteur de diagnostic sans republier le mode ou le préréglage inchangé de l’entité climate. Celle-ci est mise à jour lors d’un retour TYDOM ou d’un changement de la consigne affichée. Pour suivre immédiatement l’état d’une commande, utilisez le capteur de diagnostic et ses attributs ; les attributs de suivi de l’entité climate reflètent son dernier état publié.

Si l’envoi échoue, la consigne affichée revient à la dernière valeur remontée par TYDOM. Après deux minutes sans retour correspondant, le statut devient `unconfirmed`, l’indicateur se désactive et la consigne affichée revient à la valeur remontée. Cela ne prouve pas que la commande a échoué ; un retour ultérieur peut encore la confirmer. Aucune nouvelle commande n’est envoyée automatiquement. Les valeurs demandées et `command_status` sont aussi disponibles dans les attributs climate. Les demandes en attente sont effacées au déchargement de l’intégration.

### Mode général de chauffage et de climatisation

Sur les passerelles compatibles, **Mode général** apparaît dans la section **Commandes** de la fiche de la passerelle. Ce contrôle est distinct des entités climate des Tybox, Tywell Control et autres zones. Les choix proviennent des capacités annoncées par la passerelle : Arrêt, Chauffage et, lorsqu’ils sont pris en charge, Climatisation, Ventilation ou Déshumidification. Absence utilise la commande générale d’absence distincte ; choisir un mode normal désactive d’abord l’Absence générale. Les absences temporisées existantes sont affichées sans modifier leur échéance.

Le contrôle suit l’état remonté par la passerelle. Mixte est un état d’affichage agrégé, jamais une commande de chauffage ou de climatisation. Les demandes générales utilisent directement les ressources de la passerelle ; elles ne réécrivent pas les consignes et n’envoient pas une série de commandes aux zones. Les firmwares qui ne disposent pas de ces ressources facultatives n’exposent pas de contrôle général trompeur.

### Entités de diagnostic

Les compteurs internes (`activationCpt`, `activationIndex`, `indexTimeOn`,
`timeOnCpt`), identifiants d'appareil et de zone (`uid`, `area_id`), registres de
tâches (`jobs`, `jobsMP`, `jobsRM`), états de délestage (`loadSheddingOn`) et de
maintenance (`maintenanceNeeded`) apparaissent dans la section **Diagnostic**
de Home Assistant lorsqu'ils sont fournis par l'appareil. Ce classement
s'applique aux capteurs et capteurs binaires de toutes les familles d'appareils.

Ces entités conservent leurs identifiants et leurs valeurs pour les
automatisations existantes. Ce classement ne les désactive pas et ne modifie
pas vos choix d'activation ou de désactivation. Température, humidité, consignes
et réglages de fonctionnement restent dans la vue principale.

### Mode de fonctionnement du thermostat

Lorsque TYDOM remonte `useMode`, le nouveau capteur Enum **Mode du thermostat** affiche **Programmation**, **Dérogation** ou **Manuel** dans la section principale Capteurs. Il suit le retour réel de l’appareil, avec des libellés dans les dix langues prises en charge. Ses états HA sont `sched`, `override` et `manual`, car les traductions natives des états exigent des clés en minuscules.

Le capteur **Mode de fonctionnement** existant conserve son identifiant et les états bruts `SCHED`, `OVERRIDE` et `MANUAL` pour les automatisations existantes. Les deux capteurs observent le même registre sans envoyer de commande ni modifier la programmation. Une valeur ajoutée par un futur firmware reste visible en minuscules dans le nouveau capteur Enum ; le capteur d’origine conserve sa valeur brute exacte.
Les mesures de l'API, du protocole, des versions logicielles et de l'état des
mises à jour de la passerelle sont également diagnostiques lorsqu'elles sont
disponibles.

### Télécharger les diagnostics

Téléchargez les diagnostics depuis la page de configuration de l'intégration ou
depuis la page d'un appareil. Le fichier est constitué de données déjà détenues
en mémoire par l'intégration et ne déclenche aucune requête supplémentaire vers
la passerelle. Home Assistant masque les champs sensibles connus ; vérifiez
néanmoins le fichier avant de le partager publiquement.

## Dépannage

### Activer la journalisation de débogage

Ouvrez **Paramètres > Appareils et services**, sélectionnez **Delta Dore
Tydom**, ouvrez le menu à trois points et sélectionnez **Activer la
journalisation de débogage**. Reproduisez le problème, puis utilisez le même
menu pour désactiver la journalisation de débogage et télécharger le journal
obtenu.

Pour enregistrer le comportement au démarrage, ajoutez la configuration
suivante à `configuration.yaml`, puis redémarrez Home Assistant :

```yaml
logger:
  default: info
  logs:
    custom_components.deltadore_tydom: debug
```

Toutes les passerelles et tous les produits ne prennent pas en charge les
points de terminaison TYDOM facultatifs. Leur absence est journalisée au niveau
DEBUG ; les erreurs HTTP des requêtes réellement exécutées restent des
avertissements.

### Erreurs d'authentification et de communication

Erreur | Signification | Vérifications
-- | -- | --
Erreur d'authentification | Les identifiants fournis ou récupérés ont été refusés. | En mode Cloud, vérifiez l'adresse e-mail Delta Dore, le mot de passe du compte et l'adresse MAC de la passerelle. En mode Manuel, vérifiez que vous avez saisi le mot de passe de la passerelle TYDOM, et non celui du compte Delta Dore.
Erreur de communication | Home Assistant n'a pas pu joindre l'hôte configuré ou terminer la connexion. | Vérifiez le nom d'hôte ou l'adresse IP, l'accès au réseau local, le DNS, l'alimentation de la passerelle et, pour un accès cloud, la connectivité avec `mediation.tydom.com`.

En connexion locale, l'intégration utilise automatiquement le domaine HTTP
Digest annoncé par la passerelle. Aucun paramètre de domaine distinct n'est
nécessaire. Cela prend notamment en charge les passerelles dont le firmware
utilise un domaine différent, y compris le Hub Tyxal+ en version 3.25.x. Si une
connexion locale se ferme immédiatement après l'authentification, mettez à jour
l'intégration et joignez un journal de débogage à un nouveau ticket.

### L'appairage local par bouton ne se termine pas

Vérifiez que Home Assistant peut joindre le nom d'hôte ou l'adresse IP locale
de la passerelle et que tous les champs du formulaire étaient remplis avant
l'appui. Effectuez un appui **bref**, puis validez immédiatement le formulaire :
la fenêtre d'appairage local est courte. L'intégration n'interroge pas la
passerelle et ne réessaie pas en arrière-plan ; un nouvel essai nécessite donc
un nouvel appui bref.

### Les relevés TYWATT n'apparaissent pas immédiatement

Les données énergétiques des TYWATT 1000, TYWATT 2000 et TYWATT 5400/EMIC
peuvent ne pas toutes apparaître immédiatement après la configuration ou un
redémarrage. L'intégration interroge les données énergétiques TYWATT enregistrées
une première fois au démarrage, puis selon l'intervalle de rafraîchissement
configuré, qui est de 30 minutes par défaut. La passerelle ou l'équipement de
mesure peut également ne fournir une nouvelle valeur que lorsque son propre
compteur est actualisé.

Pour demander un relevé supplémentaire sans attendre la prochaine interrogation
planifiée, ouvrez l'appareil TYWATT concerné et appuyez sur **Actualiser les
données énergétiques**. Laissez également à Home Assistant le temps de créer les
statistiques à long terme avant qu'un nouveau capteur compatible apparaisse dans
le tableau de bord Énergie.

### Supprimer les appareils obsolètes

Ouvrez **Paramètres > Appareils et services > Delta Dore Tydom > Appareils**,
ouvrez le menu de l'appareil obsolète et sélectionnez **Supprimer l'appareil**.
Cette opération supprime son entrée du registre des appareils Home Assistant ;
elle ne supprime rien de la passerelle TYDOM ni de l'application officielle.
L'appareil peut être découvert de nouveau si la passerelle continue à
l'annoncer.

Après un changement de configuration, une ancienne entrée peut d'abord
apparaître comme **Indisponible** ou **Plus fournie**. Vérifiez que l'appareil
de remplacement est présent et fonctionne avant d'utiliser **Supprimer
l'appareil**.

## Association, identification et dissociation radio

La carte **Configuration** de l'appareil passerelle TYDOM/Tywell fournit les
commandes de gestion radio. Elles agissent sur la passerelle physique : ce ne
sont pas des étapes à effectuer dans l'application mobile TYDOM.

### Associer un nouveau produit radio depuis Home Assistant

1. Ouvrez l'appareil **passerelle TYDOM/Tywell**, et non un récepteur ou une
   télécommande déjà existante.
2. Dans **Configuration**, choisissez la catégorie, le produit exact et, si
   elle est proposée, la voie à associer. Choisissez aussi l'usage voulu : par
   exemple **Portail coulissant** ou **Portillon** pour un TYXIA 4620.
3. Vous pouvez renseigner le nom de l'appareil avant de commencer. Home
   Assistant l'applique à la création du conteneur du produit détecté ; sans
   nom, le nom par défaut de la passerelle est conservé.
4. Cliquez sur **Afficher le guide d'association**. Suivez ses étapes
   physiques illustrées et cliquez sur **Lancer l'écoute de la passerelle**
   uniquement à l'étape qui le demande.
5. Effectuez la manipulation du produit. Home Assistant détecte le produit
   radio, l'ajoute à l'inventaire de la passerelle, puis actualise
   automatiquement la liste des appareils.

Le parcours est volontairement propre à chaque modèle : suivez le guide du
produit concerné plutôt qu'un appui générique de trois secondes. Après une
association réussie, **Recharger les appareils** n'est normalement pas
nécessaire. Si rien n'apparaît après environ une minute, utilisez ce bouton
puis recommencez la procédure.

Certains produits compatibles déjà présents proposent aussi **Démarrer le mode
association** et **Identifier l'appareil** sur leur propre page. Utilisez-les
uniquement si la notice du produit le demande ; elles ne remplacent pas le
parcours guidé de la passerelle.

### Dissocier un produit radio sans risque

L'action Home Assistant **Supprimer l'appareil** retire uniquement l'entrée du
registre local : elle ne modifie pas la passerelle. **Dissocier définitivement
l'appareil** retire le produit radio de la passerelle physique et de
l'application TYDOM, puis actualise automatiquement l'inventaire.

Pour les produits à plusieurs voies, utilisez **Dissocier ce bouton**. Cette
commande retire seulement la voie concernée tout en conservant les autres
voies. Utilisez la dissociation définitive uniquement pour un produit autonome
ou lorsque l'ensemble du produit doit disparaître. La passerelle elle-même ne
peut pas être dissociée.

Les appuis physiques restent disponibles comme déclencheurs d'automatisation.
L'association, l'identification et la dissociation sont des commandes de
gestion ; elles ne modifient pas les automatisations existantes.

## Guides d'association illustrés

L'association guidée est disponible dans Home Assistant. Les fiches ci-dessous
adaptent les procédures officielles des appareils au parcours Home Assistant.
La validation matérielle concerne uniquement les produits et types de
passerelle explicitement indiqués comme confirmés ; d'autres produits
compatibles peuvent proposer un guide officiel sans avoir encore été testés
sur matériel. Sélectionnez le produit et la voie dans Home Assistant, puis
suivez les étapes dans l'ordre. Cliquez sur **Lancer l'écoute de la passerelle**
uniquement lorsque le guide arrive à cette étape.

<details>
<summary><strong>Interrupteur mural TYXIA 2600 — Bouton A ou B — Passerelle confirmée : Tywell Pro</strong></summary>

1. Dans Home Assistant, choisissez la voie à associer : **Bouton A** ou
   **Bouton B**. Un module peut n'avoir qu'une seule voie câblée : n'ajoutez
   que les voies réellement utilisées.
2. Maintenez le bouton A/B physique choisi pendant 6 secondes. La LED rouge
   s'allume, s'éteint, puis reste fixe : relâchez le bouton.

   <img src="docs/images/association/catalog_switch_tyxia2600_btna_step1.png" width="48%" alt="TYXIA 2600 : maintenir le bouton choisi six secondes, bouton A ou 1"> <img src="docs/images/association/catalog_switch_tyxia2600_btnb_step1.png" width="48%" alt="TYXIA 2600 : maintenir le bouton choisi six secondes, bouton B ou 2">

3. La LED verte clignote par séries. Appuyez brièvement sur A pour faire
   défiler les modes, puis conservez celui correspondant au type
   d'interrupteur câblé.

   <img src="docs/images/association/catalog_switch_tyxia2600_btna_step2.png" width="48%" alt="TYXIA 2600 : sélectionner le mode de l'interrupteur, bouton A ou 1"> <img src="docs/images/association/catalog_switch_tyxia2600_btnb_step2.png" width="48%" alt="TYXIA 2600 : sélectionner le mode de l'interrupteur, bouton B ou 2">

4. Maintenez B pendant 3 secondes, jusqu'à l'allumage fixe de la LED verte,
   pour valider le mode.

   <img src="docs/images/association/catalog_switch_tyxia2600_btna_step3.png" width="48%" alt="TYXIA 2600 : valider le mode sélectionné, bouton A ou 1"> <img src="docs/images/association/catalog_switch_tyxia2600_btnb_step3.png" width="48%" alt="TYXIA 2600 : valider le mode sélectionné, bouton B ou 2">

5. Dans Home Assistant, cliquez sur **Lancer l'écoute de la passerelle**.
6. Maintenez le bouton A/B physique choisi pendant 3 secondes, jusqu'au
   clignotement rouge.

   <img src="docs/images/association/catalog_switch_tyxia2600_btna_step4.png" width="48%" alt="TYXIA 2600 : lancer l'association radio, bouton A ou 1"> <img src="docs/images/association/catalog_switch_tyxia2600_btnb_step4.png" width="48%" alt="TYXIA 2600 : lancer l'association radio, bouton B ou 2">

7. Attendez que Home Assistant détecte le nouveau produit.
8. Pour confirmer la voie choisie, appuyez sur l'interrupteur mural câblé
   relié à cette voie A/B. N'appuyez pas à nouveau sur le bouton du module
   TYXIA.

   <img src="docs/images/association/catalog_switch_tyxia2600_btna_step5.png" width="48%" alt="TYXIA 2600 : confirmer avec l'interrupteur mural câblé, bouton A ou 1"> <img src="docs/images/association/catalog_switch_tyxia2600_btnb_step5.png" width="48%" alt="TYXIA 2600 : confirmer avec l'interrupteur mural câblé, bouton B ou 2">

Utilisez **Dissocier ce bouton** pour retirer A ou B indépendamment ; l'autre
voie reste associée.

</details>

<details>
<summary><strong>Télécommande TYXIA 1410 — Bouton 1 à 4 — Passerelle confirmée : Tywell Pro</strong></summary>

1. Vérifiez au dos le logo **Works with Tydom**. Une version visuellement
   identique, sans ce logo de compatibilité, ne peut pas être associée.

   <img src="docs/images/association/catalog_rcu_tyxia1410_btn1_step1.png" width="24%" alt="TYXIA 1410 : vérification de compatibilité, bouton 1"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn2_step1.png" width="24%" alt="TYXIA 1410 : vérification de compatibilité, bouton 2"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn3_step1.png" width="24%" alt="TYXIA 1410 : vérification de compatibilité, bouton 3"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn4_step1.png" width="24%" alt="TYXIA 1410 : vérification de compatibilité, bouton 4">

2. Dans Home Assistant, choisissez Bouton 1, 2, 3 ou 4, puis cliquez sur
   **Lancer l'écoute de la passerelle**.
3. Pendant l'écoute, maintenez le bouton sélectionné de la télécommande
   pendant 5 secondes, jusqu'au clignotement rouge. Relâchez-le.

   <img src="docs/images/association/catalog_rcu_tyxia1410_btn1_step2.png" width="24%" alt="TYXIA 1410 : maintenir le bouton choisi, bouton 1"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn2_step2.png" width="24%" alt="TYXIA 1410 : maintenir le bouton choisi, bouton 2"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn3_step2.png" width="24%" alt="TYXIA 1410 : maintenir le bouton choisi, bouton 3"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn4_step2.png" width="24%" alt="TYXIA 1410 : maintenir le bouton choisi, bouton 4">

4. Attendez la détection dans Home Assistant. Il n'y a ni confirmation dans
   l'application mobile, ni second appui physique.

   <img src="docs/images/association/catalog_rcu_tyxia1410_btn1_step3.png" width="24%" alt="TYXIA 1410 : confirmation du bouton sélectionné, bouton 1"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn2_step3.png" width="24%" alt="TYXIA 1410 : confirmation du bouton sélectionné, bouton 2"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn3_step3.png" width="24%" alt="TYXIA 1410 : confirmation du bouton sélectionné, bouton 3"> <img src="docs/images/association/catalog_rcu_tyxia1410_btn4_step3.png" width="24%" alt="TYXIA 1410 : confirmation du bouton sélectionné, bouton 4">

Utilisez **Dissocier ce bouton** uniquement pour la voie sélectionnée.

</details>

<details>
<summary><strong>Télécommande TL 2000 — Bouton 1 ou 2 — Passerelle confirmée : Tywell Pro</strong></summary>

1. Vérifiez le logo **Works with Tydom**, puis choisissez Bouton 1 ou 2 dans
   Home Assistant.

   <img src="docs/images/association/catalog_rcu_tl2000_btn1_step1.png" width="48%" alt="TL 2000 : vérification de compatibilité, bouton A ou 1"> <img src="docs/images/association/catalog_rcu_tl2000_btn2_step1.png" width="48%" alt="TL 2000 : vérification de compatibilité, bouton B ou 2">

2. Maintenez 1 + 2 pendant 5 secondes, jusqu'à ce que la LED soit orange.

   <img src="docs/images/association/catalog_rcu_tl2000_btn1_step2.png" width="48%" alt="TL 2000 : maintenir 1 et 2, bouton A ou 1"> <img src="docs/images/association/catalog_rcu_tl2000_btn2_step2.png" width="48%" alt="TL 2000 : maintenir 1 et 2, bouton B ou 2">

3. Appuyez une fois sur le bouton sélectionné. Continuez lorsque la LED
   clignote par séries de quatre ; un nouvel appui sur ce bouton change le
   nombre de clignotements.

   <img src="docs/images/association/catalog_rcu_tl2000_btn1_step3.png" width="48%" alt="TL 2000 : sélectionner le mode d'association, bouton A ou 1"> <img src="docs/images/association/catalog_rcu_tl2000_btn2_step3.png" width="48%" alt="TL 2000 : sélectionner le mode d'association, bouton B ou 2">

4. Si la LED clignote encore, appuyez sur ON jusqu'à ce qu'elle devienne
   verte.

   <img src="docs/images/association/catalog_rcu_tl2000_btn1_step4.png" width="48%" alt="TL 2000 : valider avec ON, bouton A ou 1"> <img src="docs/images/association/catalog_rcu_tl2000_btn2_step4.png" width="48%" alt="TL 2000 : valider avec ON, bouton B ou 2">

5. Dans Home Assistant, cliquez sur **Lancer l'écoute de la passerelle**.
6. Pendant l'écoute, maintenez ON + le bouton sélectionné pendant
   5 secondes, jusqu'à ce que la LED soit rouge.

   <img src="docs/images/association/catalog_rcu_tl2000_btn1_step5.png" width="48%" alt="TL 2000 : lancer l'association, bouton A ou 1"> <img src="docs/images/association/catalog_rcu_tl2000_btn2_step5.png" width="48%" alt="TL 2000 : lancer l'association, bouton B ou 2">

7. Attendez que Home Assistant détecte la télécommande, puis appuyez une
   fois sur le bouton sélectionné pour confirmer la voie.

   <img src="docs/images/association/catalog_rcu_tl2000_btn1_step6.png" width="48%" alt="TL 2000 : confirmer la voie sélectionnée, bouton A ou 1"> <img src="docs/images/association/catalog_rcu_tl2000_btn2_step6.png" width="48%" alt="TL 2000 : confirmer la voie sélectionnée, bouton B ou 2">

Utilisez **Dissocier ce bouton** uniquement pour la voie sélectionnée.

</details>

<details>
<summary><strong>Récepteur à contact sec TYXIA 4620 — Passerelle confirmée : Tywell Pro</strong></summary>

1. Dans Home Assistant, choisissez **Portail coulissant** ou **Portillon**,
   puis maintenez la touche du récepteur 3 secondes.

   <img src="docs/images/association/catalog_7_tyxia_serie4000_tuto1.png" width="48%" alt="TYXIA 4620 : maintenir la touche du récepteur">

2. Lorsque la LED rouge clignote, le récepteur est prêt. Dans Home
   Assistant, cliquez sur **Lancer l'écoute de la passerelle**, puis
   attendez la détection.

   <img src="docs/images/association/catalog_7_tyxia_serie4000_tuto2.png" width="48%" alt="TYXIA 4620 : LED rouge clignotante">

L'usage choisi détermine si le produit est ajouté comme portail coulissant ou
portillon. Utilisez **Dissocier définitivement l'appareil** pour le retirer de
la passerelle et de l'application TYDOM.

</details>

<details>
<summary><strong>TYWATT 5100 — Passerelle confirmée : TYDOM 1.0</strong></summary>

1. À la première étape du guide, cliquez sur **Lancer l'écoute de la
   passerelle** dans Home Assistant.

   <img src="docs/images/association/catalog_32_tywatt_5100_tuto1.png" width="48%" alt="TYWATT 5100 : étape d'écoute Home Assistant">

2. Reportez-vous à la notice officielle pour positionner les sélecteurs et
   choisir la valeur mesurée.

   <img src="docs/images/association/catalog_32_tywatt_5100_tuto1.png" width="48%" alt="TYWATT 5100 : réglage des sélecteurs">

3. Placez le switch sur ON. Sa LED s'allume pendant une seconde.

   <img src="docs/images/association/catalog_32_tywatt_5100_tuto2.png" width="48%" alt="TYWATT 5100 : switch sur ON">

4. Maintenez la touche du produit pendant 3 secondes.

   <img src="docs/images/association/catalog_32_tywatt_5100_tuto3.png" width="48%" alt="TYWATT 5100 : maintenir la touche">

Le produit est ajouté automatiquement une fois l'association terminée.

</details>

<details>
<summary><strong>Tysense Sun — Passerelle confirmée : Tywell Pro</strong></summary>

1. Ce produit est proposé uniquement sur passerelle Tywell Pro/Home. Ouvrez
   le capot et basculez l'interrupteur interne à gauche, sur ON. À cette étape
   du guide, cliquez sur **Lancer l'écoute de la passerelle** dans Home
   Assistant.

   <img src="docs/images/association/catalog_tysense_sun_tuto1.png" width="48%" alt="Tysense Sun : interrupteur sur ON">

2. Maintenez le bouton du produit pendant 3 secondes. Sa LED s'allume ;
   attendez environ 30 secondes pour la détection.

   <img src="docs/images/association/catalog_tysense_sun_tuto2.png" width="48%" alt="Tysense Sun : maintenir le bouton du produit">

Utilisez **Dissocier définitivement l'appareil** pour le retirer de la
passerelle.

</details>

<details>
<summary><strong>Tywell Control — Passerelle confirmée : Tywell Pro</strong></summary>

1. Dans Home Assistant, ouvrez la page de la passerelle TYDOM/Tywell,
   sélectionnez la recette d'association **Tywell Control**, puis affichez le
   **Guide d'association**.
2. Sur le Tywell Control, mettez la box Tywell en mode association comme
   indiqué. Le guide officiel montre l'écran de la commande ci-dessous.

   <img src="docs/images/association/catalog_tywell_control_step1.svg" width="48%" alt="Écran du Tywell Control illustré à l'étape officielle d'association">

3. Une fois la box Tywell en mode association, cliquez sur **Lancer l'écoute
   de la passerelle** dans Home Assistant. Ne démarrez pas l'écoute avant
   cette étape.
4. Une barre de progression s'affiche directement sur le Tywell Control
   pendant l'association. Attendez le message confirmant sa réussite.

   <img src="docs/images/association/catalog_tywell_control_step2.svg" width="48%" alt="Barre de progression affichée sur le Tywell Control pendant l'association">

5. Home Assistant découvre le nouveau contrôleur et actualise automatiquement
   l'inventaire de la passerelle. Ce parcours a été validé pour un second
   Tywell Control sur une passerelle Tywell Pro.

</details>

## Capturer les données d'un appareil non pris en charge

Le dépôt fournit un outil de capture en lecture seule destiné à documenter les
appareils et comportements du protocole que l'intégration ne prend pas encore
en charge :

```bash
python3 tools/capture_tydom_data.py \
  --host 192.168.1.100 \
  --mac AABBCCDDEEFF \
  --password '<Mot de passe de la passerelle Tydom>' \
  --duration 120
```

L'outil interroge les ressources actuelles de configuration, appareils, zones,
scénarios, groupes et moments, notamment `/devices/meta`, `/devices/cmeta`,
`/devices/data`, `/areas/meta`, `/areas/cmeta` et `/areas/data`. Il continue
ensuite à écouter les événements pendant que l'équipement est actionné
physiquement ou depuis l'application Tydom.

Chaque capture produit :

- `raw_messages.txt`, qui contient des trames WebSocket horodatées et
  réutilisables ;
- `parsed_messages.json`, qui contient les URI, méthodes ou états de réponse
  normalisés, ainsi que les charges utiles décodées.

Les mots de passe, jetons, en-têtes d'autorisation et adresses e-mail sont
masqués avant l'écriture des fichiers. Les identifiants, noms, topologies et
valeurs d'état des appareils sont conservés, car ils sont nécessaires à
l'analyse du protocole. Les captures doivent donc toujours être vérifiées
avant d'être partagées publiquement.

Pour obtenir une capture utile, effectuez une action clairement identifiable,
attendez environ dix secondes, effectuez l'action inverse et notez les deux
horodatages. La capture enregistre les réponses et événements publiés par la
passerelle ; elle ne permet pas nécessairement d'identifier la requête exacte
envoyée par un autre client, notamment l'application mobile officielle.

Consultez le [guide de capture complet](tools/README_capture.md) pour les
exemples de connexion locale et distante, l'analyse des résultats, la
validation de l'analyseur et les consignes de sécurité. Le
[guide de découverte des points de terminaison](tools/README_discover_endpoints.md)
explique comment interroger les ressources et méthodes HTTP disponibles.

## Gestion à distance TYXAL+

Le panneau de commande de l'alarme fournit des services pour les fonctions
TYXAL+ utiles dans Home Assistant :

- `deltadore_tydom.get_events` renvoie l'historique et permet de le filtrer sur
  les alarmes, les activations/désactivations ou les événements non acquittés ;
- `deltadore_tydom.acknowledge_events` acquitte les événements en attente ;
- `deltadore_tydom.get_open_issues` renvoie les produits exacts signalés par la
  centrale comme empêchant un armement normal ;
- `deltadore_tydom.get_product_defects` répertorie les produits actuellement en
  défaut, en autoprotection ou inactifs, tels que signalés par la centrale ;
- `deltadore_tydom.force_arm` arme explicitement un mode Absent, Présent ou
  Nuit configuré lorsqu'un armement normal a été refusé en raison de défauts ;
- `deltadore_tydom.get_alarm_products` répertorie les produits et zones
  configurés ;
- `deltadore_tydom.enter_alarm_maintenance` déverrouille la configuration à
  distance et place une CS8000 désarmée en mode maintenance ;
- `deltadore_tydom.get_alarm_product_configuration` lit l'état actif et la
  zone d'un produit ;
- `deltadore_tydom.configure_alarm_product` active ou désactive un produit et
  peut l'affecter à une autre zone ;
- `deltadore_tydom.rename_alarm_zone` modifie le nom personnalisé d'une zone
  ou efface son libellé lorsqu'un nom vide est fourni ;
- `deltadore_tydom.exit_alarm_maintenance` remet la CS8000 dans son état normal
  désarmé et verrouille la session de configuration à distance.

Utilisez le premier service pour obtenir les identifiants des produits et des
zones nécessaires aux autres services. La CS8000 doit être désarmée et le code
installateur TYXAL doit être fourni lors de chaque appel de configuration d'un
produit. Activez le mode maintenance avant de lire ou modifier la
configuration, puis quittez-le toujours une fois l'opération terminée. Le code
installateur n'est utilisé que pour la requête et est masqué dans les journaux.
La suppression de produits, les codes d'accès, les réglages téléphoniques et la
configuration des sirènes ne sont pas exposés.

`force_arm` ne remplace pas les commandes d'alarme habituelles de Home
Assistant. Utilisez-le uniquement après avoir vérifié les défauts signalés et
déterminé qu'un armement forcé est approprié.

### Automatisations utilisant le PIN d'alarme mémorisé

L'action facultative `deltadore_tydom.set_mode_using_stored_pin` permet à
une automatisation d'armer ou de désarmer avec le **Code PIN de l'alarme**
enregistré dans les paramètres de l'intégration de l'alarme ciblée, sans le
recopier dans chaque automatisation. Choisissez `away` (Absent), `home`
(Présent), `night` (Nuit) ou `disarm` (Désarmer). L'armement utilise les zones
configurées pour le mode choisi. Sans PIN enregistré, l'action échoue sans
envoyer de commande à l'alarme.

```yaml
action: deltadore_tydom.set_mode_using_stored_pin
target:
  entity_id: alarm_control_panel.tyxal_alarm
data:
  mode: night
```

Utilisez `mode: disarm` pour désarmer avec le même PIN mémorisé. Avec plusieurs
entrées de l'intégration TYDOM, chaque alarme ciblée utilise le PIN de sa
propre entrée.

L'entité d'alarme, son identifiant et les actions standard
`alarm_control_panel` restent inchangés. Le panneau d'alarme standard de Home
Assistant continue de demander le code avec sa configuration actuelle. Les
automatisations existantes qui fournissent un code continuent de fonctionner ;
l'utilisation de cette nouvelle action est facultative.

**Sécurité :** un utilisateur autorisé à appeler cette action peut armer ou
désarmer sans ressaisir le PIN. Limitez l'accès à Home Assistant et vérifiez
les déclencheurs des automatisations en conséquence. Il s'agit d'un armement
normal, jamais forcé : les défauts et refus de la passerelle sont toujours
traités par le fonctionnement existant. L'action n'expose pas le PIN mémorisé
dans sa réponse ou les attributs de l'entité.

Cette fonctionnalité concerne les actions et automatisations Home Assistant.
Elle n'ajoute ni ne configure de support HomeKit, ne modifie pas les appels
du pont HomeKit et ne garantit pas le fonctionnement depuis Apple Maison.
La réussite d'une commande ne valide pas à elle seule le support complet
d'un nouveau Hub d'alarme.

### Produits empêchant l'armement

`deltadore_tydom.get_open_issues` interroge la centrale pour obtenir les
produits qui empêchent **actuellement** un armement normal. La centrale reste
la source de vérité : le résultat n'est pas déduit de l'état des capteurs de
contact de Home Assistant. Elle peut donc signaler tout produit protégé
compatible, notamment des contacts MDO, DO, DOS ou MO lorsqu'ils sont fournis
par la centrale.

Appelez cette action depuis un script, une automatisation ou **Outils de
développement > Actions**. Comme elle renvoie une réponse, Home Assistant exige
une variable de réponse dans les Outils de développement :

```yaml
action: deltadore_tydom.get_open_issues
target:
  entity_id: alarm_control_panel.tyxal_alarm
response_variable: open_issues
```

La variable de réponse contient une liste de produits. Chaque entrée reprend
les métadonnées fournies par la centrale, telles que `id`, `name`,
`type_short`, `type_long`, `zone`, `defects` et `error` lorsqu'elles sont
disponibles. Le dernier résultat est aussi conservé dans les attributs
`open_issue_count` et `open_issues` de l'entité d'alarme. Il peut ainsi être
utilisé dans les tableaux de bord et les modèles sans créer d'assistant
supplémentaire.

Après le refus d'un armement normal, l'intégration lance automatiquement la
même lecture. Certains firmwares CS8000 enregistrent l'événement de refus peu
après leur réponse à la commande ; l'intégration attend donc brièvement et
réessaie une fois si la centrale n'a pas encore rendu le blocage disponible. Un
armement normal réussi vide la liste mémorisée.

Il ne s'agit pas d'un suivi continu des contacts : l'ouverture ou la fermeture
d'un contact ne met pas à jour `open_issues` à elle seule. Utilisez l'action
avant de proposer un armement forcé, après un refus, ou dans une automatisation
déclenchée par des contacts réellement disponibles dans votre installation.

L'appareil d'alarme TYXAL fournit également un bouton **Acquitter les
événements** utilisable directement dans un tableau de bord, sans appel de
service ni automatisation.

Lorsque TYDOM transmet l'auteur d'une transition d'alarme, l'entité d'alarme
expose `changed_by`, contenant le nom du code utilisateur ou du produit, ainsi
que `changed_by_type`, dont la valeur est `access_code` ou `product`. Ces
attributs décrivent la dernière transition d'armement ou de désarmement reçue.

### Produits en défaut

`deltadore_tydom.get_product_defects` est en lecture seule. Il demande à la
centrale quels produits sont à l'origine des capteurs de défaut globaux, par
exemple quel détecteur ou clavier a une pile faible lorsque
`systbatterydefect` est actif.

Le champ `defect_type` choisit la liste lue sur la centrale :

- `CURRENT_DEFECTS` (par défaut) : produits ayant un défaut en cours, comme une
  pile faible ;
- `AUTOPROTECTION` : produits en autoprotection ;
- `INACTIVE_PRODUCTS` : produits que la centrale considère comme inactifs.

```yaml
action: deltadore_tydom.get_product_defects
target:
  entity_id: alarm_control_panel.tyxal_alarm
data:
  defect_type: CURRENT_DEFECTS
response_variable: defects
```

La réponse est regroupée par entité d'alarme, comme pour `get_events`. Chaque
produit contient `id`, `name`, `name_custom`, `name_standard`, `number`,
`type_short`, `type_long` et `zone` lorsque la centrale les fournit. Toutes les
autres valeurs sont conservées telles quelles sous `details`, par exemple
`details.defects: ["pile"]`, car le format de l'enregistrement n'est pas
documenté. Une erreur renvoyée par la centrale reste visible dans
`details.error`. Une liste vide signifie que la centrale a répondu et ne
signale aucun produit. L'action échoue au lieu de renvoyer une liste vide
lorsque l'accès à la centrale est introuvable, que la centrale ne répond pas ou
que la liste ne peut pas être lue en entier. Les enregistrements sont lus par
50, le nombre maximal de produits accepté par une centrale CS 8000 TYXAL+ ; si
la centrale en annonce davantage (`nbElemTot`), les pages suivantes sont
demandées.

## Lecture de la programmation TYDOM — expérimentale

L'action `deltadore_tydom.get_schedule` lit le document complet de programmation
sur la route `/moments/file` de la passerelle choisie. Il s'agit de la première
étape, en lecture seule, de [#490](https://github.com/CyrilP/hass-deltadore-tydom-component/issues/490),
à valider sur des programmations TYDOM réelles. Elle ne modifie ni le planning,
ni la consigne, ni le mode de fonctionnement. Aucune action `set_schedule`
n'est proposée à ce stade.

Dans **Outils de développement > Actions**, choisissez **Lire la programmation
TYDOM (lecture seule)**, puis l'entrée de votre intégration. Une variable de
réponse est obligatoire, même dans les Outils de développement. Utilisez le
mode YAML de cet écran, ou un script ou une automatisation :

```yaml
action: deltadore_tydom.get_schedule
data:
  config_entry_id: ID_DE_VOTRE_ENTREE_TYDOM
response_variable: programmation_tydom
```

La réponse contient `config_entry_id`, `scope: gateway`, `source: /moments/file`
et `schedule`. Ce dernier champ contient le document JSON d'origine, y compris
les routines partagées et les éventuelles références aux appareils, groupes,
zones, scénarios et règles de récurrence. Ce n'est **pas** un dictionnaire
hebdomadaire propre à un thermostat : la structure peut varier selon la
passerelle. Pour exporter le JSON, utilisez
`{{ programmation_tydom.schedule | to_json }}` dans une étape suivante du script.

Chaque appel explicite interroge de nouveau la passerelle, même si une lecture
automatique précédente avait reçu un `404`. Un fichier absent, une requête
refusée ou un délai dépassé produit une erreur, pas un planning vide ; l'action
ne crée jamais de fichier. Un `404` seul ne permet pas de conclure qu'un
thermostat n'a pas sa propre programmation. Avant de partager le résultat,
masquez les noms privés, identifiants et données de localisation avec des
remplacements cohérents, afin que les références restent compréhensibles.

## Limites connues

- Les configurations de portail et de porte de garage TYXIA 4620 à contact sec
  fournissent une commande impulsionnelle, mais aucun retour de position ou de
  direction. Home Assistant expose donc un bouton sans état et ne peut pas
  déterminer si l'impulsion suivante ouvrira, arrêtera ou fermera la
  motorisation. Un portail ou garage n'est exposé comme entité `cover` que lorsque
  son point de terminaison annonce un retour `level` lisible ; une commande
  inscriptible seule ne permet pas de connaître sa position réelle.
- Le volet Tywell natif rejoue les scénarios `TWC_UP`, `TWC_DOWN` et
  `TWC_STOP` créés par TYDOM. Les volets concernés doivent donc être configurés
  dans l'application officielle, et la position globale n'est disponible que
  lorsque toutes les cibles configurées fournissent un retour adapté.
- Les appareils radio ou alimentés par batterie transmettent selon leur propre
  cadence. L'actualisation ou l'interrogation de la passerelle ne peut pas
  forcer un appareil endormi à transmettre une valeur plus récente.
- Un nom de modèle exact n'est affiché que lorsque TYDOM fournit des métadonnées
  produit ou tutoriel fiables. Par exemple, les métadonnées de tutoriel peuvent
  identifier un Tybox Home RF 210, sans confirmer la prise en charge de tous ses
  registres, présélections ou commandes. Les autres appareils compatibles
  conservent un nom de modèle Delta Dore générique plutôt que d'être identifiés
  à partir de capacités trop générales.
- L'outil de capture enregistre les messages renvoyés ou publiés par la
  passerelle. Il ne permet pas toujours d'identifier la requête sortante exacte
  envoyée par l'application mobile officielle.
- La gestion à distance TYXAL expose uniquement les opérations sûres et
  confirmées décrites ci-dessus. La suppression de produits, les codes d'accès,
  les réglages téléphoniques et la configuration des sirènes ne sont pas pris
  en charge.

## Sécurité

Ne signalez pas une vulnérabilité présumée dans un ticket public. Consultez la
[politique de sécurité](SECURITY.fr.md) et utilisez la procédure de signalement
privé qui y est décrite.

## Contribuer

Si vous souhaitez contribuer, consultez les
[consignes de contribution](CONTRIBUTING.fr.md).

***

[buymecoffee]: https://www.buymeacoffee.com/cyrilp
[buymecoffeebadge]: https://img.shields.io/badge/buy%20me%20a%20coffee-donate-yellow.svg?style=for-the-badge
[license-shield]: https://img.shields.io/github/license/CyrilP/hass-deltadore-tydom-component.svg?style=for-the-badge
