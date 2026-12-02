# CLAUDE.md — QGISProcessingServer_Test

> Ce fichier est la source de vérité du projet pour Claude Code et les développeurs.
> **Règle de maintenance : toute nouvelle contrainte, décision d'architecture, approche
> écartée ou convention doit être consignée ici dans la même modification que le code
> qui l'introduit** (voir section « Journal des décisions »).

## Version 0.3 : changement complet de fonctionnement

**La version 0.3 change complètement le fonctionnement côté serveur.** C'est une réécriture : application
FastAPI sur mesure en un seul conteneur, à la place de **pygeoapi** et du conteneur « worker » des versions
0.1 et 0.2. Aucune compatibilité ni migration des données avec la 0.2 (tableau des différences : README,
« Passer de la 0.2 à la 0.3 »). Ne pas réintroduire l'ancienne API (processus `qgis`, `/oapi/worker/*`,
`/schedules/{id}/enable|disable`).

**pygeoapi posait trop de difficultés** :
- catalogue et OpenAPI figés au démarrage : redémarrage planifié nécessaire pour voir un modèle publié ;
- configuration générée avec un `qgis_process help` par algorithme (quelques secondes chacun) et un cache ;
- ni `offset` ni lien `next` sur les listes ;
- cloisonnement par utilisateur obtenu en dérivant les gestionnaires de jobs, en remplaçant l'exécuteur
  asyncio (les `contextvars` étaient perdus) et par monkeypatch de pygeoapi ;
- adaptations liées à une version précise de pygeoapi, pouvant casser sans erreur visible.

Le code de la 0.2 reste accessible par le tag `0.2`.

## Projet lié

Plugin QGIS client : https://github.com/naub1n/QGISProcessingServerPlugin (son propre `CLAUDE.md`).
- **Le serveur fait foi** pour le contrat d'API (`/oapi/api`, `/schedules/api`, ce fichier).
- Tout changement de route, de format ou de code de réponse doit être signalé comme impactant le plugin et
  répercuté dans son tableau « API serveur ».
- Les deux dépôts portent le même numéro de version mineure (0.4 avec 0.4).

## 1. Objectif

Fournir un service pour QGIS Processing qui permet de :

1. **Publier** des algorithmes ou des modèles (natifs, GDAL, modèles `.model3`, scripts Python...).
2. **Lancer de manière asynchrone** un algorithme ou un modèle.
3. **Planifier** l'exécution d'un algorithme ou d'un modèle (récurrence, exécution différée).

Le service est exposé via une API conforme **OGC API – Processes**.

## 2. Contraintes non négociables

| # | Contrainte |
|---|---|
| C1 | Implémentation **FastAPI** sur mesure (pygeoapi et plugin QGIS Server écartés, voir §9). |
| C2 | **Respect complet de la norme OGC API – Processes** (Part 1: Core ; voir §5). |
| C3 | Endpoint des processus de la forme **`/oapi/processes/<type>:<algorithme>`**, où `type` = **identifiant d'origine du provider QGIS** : `native`, `gdal`, `model`, `script`, `qgis`, etc. (voir §5.2). |
| C8 | Les descriptions d'algorithmes (`/processes`, OpenAPI) sont obtenues par **introspection Python (PyQGIS)**, **jamais par `qgis_process list/help`** (trop lent, voir §3). |
| C4 | **Ajout/modification/suppression d'algorithmes ou modèles à chaud** : aucun redémarrage de conteneur. `/oapi/processes`, `/oapi/processes/{id}` **et le document OpenAPI/Swagger** reflètent immédiatement l'état courant. |
| C5 | Livraison sous forme d'**image(s) Docker**. |
| C6 | Exécution **asynchrone** (jobs) et **planification** supportées. |
| C7 | Un job s'exécute dans un **process isolé** (un crash QGIS ne doit pas tuer l'API). |
| C9 | **Tous les endpoints liés à OGC API sont sous le préfixe `/oapi`** (ex. `https://monsite/oapi/jobs`). Hors `/oapi` : `/schedules` (hors OGC), `/docs` (documentation centralisée), `/health`. Voir §13.1. |
| C10 | **Authentification obligatoire** pour exécuter ou rechercher des jobs ou des planifications ; identité fournie par le reverse proxy (`X-Forwarded-User`, `X-User-Groups`). Cloisonnement par utilisateur, rôle admin. Voir §13. |

## 3. Architecture cible

```
Client ──HTTP──> API FastAPI ──> File de jobs ──> Worker(s) QGIS (headless) ──> Résultats
                    │  ▲                                  │
                    │  └── Registre dynamique ◄───────────┘
                    ▼         (scan dossier algos)
              Base d'état (jobs, schedules)         Planificateur (schedules -> jobs)
```

- **API** (`app/api`) : routes OGC, génération dynamique de l'OpenAPI. Elle charge **PyQGIS
  en headless** (`QgsApplication` sans GUI + `processing.core.Processing.initialize()`)
  uniquement pour l'**introspection** des algorithmes ; elle n'exécute aucun job elle-même.
- **Registre dynamique** (`app/registry`) : découvre les providers/algorithmes via
  `QgsApplication.processingRegistry()` et construit les descriptions de processus depuis
  `parameterDefinitions()` / `outputDefinitions()` (+ `displayName()`, `shortDescription()`,
  `shortHelpString()`, `group()`, `tags()`, `flags()`, `helpUrl()`).
  - **Pas d'appel à `qgis_process list/help`** pour la documentation : chaque appel coûte
    1 à 3 s. Les descriptions sont **construites en mémoire et mises en cache**, invalidées
    par changement de hash/mtime du dossier `algorithms/` (contrôlé à chaque requête,
    robuste multi-worker), éventuellement complété par `watchdog`.
  - Les objets QGIS ne sont pas thread-safe : toute l'introspection passe par **un seul
    thread dédié** (ou un process dédié), pas par le pool de requêtes FastAPI.
  - Le rechargement d'un provider de modèles/scripts se fait via `refreshAlgorithms()` du
    provider concerné ; pas de redémarrage du process.
  - `qgis_process help --json` n'est utilisé que **hors production** : tests de non-régression
    comparant la description Python à celle de `qgis_process`, pour détecter des écarts.
  - **Niveau de détail** : `qgis_process` s'appuie sur la même API Python, il ne devrait donc
    pas y avoir de perte d'information structurelle. Le texte d'aide formaté, lui, est à
    reconstruire (`shortHelpString()` + descriptions des paramètres). Tout écart constaté
    (paramètre mal typé, valeurs enum, bornes, défauts...) est à consigner au §11.
- **Workers** (`app/worker`) : un sous-process PyQGIS par job (`runner.py`, `python -m app.worker.runner`),
  qui reprend le profil, les réglages et les providers de `qgis_process` et écrit un **journal complet**
  (`STATE_DIR/logs/<jobId>.log`). Évolution possible vers des workers persistants (§9, approche C) si la
  latence l'exige. `QT_QPA_PLATFORM=offscreen` obligatoire. **Ne pas revenir à `qgis_process run <id> -`** :
  avec des entrées en JSON, il perd tous les messages (informations, avertissements, étapes des modèles).
- **Planificateur** (`app/scheduler`) : transforme des *schedules* (cron/intervalle/one-shot)
  en jobs standards. Hors périmètre de la norme OGC (extension documentée, voir §6).
- **Stockage d'état** : jobs, résultats, schedules. SQLite au départ, Postgres visé en prod.

Une exécution **fige la version** de l'algorithme (hash du modèle stocké avec le job) : un
rechargement à chaud ne modifie pas les jobs en cours.

## 4. Structure de dépôt prévue

```
README.md       # documentation utilisateur du service
app/
  api/          # landing/processes/jobs (montés sous /oapi), schedules (/schedules), misc (/, /health, /docs),
                #   openapi.py (specs dynamiques /oapi/api et /schedules/api), inputs.py, common.py
  registry/     # base.py (cache/empreinte), mapping.py (QGIS->JSON Schema), qgis_backend.py, stub_backend.py
  worker/       # store.py (SQLite : jobs + planifications, owner), manager.py (sous-process), runner.py (exécution PyQGIS), logs.py (masquage)
  scheduler/    # rules.py (cron/intervalle/unique, heure locale), service.py (boucle, anti-chevauchement)
  core/         # config (env), errors (RFC 7807), auth (en-têtes du proxy, admin), clock (heure locale)
algorithms/     # dossier monté en volume : native/gdal ne s'y trouvent pas ; contient
  models/       #   les .model3 (type `model`)
  scripts/      #   les scripts Processing Python
docker/         # Dockerfile(s), docker-compose.yml
tests/
CLAUDE.md
```

> Structure indicative : l'ajuster à la réalité du code **et mettre cette section à jour**.

## 5. Conformité OGC API – Processes

Référence : OGC API – Processes – Part 1: Core (OGC 18-062r2 / 1.0). Toute divergence est
un bug, sauf décision consignée au §10.

### 5.1 Ressources à implémenter
> **Toutes ces ressources sont sous `/oapi`** (ex. `/oapi/jobs`) ; les chemins ci-dessous sont relatifs à ce préfixe.
- `GET /` (landing page, liens `service-desc`, `service-doc` → `/docs` central, `conformance`, `processes`, `jobs`)
- `GET /conformance`
- `GET /api` (OpenAPI 3.0, **généré dynamiquement**, strictement OGC). Swagger UI : **`/docs` central, hors `/oapi`** (§13.1).
- `GET /processes` — liste (avec `links`, pagination `limit`/`offset` si besoin)
- `GET /processes/{processId}` — description complète (`inputs`, `outputs` en JSON Schema,
  `jobControlOptions`: `sync-execute`, `async-execute`, `outputTransmission`)
- `POST /processes/{processId}/execution`
  - Corps : `{"inputs": {...}, "outputs": {...}, "response": "document|raw"}`
  - **Exécution toujours asynchrone** : `201 Created` + `Location: /jobs/{jobId}` + document de
    statut, avec ou sans `Prefer: respond-async`. `jobControlOptions` = `["async-execute"]`
    uniquement (aucun `sync-execute`).
  - `Preference-Applied: respond-async` renvoyé seulement si le client a envoyé `Prefer: respond-async`.
- `GET /jobs` — liste des jobs
- `GET /jobs/{jobId}` — statut (`accepted`, `running`, `successful`, `failed`, `dismissed`),
  `progress`, `message`, `created`, `started`, `finished`, `updated`
- `GET /jobs/{jobId}/results` — résultats
- `DELETE /jobs/{jobId}` — annulation (`dismissed`) / suppression des résultats et du journal

**Extensions hors norme** (le plugin les utilise) :
- `GET /jobs/{jobId}/logs` — journal en `text/plain` (authentification et cloisonnement du §13 ; 404 s'il n'y en a
  pas). Lisible pendant l'exécution. Lien `rel: related` dans le document de statut.
- Membre booléen `debug` (défaut `false`) du corps d'exécution (et des planifications) : `CPL_DEBUG`, niveau
  de journal `ModelDebug` (sinon `Verbose`), traces Python. Renvoyé dans le statut quand il vaut `true`.
- Les mots de passe sont masqués à la lecture du journal et dans `message` (`logs.py`, au mieux seulement).

### 5.2 Identifiant de processus : `<type>:<algorithme>`
- `processId` = `<type>:<algorithme>` (ex. `native:buffer`, `gdal:cliprasterbyextent`,
  `model:mon_modele`). **Aucun renommage** : les identifiants sont exactement ceux de QGIS
  (`QgsProcessingAlgorithm.id()`).
- **Encodage du `:`** : valide dans un segment de chemin, mais certains clients/proxys
  l'envoient encodé (`native%3Abuffer`). **Le serveur accepte les deux formes** (décodage avant
  résolution) ; les liens générés (`links`, `Location`) utilisent la forme **non encodée**.
  À couvrir par des tests.
- `type` = **identifiant du provider Processing** : `native`, `gdal`, `qgis`, `grass`, `saga`,
  `model`, `script`, ... Seuls les providers **activés par configuration** sont publiés.

### 5.3 Mapping QGIS → OGC
- Paramètres QGIS (`QgsProcessingParameter*`) → schéma JSON Schema (`inputs`) ; table de
  correspondance unique et testée (nombre, booléen, enum, chaîne, expression, étendue,
  CRS, couche vecteur/raster, fichier, dossier, ...).
- Couches en entrée : référence par **href** (fichier/URL/serveur) ou valeur inline
  (GeoJSON) ; à décrire via `format` / `contentMediaType`.
- Enum : le type dépend de `usesStaticStrings` (tous providers). Faux (cas courant) : `integer`, indice à partir
  de zéro, libellés dans `x-enumLabels`. Vrai : `string`, QGIS attend le libellé et refuse l'indice. La valeur est
  transmise telle quelle, sans conversion.
- Sorties : produites dans un répertoire de job, servies via `/jobs/{id}/results` ou liens
  `href` ; `outputTransmission`: `value` / `reference`.
- **Destinations** (paramètres `isDestination()`) : annoncées dans `inputs` (`x-qgis.destination`), facultatives.
  Un chemin fourni par le client est **respecté tel quel** (résolu) s'il est absolu, sous un dossier d'`OUTPUT_DIRS`,
  hors `RESULTS_DIR`/`STATE_DIR`/`ALGORITHMS_DIR`, et si son dossier parent existe ; sinon 400 (revérifié au
  lancement du job). Absent, vide ou `TEMPORARY_OUTPUT` : dossier du job. Un dossier de destination obligatoire,
  que le serveur ne sait pas remplir, est `minOccurs: 1`. Les sorties hors du job sont renvoyées comme chemins.
  Destinations en base de données (`ogr:`, `postgres:`...) non prises en charge.
- Erreurs : format **Problem Details (RFC 7807)** conformément à la norme
  (`type`, `title`, `status`, `detail`), avec les codes d'erreur OGC (`no-such-process`,
  `no-such-job`, `invalid-parameter`, `result-not-ready`...).

### 5.4 Conformance classes déclarées
Déclarer dans `/conformance` **uniquement** ce qui est réellement implémenté et testé :
core, ogc-process-description, json, oas30, job-list, dismiss, callback (optionnel).
Part 2 (Deploy/Replace/Undeploy) : routes implémentées (§5.5) mais classe de conformité **non
déclarée** (la norme est un projet, lu partiellement).

### 5.5 Publication (Part 2, projet OGC 20-044)
- `POST /oapi/processes` (201 + `Location`), `PUT /oapi/processes/{id}` (204), `DELETE /oapi/processes/{id}` (204).
- **Authentification requise** (401). Par défaut **tout utilisateur authentifié** peut publier ; avec
  `PUBLISH_ADMIN_ONLY=true`, seuls les admins (403 sinon). Aucun propriétaire sur les processus : tout
  publiant peut remplacer ou retirer le modèle/script d'un autre.
- **Seuls les types `model` et `script`** : tout autre identifiant est rejeté (403 `immutable-process`).
  Le type doit aussi figurer dans `ENABLED_PROVIDERS`.
- Corps `application/ogcapppkg+json` (`application/json` accepté) :
  `{"processDescription": {"id": "model:<nom>"}, "executionUnit": {"value": "<contenu .model3 ou .py>"}}`.
  L'encodage de `executionUnit` (contenu en texte) est **propre à ce service**. 1 Mo maximum.
- Nom : `[A-Za-z0-9_-]`, 100 caractères max. Il doit être **identique au nom déclaré dans le fichier**
  (QGIS en tire l'identifiant, pas du nom de fichier).
- Fichiers écrits dans `ALGORITHMS_DIR/models|scripts` ; le contenu est chargé hors de ces dossiers avant
  écriture (rejet = rien n'est modifié). Les fichiers déposés à la main sont aussi remplaçables/supprimables.
- Autres erreurs : 409 `duplicated-process`, 404 `no-such-process`, 415, 413, 400.
- **Garde-fou** (`app/registry/guard.py`, avant tout chargement du contenu) : 400 si un script touche à l'API
  d'authentification (`authManager`, `QgsAuth*`, `*AuthenticationConfig`, mot de passe principal,
  ...), ou lit une URI de source de données avec `expandAuthConfig` vrai — **valeur par défaut** de
  `QgsDataSourceUri.uri()` et `connectionInfo()` : seul un `False` littéral est admis (`uri()` sans argument n'est
  refusé que sur une `QgsDataSourceUri` repérable, la méthode existant ailleurs) —, ou si un script ou modèle cite `qgis-auth` / `QGIS_AUTH_`. **Utiliser** une
  configuration par son `id` (`authcfg`, `setAuthCfg`, `setAuthConfigId`) reste permis. Admins compris.
  Les fichiers déposés à la main ou déjà présents ne sont pas contrôlés.
- `mutable` (booléen) dans les descriptions : vrai pour `model` et `script`.
- `/oapi/api` est recalculé à chaque changement (recharger la page `/docs` dans le navigateur).
- Dépôt de fichiers toujours possible. Un job `accepted` dont le processus est remplacé exécute la nouvelle version.

## 6. Planification (extension hors norme)

La norme ne couvre pas la planification. Elle a **son propre endpoint racine `/schedules`, hors
de `/oapi`**, pour ne pas interférer avec OGC API :
- `GET/POST /schedules`, `GET/PUT/DELETE /schedules/{scheduleId}` (authentification et cloisonnement : §13)
- **Implémenté** (2026-11-25). Corps d'une planification :
  `{"processId": "native:buffer", "inputs": {...}, "schedule": {<une seule clé>}, "enabled": true, "title": "...",
  "debug": false}`
  avec `schedule` = `{"cron": "0 6 * * 1"}` (5 champs) **ou** `{"everySeconds": 3600}` (≥ `SCHEDULE_MIN_INTERVAL_SECONDS`)
  **ou** `{"at": "2026-12-01T06:00:00Z"}` (exécution unique, la planification se désactive ensuite).
  Les `inputs` sont validés à la création.
- **Dates en heure locale du serveur** (variable `TZ`, `app/core/clock.py`) : le cron suit l'horloge locale, une date
  sans décalage est locale, et toutes les dates renvoyées (planifications **et jobs**) sont en ISO 8601 avec décalage
  (`2026-12-01T06:00:00+01:00`). La base SQLite reste en UTC (comparaisons et tri fiables au changement d'heure).
  Changement d'heure : une heure cron inexistante s'exécute une heure plus tard (02:30 → 03:30) ; pendant l'heure
  répétée, les échéances ne sont pas rejouées.
- Première échéance `everySeconds`/`cron` = prochaine occurrence depuis la création (pas d'exécution immédiate).
  Échéances manquées (serveur arrêté) : **une seule** exécution au redémarrage, pas de rattrapage en rafale.
- Produit des jobs standards visibles dans `/oapi/jobs` (champ `scheduleID`), au nom du propriétaire de la planification.
  La planification expose `nextRun`, `lastRun`, `lastJobId`, `lastError` (ex. « Échéance sautée... »).
- Un processus supprimé du catalogue : l'échéance est ignorée et `lastError` renseigné (la planification reste).
- **Pas de chevauchement** : si un job de la planification est encore `accepted` ou `running`
  à l'échéance suivante, l'échéance est **sautée** (message dans les logs) ; aucun job n'est créé.
  Pas d'option `queue`/`allow` pour l'instant.
- Les jobs planifiés passent par `JobManager.submit()` (même sémaphore `MAX_CONCURRENT_JOBS` que
  les jobs interactifs) ; une seule instance de l'API tant que le planificateur est dans le process.
- N'apparaît **ni** dans `/oapi/api` **ni** dans `/oapi/conformance` (ce n'est pas de l'OGC API).
  Son document OpenAPI est `/schedules/api` ; il est affiché avec celui d'OGC dans le **`/docs` central** (§13.1).

## 7. Docker

- Image de base : `qgis/qgis:3.40.8` (LTR, tag exact épinglé) ; ne jamais utiliser `latest`.
  Les tags `release-3_40` n'existent pas sur Docker Hub : utiliser des tags de version exacts.
- **Le contexte de build est la racine du dépôt** (le Dockerfile copie `app/` et `pyproject.toml`) :
  `docker build -f docker/Dockerfile -t processing_server:dev .` (et non `cd docker && docker build .`).
- Variables obligatoires : `QT_QPA_PLATFORM=offscreen`, `QGIS_PREFIX_PATH`.
- Connexions et réglages QGIS : le profil est `/state/qgis/profiles/default` ; l'utilisateur monte `QGIS3.ini` ou
  le dossier du profil (copie, en écriture). Les jobs (`runner.py`) le lisent ; l'introspection de l'API ne
  positionne pas ce chemin de réglages. `docker/qgis/` contient des secrets : ne jamais le versionner.
- Avec `LOG_LEVEL=DEBUG`, les logs du conteneur listent au démarrage les **connexions QGIS déclarées**
  (`app/worker/connections.py`, bases de données et services web) et le fichier de réglages lu, sans mot de passe,
  jeton ni paramètres d'URL. Elles ne figurent **pas** dans le journal des jobs (demande utilisateur).
- Outils système fournis aux scripts publiés : `7z` (paquet `p7zip-full`, sans le codec RAR). Un script qui en
  appelle un autre impose de l'ajouter au Dockerfile et ici.
- Utilisateur de l'API **non-root par défaut**, choisi par `PUID`/`PGID`. Pas d'instruction `USER` :
  `docker/entrypoint.sh` démarre en root, attribue `/state` et `/results` à `PUID:PGID`, puis bascule avec
  `setpriv`. `PUID=0` conserve root : cas du **Docker rootless**, où root du conteneur = utilisateur de
  l'hôte. L'entrypoint ne modifie **jamais** les droits de `/algorithms` (fichiers de l'hôte) ; avec
  `--user`, `PUID`/`PGID` sont ignorés. `entrypoint.sh` reste en fins de ligne LF (`.gitattributes`).
- Volumes : `/algorithms` (modèles/scripts, **rechargés à chaud** ; `models` et `scripts` en écriture pour
  `PUID:PGID` si la publication par API est utilisée), `/data` (entrées),
  `/results` (sorties), `/state` (base d'état si SQLite).
- `docker/docker-compose.yml` de référence : un service `api` (les jobs sont des sous-process
  de ce conteneur au jalon 1) et deux volumes nommés `results` et `state`.
- Healthcheck : `GET /health` (hors `/oapi`, sans authentification). Le catalogue est préchargé au
  démarrage en tâche de fond (QGIS s'initialise sans bloquer la première requête).
- **Ne pas publier le port 8000** (`expose` seulement) : l'identité vient d'en-têtes forgeables (§13.2).
- Les images se construisent depuis `docker/` ; documenter ici toute variable d'environnement
  ajoutée (section « Configuration » ci-dessous).

### Configuration (variables d'environnement)
> À compléter au fil du développement (nom, défaut, rôle).

| Variable | Défaut | Rôle |
|---|---|---|
| `ALGORITHMS_DIR` | `/algorithms` | Dossier scanné pour modèles/scripts |
| `ENABLED_PROVIDERS` | `native,gdal,model,script` | Providers publiés (ids QGIS d'origine) |
| `RESULTS_DIR` | `/results` | Sorties des jobs (un sous-dossier par job) |
| `OUTPUT_DIRS` | (vide) | Dossiers (liste séparée par des virgules) où un client peut choisir d'écrire une sortie |
| `STATE_DIR` | `/state` | Base SQLite des jobs et profil QGIS (`QGIS_CUSTOM_CONFIG_PATH`) |
| `BACKEND` | `qgis` | `qgis` (prod) ou `stub` (dev/tests sans QGIS) |
| `QGIS_PYTHON_BIN` | interpréteur de l'API | Python (avec PyQGIS) qui exécute les jobs ; remplace `QGIS_PROCESS_BIN` |
| `QGIS_PREFIX_PATH` | `/usr` | Préfixe d'installation de QGIS (PyQGIS) |
| `JOB_TIMEOUT_SECONDS` | `3600` | Durée max d'un job |
| `MAX_CONCURRENT_JOBS` | `2` | Jobs simultanés (sous-process) |
| `REGISTRY_CHECK_INTERVAL` | `0` | Secondes mini entre deux contrôles d'empreinte du dossier `algorithms/` |
| `ADMIN_GROUPS` | (vide) | Groupes/rôles admin (liste séparée par des virgules, **sensible à la casse**) |
| `AUTH_ENABLED` | `true` | `false` = dev : sans `X-Forwarded-User`, utilisateur « anonymous » admin |
| `PUBLISH_ADMIN_ONLY` | `false` | `true` = publication (POST/PUT/DELETE des processus) réservée aux admins |
| `SCHEDULER_ENABLED` | `true` | Active le planificateur (une seule instance de l'API !) |
| `SCHEDULER_TICK_SECONDS` | `15` | Période de vérification des échéances |
| `SCHEDULE_MIN_INTERVAL_SECONDS` | `60` | Intervalle minimal d'une planification `everySeconds` |
| `LOG_LEVEL` | `INFO` | Niveau de logs applicatifs |
| `QGIS_AUTH_CONFIGS` | (vide) | Configurations d'authentification à écrire dans `qgis-auth.db` au démarrage : liste JSON `[{"id": "7 caractères", "username": "...", "password": "...", "name"?, "realm"?, "uri"?, "type"?: "basic"}]`. Seul `basic`. Ajoute ou met à jour, ne supprime jamais ; valeur invalide = démarrage refusé |
| `QGIS_AUTH_PASSWORD_FILE` | `STATE_DIR/qgis-auth.pwd`, généré | Fichier du mot de passe principal de `qgis-auth.db` (variable lue aussi par QGIS) ; obligatoire avec un `qgis-auth.db` existant |
| `PUID`, `PGID` | `10001` | Image Docker : UID/GID de l'API (`0` = root, Docker rootless), lus par l'entrypoint |
| `TZ` | UTC dans l'image, `Europe/Paris` dans le compose | Fuseau horaire du serveur (cron, dates lues et renvoyées) ; sous Windows, fuseau du système |
| `PUBLIC_BASE_URL` | (vide) | URL publique (`https://...`), **à renseigner derrière un reverse proxy TLS** ; sinon déduite de la requête |

## 8. Conventions de développement

- Ce fichier ne contient que ce qui relève du service : pas de configuration d'infrastructure de
  déploiement (reverse proxy, fournisseur d'identité).
- Version : `pyproject.toml` et `app/__init__.py` (à garder identiques) ; tags Git au format `0.3`.
- **Langue** : documentation et messages utilisateur en français ; identifiants de code,
  noms de routes et commentaires techniques en anglais.
- Python ≥ 3.10, typage strict, `ruff` + `mypy`. Schémas Pydantic v2.
- Tests : `pytest`. Les tests de conformité OGC (réponses, codes HTTP, en-têtes `Location`/
  `Prefer`, format des erreurs) sont prioritaires. Utiliser si possible la suite de test
  officielle OGC (ETS) en CI.
- **Hot-reload** : tout test d'ajout/suppression d'un `.model3` pendant que l'API tourne
  doit vérifier `/processes` **et** `/api` (OpenAPI).
- Ne jamais modifier la sémantique d'un `processId` existant (compatibilité clients).
- Commandes de dev (à renseigner dès qu'elles existent) :
  - Environnement de dev (hors QGIS, backend stub) :
    `python -m venv .venv ; .venv\Scripts\pip install -e ".[dev]"`
  - Lancer l'API sans QGIS : `$env:BACKEND="stub"; uvicorn app.main:create_app --factory --reload`
    (le catalogue vient des `algorithms/**/*.stub.json`)
  - Lancer l'API avec QGIS (OSGeo4W) : `python-qgis-ltr.bat -m uvicorn app.main:create_app --factory`
    avec `QGIS_PREFIX_PATH=C:\OSGeo4W\apps\qgis-ltr`
  - Tests : `pytest` (backend stub, aucune dépendance à QGIS)
  - Image Docker (depuis la racine du dépôt) : `docker build -f docker/Dockerfile -t processing_server:dev .`
  ou `docker compose -f docker/docker-compose.yml up --build`
- Documentation : `/docs` (Swagger UI, chargé depuis un CDN : prévoir une alternative en réseau fermé),
  document OpenAPI : `/api`.

## 9. Approches étudiées

| Approche | Statut | Motif |
|---|---|---|
| Plugin QGIS Desktop (in-process) | Écartée | Nécessite une session QGIS ouverte, pas un serveur |
| API FastAPI + `qgis_process` en sous-process | Abandonnée (journal) | Isolation totale, mais messages perdus avec des entrées JSON |
| **API FastAPI + lanceur PyQGIS, un sous-process par job** | **Retenue** | Isolation conservée, journal complet |
| API + workers PyQGIS persistants | Évolution possible | Si la latence de démarrage (1–3 s/job) devient gênante |
| pygeoapi | Écartée | Pas de rechargement à chaud (config et OpenAPI figés au démarrage) |
| Plugin QGIS Server (`QgsServerOgcApi`) | Écartée | Modèle synchrone (jobs longs bloquants), cycle de vie contraint ; Py-QGIS-WPS (3liz) reste une référence |
| Orchestrateur (Airflow/Prefect/K8s) | Non retenue pour l'instant | Lourd ; ré-évaluer si l'infra existe |

## 10. Journal des décisions

> Format : `AAAA-MM-JJ — décision — motif`. Ajouter en bas, ne pas réécrire l'historique.

- 2026-11-24 — FastAPI sur mesure plutôt que pygeoapi — nécessité d'ajouter des algorithmes
  sans redémarrer le conteneur et d'avoir un OpenAPI dynamique.
- 2026-11-24 — Plugin QGIS Server écarté — exécution synchrone, asynchrone/planification à
  construire à côté de toute façon.
- 2026-11-24 — Identifiant de processus `<type>:<algorithme>` (`/processes/native:buffer`) —
  exigence utilisateur, aligné sur les identifiants Processing de QGIS.
- 2026-11-24 — Publication par dépôt de fichiers dans `ALGORITHMS_DIR` (pas de Part 2
  Deploy/Replace/Undeploy dans un premier temps) — simplicité, déploiement géré par Git/volume.
- 2026-11-24 — Livraison en image Docker obligatoire — exigence utilisateur.
- 2026-11-24 — Squelette jalon 1 : les « workers » sont des sous-process `qgis_process` lancés
  par l'API (asyncio + sémaphore `MAX_CONCURRENT_JOBS`) ; pas de service worker séparé ni de
  file externe. Entrées envoyées en JSON sur stdin (`qgis_process run <id> -`), vérifié sur
  QGIS LTR OSGeo4W. Un redémarrage marque les jobs en cours `failed`. Ré-évaluer (Celery/RQ)
  si besoin de reprise ou de plusieurs instances.
- 2026-11-24 — Backend `stub` (`BACKEND=stub`) pour développer et tester sans QGIS ; la
  logique de rechargement (empreinte du dossier) est partagée avec le backend QGIS.
- 2026-11-24 — Paramètres OpenAPI : pas de `Optional[...]`/`anyOf null` dans les routes
  (invalide en OpenAPI 3.0) ; `oas30` est déclaré car le document est validé en test
  (`openapi-spec-validator`).
- 2026-11-24 — Types = identifiants QGIS d'origine (`model`, pas `modele`) — correction
  utilisateur ; supprime la table de mapping prévue initialement.
- 2026-11-24 — Encodage `%3A` du `:` accepté en entrée, forme non encodée en sortie —
  décision utilisateur.
- 2026-11-25 — Préfixe `/oapi` pour tous les endpoints OGC ; authentification par en-têtes du
  proxy, jobs/planifications cloisonnés par utilisateur, rôle admin via `ADMIN_GROUPS` —
  exigences utilisateur (détail au §13 ; implémenté le 2026-11-25).
- 2026-11-25 — **`/docs` central** (page Swagger UI à deux définitions : `/oapi/api` et `/schedules/api`) plutôt qu'un
  document fusionné ou un `/oapi/docs` — le document OGC reste purement OGC. `GET /` redirige vers `/oapi`.
- 2026-11-25 — Planificateur implémenté dans le process de l'API (boucle asyncio, `SCHEDULER_TICK_SECONDS`) ; règles
  cron (5 champs, `croniter`) / `everySeconds` / `at`, **UTC** ; première échéance = prochaine occurrence ; une seule
  exécution des échéances manquées ; anti-chevauchement `skip`. `croniter` ajouté aux dépendances.
- 2026-11-25 — Compose : port 8000 **non publié** (`expose`) car l'identité vient d'en-têtes forgeables.
- 2026-11-25 — `/schedules` est un endpoint racine **hors `/oapi`** (n'interfère pas avec OGC API) ;
  hypothèses du §13 validées (catalogue public, séparateur virgule, admin sur jobs et planifications,
  mode `AUTH_ENABLED=false`, `/health` hors `/oapi`).
- 2026-11-25 — Planification : politique anti-chevauchement `skip` (pas de nouveau job tant qu'un
  job de la même planification est en cours) — décision utilisateur.
- 2026-11-25 — **Exécution synchrone supprimée** : tout appel à `/execution` crée un job (201 +
  `Location`) — harmonise le fonctionnement et les réponses, évite les timeouts de proxy, et
  les jobs planifiés/interactifs partagent la même file (`MAX_CONCURRENT_JOBS`, sémaphore par
  process : une seule instance d'API tant que le planificateur est dans le process).
- 2026-11-25 — Derrière un reverse proxy TLS, **`PUBLIC_BASE_URL` est le réglage recommandé**
  (validé par l'utilisateur) : sans lui, l'API voit http et génère des URL http (mixed content
  dans Swagger UI). `FORWARDED_ALLOW_IPS` écarté (faire confiance à `*` pour des en-têtes
  `X-Forwarded-*` inutiles dans ce cas). Sans `PUBLIC_BASE_URL`, `/api` déclare tout de même
  `servers: [{"url": "/"}]` (relatif), non testé derrière un proxy TLS.
- 2026-11-25 — Utilisateur du conteneur `qps` en UID 10001 — l'UID 1000 est déjà pris par
  l'utilisateur `ubuntu` de l'image de base (build échoué : « UID 1000 is not unique »).
  Les volumes montés depuis l'hôte (`/algorithms`, `/data`) doivent être lisibles par cet UID.
- 2026-11-25 — Image de base `qgis/qgis:3.40.8` — le tag `release-3_40` n'existe pas (build
  échoué chez l'utilisateur) ; tag exact fourni par l'utilisateur.
- 2026-11-24 — Documentation/OpenAPI générée par introspection PyQGIS en mémoire (cache +
  invalidation par hash), pas via `qgis_process list/help` — latence de 1 à 3 s par appel ;
  `qgis_process` conservé seulement pour exécuter les jobs et pour des tests de comparaison.

- 2026-11-26 — En-têtes d'identité reçus et utilisateur résolu journalisés en `DEBUG` (`app/core/auth.py`) ;
  le token (`Authorization`) n'est jamais journalisé.

- 2026-11-26 — Publication par API (`POST`/`PUT`/`DELETE` sur `/oapi/processes`), limitée aux types `model` et
  `script` — demande utilisateur ; complète le dépôt de fichiers (remplace la décision du 2026-11-24 d'écarter
  la Part 2). Réservée aux admins (choix de sécurité). `script` ajouté au défaut de `ENABLED_PROVIDERS`.
- 2026-11-26 — La clé QGIS du dossier des scripts est `SCRIPTS_FOLDERS` (pluriel), celle des modèles
  `MODELS_FOLDER` — avec `SCRIPTS_FOLDER`, aucun script n'était chargé.
- 2026-11-26 — Les utilisateurs autorisés à exécuter des jobs peuvent publier ; `PUBLISH_ADMIN_ONLY`
  (défaut `false`) restreint aux admins — décision utilisateur, remplace la restriction systématique ci-dessus.
- 2026-11-26 — Écarté : réserver remplacement et retrait à l'auteur et aux admins — décision utilisateur ;
  les modèles et scripts restent sans propriétaire.
- 2026-11-30 — Dates en **heure locale du serveur** (`TZ`), renvoyées avec leur décalage ; stockage conservé en UTC —
  demande utilisateur ; remplace le « tout en UTC » du 2026-11-25. Non vérifié dans l'image Docker (`tzdata`, `TZ`).

- 2026-11-30 — Version 0.3 : le nouveau code (FastAPI) **remplace intégralement** celui du dépôt
  `QGISProcessingServer_Test` (pygeoapi) — pygeoapi posait trop de difficultés ; décision utilisateur de
  conserver ce dépôt et son historique plutôt que d'en créer un nouveau.
- 2026-11-30 — La validation du jeton Bearer Azure AD et les listes `ALLOWED_USERS`/`ALLOWED_GROUPS` de la
  0.2 ne sont pas reprises : conséquence du §13.2 (identité fournie par le reverse proxy).
- 2026-11-30 — Utilisateur du conteneur configurable (`PUID`/`PGID`, bascule dans l'entrypoint) — le
  service doit pouvoir écrire dans `models` et `scripts` montés depuis l'hôte, en Docker avec root
  (UID choisi) comme en Docker rootless (root du conteneur). Écarté : la seule directive compose `user:`,
  qui laisse les volumes `state` et `results` à l'ancien propriétaire. Complète la décision du 2026-11-25
  sur l'UID 10001, qui reste le défaut.
- 2026-11-30 — Écarté : exposer les enum des modèles en `string` (libellés). Une entrée enum QGIS vaut un **indice à
  partir de zéro** (documentation de la console Processing) ; le plugin client envoie des indices.
- 2026-11-30 — Enum décrits en `integer` ou `string` selon `usesStaticStrings` — les enum à chaînes statiques étaient
  impossibles à renseigner par l'API. Changement de format pour ces seules entrées (à reporter dans le plugin).
  Vérifié avec QGIS 3.44 local (description d'un modèle réel, `qgis_process`) ; non vérifié : image Docker 3.40.8.
- 2026-11-30 — Jobs exécutés par un **lanceur PyQGIS** (`app/worker/runner.py`) à la place de `qgis_process` —
  journal complet demandé par l'utilisateur ; `qgis_process` ne restitue aucun message avec des entrées JSON.
  Écartés : lanceur réservé au mode debug ; mode texte de `qgis_process` (résultats et types JSON perdus) ;
  relancer en mode texte après un échec (effets de bord rejoués).
- 2026-11-30 — Journal par `GET /oapi/jobs/{jobId}/logs` et membre `debug` (extensions hors norme), journaux dans
  `STATE_DIR/logs` et non dans le dossier du job, pour qu'ils ne soient servis que masqués.
- 2026-11-30 — `7z` ajouté à l'image (`p7zip-full`) — des scripts de l'utilisateur décompressent des archives.
  Codec RAR non inclus. Image non construite.
- 2026-11-30 — Configurations d'authentification `basic` déclarées par `QGIS_AUTH_CONFIGS` — demande utilisateur.
  La variable est retirée de l'environnement avant de lancer les jobs ; l'écriture se fait dans un sous-process
  (`app/worker/auth_configs.py`) sur le profil des jobs. Pas de suppression des configurations retirées de la
  variable (la base peut en contenir d'autres, montées par l'utilisateur).
- 2026-11-30 — Garde-fou refusant à la publication les accès à la base d'authentification — demande
  utilisateur. Analyse statique (AST) : **ce n'est pas une barrière de sécurité** (contournable par noms
  construits à l'exécution, `exec`, programme externe, `QgsDataSourceUri` obtenue par une voie non reconnue).
  Écarté : interdire `exec`/`eval`/`subprocess`, qui bloquerait des scripts légitimes (7-Zip).
- 2026-11-30 — Écarté : corriger au démarrage un `QGIS3.ini` mal encodé (nom de connexion accentué introuvable) —
  décision utilisateur : le service **part du principe que la configuration fournie est correcte** et ne la
  modifie pas pour la réparer.
- 2026-12-01 — Le chemin de destination choisi par le client est respecté, limité à `OUTPUT_DIRS` — demande
  utilisateur (« ce n'est pas au serveur de le définir », chemin connu du serveur). Impacte le plugin, qui doit
  envoyer les destinations. Pas de cloisonnement par utilisateur dans ces dossiers.
- 2026-12-02 — Version 0.4 des deux dépôts — décision utilisateur.

## 11. Questions ouvertes

- `QGIS_AUTH_CONFIGS` : vérifié avec QGIS 3.44 sous Windows (ajout, mise à jour, lecture par un job, mauvais mot
  de passe principal). Non vérifié dans l'image Docker (présence des plugins de chiffrement QCA).

- Lanceur PyQGIS (2026-11-30) : vérifié avec QGIS 3.44 sous Windows (script, modèle en échec, algorithme natif,
  connexion PostgreSQL lue dans le profil `QGIS_CUSTOM_CONFIG_PATH`). Non vérifié : image Docker 3.40.8,
  providers de plugins (GRASS), authentification QGIS (`authcfg`), modèles réels de l'utilisateur.
- Journaux : pas de purge ni de taille maximale ; le masquage des secrets n'est pas exhaustif.

- Un plugin configuré en OAuth2/Bearer suppose un proxy qui valide le jeton et pose les en-têtes : non
  vérifié.
- `PUID`/`PGID` (2026-11-30) : image non construite ; ni le Docker avec root ni le Docker rootless ne sont
  vérifiés.

### État de vérification (2026-11-25)
- ✅ Testé (pytest, backend stub, 43 tests) : préfixe `/oapi` (et absence des anciens chemins), routes OGC, `%3A`,
  rechargement à chaud catalogue + OpenAPI, exécution toujours asynchrone, annulation, erreurs RFC 7807,
  authentification (401), cloisonnement (404), admin via `X-User-Groups`/`X-User-Roles` (casse), `?owner=`,
  `AUTH_ENABLED=false`, planifications (CRUD, cloisonnement, intervalle, exécution unique, anti-chevauchement,
  désactivée), règles cron/intervalle/unique, deux documents OpenAPI 3.0 valides, page `/docs`.
- ✅ Vérifié à la main (2026-11-25) : avec le vrai catalogue QGIS LTR (361 algos), `/oapi/api` est un OpenAPI 3.0
  **valide** (370 chemins) ; `/docs` affiche bien le menu « Select a definition » (OGC / Planifications).
- ⚠️ `FastAPI` récent (0.165) inclut les routeurs **paresseusement** : `app.routes` ne contient pas d'`APIRoute`
  par préfixe. Les specs sont générées depuis `app.routes` puis **filtrées par préfixe de chemin** (`openapi.py`).
- ✅ Vérifié à la main avec QGIS LTR (OSGeo4W) : introspection PyQGIS (361 algos en ~3 s au
  premier chargement) et `qgis_process run ... -` avec JSON sur stdin.
- ❌ **Non vérifié** : build de l'image Docker (daemon arrêté sur le poste), `entrypoint.sh`
  (clés `Processing\Configuration\*_FOLDER` du profil QGIS), rechargement à chaud réel d'un
  `.model3`/script par `provider.refreshAlgorithms()`, exécution d'un modèle via `qgis_process`
  avec le dossier configuré, conversion des sorties fichier en liens `href` sous Linux.
- ✅ 2026-11-26 : publication testée (51 tests, backend stub) ; avec le QGIS local (OSGeo4W), déploiement,
  remplacement, rejet et retrait d'un modèle et d'un script, et exécution d'un script publié par
  `qgis_process`. Non testé : routes HTTP avec QGIS, image Docker, exécution d'un modèle publié.
- Hors périmètre actuel (à faire) : figer la
  version du modèle pour un job en cours (seul le `process_digest` est stocké), progression
  réelle (`progress` passe de 0 à 100), annulation propre côté QGIS, réponse `raw`/`outputs`
  de l'exécution, callbacks.

- Écarts de détail entre l'introspection Python et `qgis_process help` (à lister quand constatés).
- Charge mémoire/démarrage de PyQGIS dans le process API (acceptable ? sinon service de
  registre séparé).
- Mode de transmission des données d'entrée/sortie (partage fichiers, PostGIS, upload ?).
- Redémarrage : les planifications persistent (SQLite) mais les jobs en cours sont marqués `failed` ; pas de reprise.
- Le test des en-têtes derrière Traefik réel (écrasement des `X-Forwarded-User` entrants, `ADMIN_GROUPS`) n'est
  pas vérifié ; Swagger « Try it out » suppose un navigateur déjà authentifié auprès du proxy.
- Autorisations **par processus** (qui peut exécuter quel algorithme) : non traité, §13 ne
  couvre que le cloisonnement par utilisateur.
- Sécurité des scripts Python publiés (signature, revue, droits du dossier, sandbox).
- Base d'état cible (SQLite vs Postgres) et file de jobs (Celery/RQ/maison).

## 12. Sécurité

- Les configurations d'authentification sont **partagées** : tout modèle ou script du serveur peut les utiliser et
  les déchiffrer. Le mot de passe principal généré est à côté de la base, et la variable reste lisible dans la
  configuration du conteneur : donner à ces comptes les seuls droits nécessaires.
- Publier un script Python = exécuter du code arbitraire : dossier `algorithms/` en écriture
  restreinte, exécution en sous-process avec utilisateur non privilégié, limites de
  temps/mémoire par job.
- Avec `PUBLISH_ADMIN_ONLY=false`, tout utilisateur authentifié peut exécuter du code sur le serveur (dès la
  publication, le script est chargé dans le process de l'API) : le **cloisonnement du §13.4 n'est alors plus
  une barrière de sécurité** (`/state` et `/results` sont lisibles par ce code).
- `OUTPUT_DIRS` est partagé : tout utilisateur peut y écraser les fichiers des autres. Le contrôle porte sur le
  paramètre, pas sur ce qu'écrit réellement un script.
- Valider les chemins d'entrée/sortie (pas de traversée de répertoires, liste blanche de
  racines autorisées).
- Aucun secret dans l'image ni dans le dépôt ; configuration par variables d'environnement.

## 13. Préfixe `/oapi`, authentification et cloisonnement

> **Statut : implémenté et testé (2026-11-25)** avec le backend stub ; non vérifié derrière un proxy
> réel. Les points marqués « à confirmer » restent ouverts.

### 13.1 Préfixe `/oapi`
- **Tous** les endpoints liés à OGC API sont sous `/oapi` : `/oapi` et `/oapi/` (landing), `/oapi/conformance`,
  `/oapi/api` (OpenAPI), `/oapi/processes[/{id}[/execution]]`, `/oapi/jobs[/{id}[/results|/files/...]]`.
- **`/schedules` n'est PAS sous `/oapi`** : endpoint racine distinct, hors OGC API (§6), avec son propre
  document OpenAPI `/schedules/api`.
- **Documentation centralisée : `/docs`** (hors `/oapi`, public) = une seule page Swagger UI à **deux définitions**
  (menu déroulant) : `/oapi/api` (strictement OGC) et `/schedules/api`. Pas de document fusionné (le document
  OGC référencé par `service-desc` ne doit contenir que de l'OGC). Pas de `/oapi/docs`.
  Swagger UI est chargé depuis un CDN (jsdelivr) : à embarquer dans l'image pour un réseau fermé.
- Le serveur sert lui-même ce préfixe (`app.include_router(..., prefix="/oapi")`) : le reverse proxy route
  `/oapi` **sans le retirer**. Les liens générés (`links`, `Location`) valent `PUBLIC_BASE_URL` + `/oapi/...`.
  Les `servers` des OpenAPI valent `PUBLIC_BASE_URL` (ou `/` si vide) et les chemins portent déjà `/oapi`.
- Hors `/oapi` : `/schedules`, `/docs`, `GET /health` (sans authentification) et `GET /` (redirection 307 relative
  vers `/oapi`).
- Aucune ressource sous l'ancien chemin (`/processes`, `/jobs`...) : testé (404).

### 13.2 Identité (fournie par le reverse proxy)
- L'utilisateur est dans l'en-tête **`X-Forwarded-User`** ; ses groupes dans **`X-User-Groups`**.
  Les rôles peuvent aussi arriver dans **`X-User-Roles`**. Les valeurs sont des listes séparées
  par des virgules (décision validée) ; espaces autour ignorés. **Comparaison sensible à la casse** (décision validée : `Admin` ≠ `admin`).
- Le serveur **ne fait pas** l'authentification : il fait confiance à ces en-têtes. Conséquence
  de sécurité : **le port 8000 ne doit jamais être joignable sans passer par le proxy** (sinon
  n'importe qui forge `X-Forwarded-User`). En production : pas de `ports:` publié dans le compose,
  réseau Docker partagé avec le seul proxy ; le proxy doit **écraser** ces en-têtes reçus du client.
- Absence de `X-Forwarded-User` sur une route protégée → **401** (Problem Details).
- Le projet se limite à vérifier ces en-têtes ; le choix et la configuration du proxy sont hors périmètre.
  Le plugin Traefik OIDC permet par exemple de les fournir.

### 13.3 Routes protégées
- **Authentification requise** : exécution (`POST .../execution`), `/oapi/jobs/**`,
  `/schedules/**`.
- **Authentification requise** aussi pour la publication (`POST /oapi/processes`, `PUT`/`DELETE
  /oapi/processes/{id}`, §5.5) ; admin requis si `PUBLISH_ADMIN_ONLY=true`.
- **Publiques** (décision validée) : landing, `/oapi/conformance`, `/oapi/api`, `/schedules/api`, `/docs`, `/health`,
  `GET /oapi/processes[/{id}]` (catalogue et descriptions).

### 13.4 Cloisonnement
- Chaque job et chaque planification porte un **propriétaire** (`owner`, valeur de `X-Forwarded-User`).
  Un job créé par une planification a le même propriétaire que la planification.
- Un utilisateur ne voit et ne manipule que **ses** jobs et planifications (liste, statut, résultats,
  fichiers, annulation). Accès à la ressource d'un autre : **404** (pas 403, pour ne rien révéler).
- Les fichiers de résultats (`/jobs/{id}/files/...`) suivent la même règle.
- Migration SQLite : colonne `owner` ajoutée ; les jobs existants sans propriétaire ne sont visibles
  que des admins.

### 13.5 Rôle admin
- Les groupes admin sont définis par la variable d'environnement **`ADMIN_GROUPS`** (liste séparée
  par des virgules). Si `X-User-Groups` **ou** `X-User-Roles` contient l'un d'eux, l'utilisateur est admin.
- Un admin peut **lister l'ensemble des jobs et des planifications**, et filtrer par utilisateur
  (paramètre `?owner=<user>`, nom validé ; ignoré pour un utilisateur non admin ; chaque job/planification expose son champ `owner`) ; il peut aussi **consulter et annuler/supprimer**
  les jobs **et** les planifications d'autrui (décision validée). Les jobs qu'il exécute restent à son nom.
- Une exécution est toujours au nom de l'appelant, jamais « au nom de » un autre utilisateur.

### 13.6 Configuration
`ADMIN_GROUPS`, `AUTH_ENABLED`, `SCHEDULER_*` : voir le tableau du §7. Avec `AUTH_ENABLED=false`, un en-tête
`X-Forwarded-User` présent reste pris en compte ; sans lui l'utilisateur est « anonymous » (admin).

### 13.7 Tests
Écrits (`tests/test_auth.py`, `tests/test_schedules.py`, `tests/test_api.py`) : sans en-tête → 401 ; routes publiques
accessibles ; deux utilisateurs cloisonnés (404, y compris fichiers) ; admin voit tout, filtre `?owner=`, consulte et
supprime ; admin via `X-User-Groups` **et** `X-User-Roles` ; casse (`Admin` ≠ `admin`) ; liens en `/oapi` ; anciens chemins → 404.
