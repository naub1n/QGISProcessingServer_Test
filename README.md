# QGIS Processing Server

Service qui expose les algorithmes **QGIS Processing** (natifs, GDAL, modèles `.model3`, scripts Python)
par une API **OGC API – Processes**. Il permet de :

- **publier** des modèles et des scripts, sans redémarrer le service ;
- **exécuter** un algorithme de manière asynchrone (jobs) ;
- **planifier** une exécution (cron, intervalle ou date unique).

Il fonctionne avec le plugin QGIS
[QGISProcessingServerPlugin](https://github.com/naub1n/QGISProcessingServerPlugin).

> ## ⚠️ La version 0.3 change complètement le fonctionnement côté serveur
>
> La version 0.3 est une **réécriture complète**. Les versions 0.1 et 0.2 reposaient sur **pygeoapi** et un
> conteneur « worker » séparé ; la 0.3 est une application **FastAPI** sur mesure. La configuration, une
> partie de l'API et le stockage changent : voir [Passer de la 0.2 à la 0.3](#passer-de-la-02-à-la-03).
> Le plugin doit porter le même numéro de version mineure que le serveur (0.4 avec 0.4).

## Pourquoi pygeoapi a été abandonné

pygeoapi posait trop de difficultés pour ce besoin :

- le catalogue et le document OpenAPI sont figés au démarrage : un modèle ou un script publié
  n'apparaissait qu'après un **redémarrage** (d'où un mécanisme de redémarrage planifié, avec refus des
  exécutions pendant ce temps) ;
- il fallait **générer la configuration** (un processus par algorithme) avec un appel
  `qgis_process help` par algorithme, soit quelques secondes chacun, et gérer un cache ;
- la liste des processus et des jobs n'avait **ni `offset` ni lien `next`** ;
- le cloisonnement par utilisateur demandait de dériver les gestionnaires de jobs, de contourner la perte du
  contexte de requête entre threads et de **modifier pygeoapi à l'exécution** (monkeypatch) pour exposer
  les paramètres et la planification des jobs ;
- ces adaptations dépendaient de la version de pygeoapi et pouvaient casser sans erreur visible.

## Fonctionnement

```
Client ──HTTP──> API FastAPI ──> file de jobs ──> sous-process PyQGIS ──> résultats, journal
                    │  ▲
                    │  └── registre des algorithmes (introspection PyQGIS, rechargé à chaud)
                    ▼
              SQLite (jobs, planifications) <── planificateur
```

- **Un seul conteneur**, basé sur l'image QGIS LTR (`qgis/qgis:3.40.8`), avec la commande `7z` pour les scripts
  qui décompressent des archives.
- L'API décrit les algorithmes par **introspection PyQGIS** : types, valeurs par défaut, énumérations et
  obligations sont déduits de QGIS, rien n'est écrit algorithme par algorithme.
- Chaque job s'exécute dans un **process isolé** (un lanceur PyQGIS) : un plantage de QGIS n'arrête pas l'API.
  Le nombre de jobs simultanés est limité (`MAX_CONCURRENT_JOBS`).
- Un modèle ou un script ajouté, modifié ou supprimé est visible **immédiatement**, y compris dans
  l'OpenAPI.

### Identifiants des processus

`<type>:<algorithme>`, avec les identifiants d'origine de QGIS : `native:buffer`,
`gdal:cliprasterbyextent`, `model:mon_modele`, `script:mon_script`. Seuls les fournisseurs listés dans
`ENABLED_PROVIDERS` sont publiés.

## Points d'entrée

| Méthode et chemin | Rôle | Authentification |
|---|---|---|
| `GET /oapi`, `/oapi/conformance`, `/oapi/api` | accueil, conformité, OpenAPI | non |
| `GET /oapi/processes`, `/oapi/processes/{id}` | liste et description des algorithmes | non |
| `POST /oapi/processes/{id}/execution` | créer un job | oui |
| `GET /oapi/jobs`, `/oapi/jobs/{jobId}` | liste et statut des jobs | oui |
| `GET /oapi/jobs/{jobId}/results`, `/oapi/jobs/{jobId}/files/...` | résultats et fichiers produits | oui |
| `GET /oapi/jobs/{jobId}/logs` | journal d'exécution (hors norme OGC) | oui |
| `DELETE /oapi/jobs/{jobId}` | annuler ou supprimer un job | oui |
| `POST /oapi/processes`, `PUT`/`DELETE /oapi/processes/{id}` | publier, remplacer, retirer un modèle ou un script | oui |
| `GET`/`POST /schedules`, `GET`/`PUT`/`DELETE /schedules/{id}` | planifications (hors norme OGC) | oui |
| `GET /docs` | documentation Swagger (OGC et planifications) | non |
| `GET /health` | état du service | non |

## Démarrage

Depuis la racine du dépôt :

```bash
docker compose -f docker/docker-compose.yml up --build
```

Le compose de référence **ne publie pas le port 8000** : l'API s'utilise derrière un reverse proxy qui
authentifie les utilisateurs. Pour un essai local sans proxy, dans
[docker/docker-compose.yml](docker/docker-compose.yml) : passer `AUTH_ENABLED` à `"false"` et décommenter
`ports`. La documentation est alors sur <http://localhost:8000/docs>.

### Utilisateur du conteneur et droits sur `models` et `scripts`

Les modèles et scripts sont montés depuis l'hôte (`algorithms/models`, `algorithms/scripts`). Pour les
publier par l'API, l'utilisateur de l'API doit pouvoir y écrire. Il se choisit avec `PUID` et `PGID`
(10001 par défaut).

**Docker avec root** : indiquer l'UID et le GID du propriétaire des dossiers.

```bash
PUID=$(id -u) PGID=$(id -g) docker compose -f docker/docker-compose.yml up -d --build
```

**Docker rootless** : le root du conteneur correspond à l'utilisateur de l'hôte qui lance Docker.

```bash
PUID=0 PGID=0 docker compose -f docker/docker-compose.yml up -d --build
```

Pour ne pas répéter ces variables, les écrire dans `docker/.env` (`PUID=0` et `PGID=0` sur deux lignes).

- Créer les dossiers sur l'hôte **avant** le premier démarrage, sinon Docker les crée lui-même (au nom de
  root avec Docker classique).
- Au démarrage, `/state` et `/results` sont attribués à `PUID:PGID`. Les droits de `/algorithms` ne sont
  jamais modifiés ; un avertissement apparaît dans les logs si `models` ou `scripts` n'est pas accessible
  en écriture.
- `PUID=0` avec un Docker **non** rootless fait tourner l'API, les jobs et les scripts publiés avec le vrai
  root : à éviter.
- Les données de `/data` doivent être lisibles par cet utilisateur.

### Réglages QGIS : connexions PostgreSQL, OGC...

Le serveur part d'un **profil QGIS vide**. Pour que les algorithmes retrouvent les connexions enregistrées
(PostgreSQL, WMS, WFS, OGC API...) et les autres réglages, monter **le fichier `QGIS3.ini`** ou **le dossier
du profil**. Dans le conteneur, le profil est `/state/qgis/profiles/default`.

Sur un poste, le profil s'ouvre depuis QGIS : *Préférences > Profils utilisateurs > Ouvrir le dossier du profil
actif*. Le fichier de réglages y est `QGIS/QGIS3.ini`. Copier le fichier ou le dossier dans `docker/qgis/`,
puis ajouter **l'un** de ces volumes au service `api` :

```yaml
    volumes:
      # le fichier de réglages seul
      - ./qgis/QGIS3.ini:/state/qgis/profiles/default/QGIS/QGIS3.ini
      # ou bien le dossier du profil complet
      # - ./qgis/mon_profil:/state/qgis/profiles/default
```

- **Vérifier le montage** : avec la variable `LOG_LEVEL: "DEBUG"`, les logs du conteneur listent au démarrage
  les connexions déclarées et le fichier de réglages lu (sans mots de passe).
- **Monter une copie**, pas le profil utilisé par QGIS sur le poste : le serveur écrit dans `QGIS3.ini` et, au
  démarrage, attribue les fichiers montés sous `/state` à `PUID:PGID`.
- **Pas de montage en lecture seule** (`:ro`) : le démarrage ou l'enregistrement des réglages échouerait.
- Un fichier monté seul peut ne pas être réenregistré par QGIS ; en cas de problème, monter le dossier.
- Les noms des connexions doivent être ceux qu'utilisent les modèles, et les serveurs doivent être joignables
  depuis le conteneur (`localhost` y désigne le conteneur lui-même). Les chemins Windows du profil n'y existent pas.
- Les mots de passe enregistrés dans une connexion figurent **en clair** dans `QGIS3.ini` : protéger le fichier et
  ne pas le versionner. Tout modèle ou script exécuté sur le serveur peut les lire, quel que soit l'utilisateur.
- Les connexions par **configuration d'authentification** (`authcfg`) demandent en plus la configuration elle-même :
  voir la section suivante.

### Configurations d'authentification (`authcfg`)

La variable `QGIS_AUTH_CONFIGS` déclare des configurations d'authentification, écrites à chaque démarrage dans
la base `qgis-auth.db` du profil. **Seul le type `basic`** (utilisateur et mot de passe) est pris en charge.

C'est une liste JSON, à définir hors du dépôt, par exemple dans `docker/.env` :

```
QGIS_AUTH_CONFIGS='[{"id":"pgbase1","name":"Base referentiels","username":"qgis_serveur","password":"..."}]'
```

| Champ | Obligatoire | Rôle |
|---|---|---|
| `id` | oui | 7 lettres ou chiffres ; **celui qu'utilisent les modèles et les connexions** (`authcfg`) |
| `username` | oui | utilisateur |
| `password` | non | mot de passe |
| `name` | non | nom affiché (par défaut, l'`id`) |
| `realm`, `uri` | non | champs facultatifs de la configuration QGIS |
| `type` | non | `basic`, seule valeur acceptée |

Le compose de référence transmet déjà la variable au conteneur. L'`id` d'une configuration existante sur un
poste se lit dans QGIS : *Préférences > Options > Authentification*.

- Les configurations sont **ajoutées ou mises à jour**, jamais supprimées : retirer une entrée de la variable ne
  l'efface pas de la base.
- Un format invalide ou un mot de passe principal refusé **empêche le démarrage** (voir les logs du conteneur).
- La base est protégée par un **mot de passe principal** généré dans `/state/qgis-auth.pwd`. Si vous montez un
  `qgis-auth.db` existant, écrire son mot de passe principal dans un fichier monté dans le conteneur et désigner
  ce fichier par `QGIS_AUTH_PASSWORD_FILE`.
- **Sécurité :** tout modèle ou script exécuté sur le serveur peut utiliser et déchiffrer ces configurations, quel
  que soit l'utilisateur, et la variable reste lisible dans la configuration du conteneur. Donner à ces comptes
  les seuls droits nécessaires.
- La **publication par l'API** refuse (400) un script ou un modèle qui lit ou écrit la base d'authentification ;
  utiliser une configuration par son `id` reste permis. Pour lire une URI de source de données, écrire
  `uri.uri(False)` et `uri.connectionInfo(False)` : sans cela, QGIS remplace l'`authcfg` par les identifiants. C'est un **garde-fou contre les usages directs, pas une
  protection** : il se contourne, et ne contrôle pas les fichiers déposés dans `algorithms/`. Ne laisser publier
  que des personnes de confiance (`PUBLISH_ADMIN_ONLY=true`).
- Non vérifié dans l'image Docker (testé avec QGIS 3.44 sous Windows).

> La page `/docs` charge Swagger UI depuis un CDN : elle ne s'affiche pas sur un réseau fermé.

## Authentification et droits

Le serveur **n'authentifie pas** lui-même : il fait confiance aux en-têtes posés par le reverse proxy.

- `X-Forwarded-User` : l'utilisateur. Sans lui, une route protégée répond **401** ;
- `X-User-Groups` et `X-User-Roles` : groupes et rôles, séparés par des virgules.

> **Sécurité :** l'API ne doit jamais être joignable sans passer par le proxy, qui doit écraser ces en-têtes
> reçus du client. Sinon n'importe qui peut se faire passer pour un autre.

Chaque utilisateur ne voit que **ses** jobs et planifications (la ressource d'un autre répond **404**). Les
membres d'un groupe listé dans `ADMIN_GROUPS` (sensible à la casse) voient et gèrent tout, et peuvent
filtrer avec `?owner=`.

La publication est ouverte à tout utilisateur authentifié par défaut. **Publier un script revient à exécuter
du code sur le serveur** : `PUBLISH_ADMIN_ONLY=true` la réserve aux administrateurs.

## Exemples

Ils supposent un accès local avec `AUTH_ENABLED=false` ; derrière un proxy, ajouter l'authentification
qu'il attend.

### Décrire et exécuter un algorithme

```bash
curl http://localhost:8000/oapi/processes/native:buffer

curl -i -X POST http://localhost:8000/oapi/processes/native:buffer/execution \
  -H 'Content-Type: application/json' \
  -d '{"inputs": {"INPUT": "/data/communes.gpkg", "DISTANCE": 100}}'
```

L'exécution est **toujours asynchrone** : réponse `201`, en-tête `Location` vers le job. Les sorties non
fournies sont écrites dans le dossier du job et proposées en liens dans les résultats.

Pour choisir où écrire une sortie, donner son chemin dans `inputs` (ex. `"OUTPUT": "/output/tampon.gpkg"`).
C'est un chemin **du serveur**, dans un dossier listé par `OUTPUT_DIRS`, dont le dossier parent existe ; il doit
être accessible en écriture à `PUID:PGID`. Le résultat est alors renvoyé comme chemin, sans lien de
téléchargement. Ces dossiers sont communs à tous les utilisateurs : un fichier existant peut être écrasé.

```bash
curl http://localhost:8000/oapi/jobs/<jobID>
curl http://localhost:8000/oapi/jobs/<jobID>/results
```

Statuts : `accepted`, `running`, `successful`, `failed`, `dismissed`.

### Journal d'exécution et mode debug

```bash
curl http://localhost:8000/oapi/jobs/<jobID>/logs
```

Le journal (texte) reprend les messages que QGIS affiche pendant un traitement : paramètres, étapes d'un
modèle, informations, avertissements, erreurs. Il est lisible pendant l'exécution.

Pour plus de détails, ajouter `"debug": true` au corps de l'exécution (ou de la planification) : traces
GDAL (`CPL_DEBUG`), sorties des étapes d'un modèle et trace Python de l'erreur.

Les mots de passe reconnus sont remplacés par `***`, **sans garantie d'exhaustivité** : relire un journal
avant de le transmettre. Les journaux sont conservés dans `/state/logs` jusqu'à la suppression du job.

### Publier un modèle ou un script

Seuls les types `model` et `script` se publient, avec un fichier de 1 Mo au maximum. Le nom
(`[A-Za-z0-9_-]`) doit être **celui déclaré dans le fichier**.

```bash
jq -n --rawfile c mon_modele.model3 \
  '{processDescription: {id: "model:mon_modele"}, executionUnit: {value: $c}}' |
curl -i -X POST http://localhost:8000/oapi/processes \
  -H 'Content-Type: application/ogcapppkg+json' --data-binary @-
```

`PUT /oapi/processes/model:mon_modele` remplace, `DELETE` retire. On peut aussi déposer les fichiers dans
`algorithms/models` et `algorithms/scripts`.

### Planifier une exécution

```bash
curl -i -X POST http://localhost:8000/schedules \
  -H 'Content-Type: application/json' \
  -d '{"title": "Tampon hebdomadaire",
       "processId": "native:buffer",
       "inputs": {"INPUT": "/data/communes.gpkg", "DISTANCE": 100},
       "schedule": {"cron": "0 6 * * 1"},
       "enabled": true}'
```

- `schedule` contient **une seule** clé : `cron` (5 champs), `everySeconds` (60 au minimum par défaut) ou
  `at` (date ISO 8601, exécution unique).
- Les dates sont en **heure locale du serveur** (`TZ`) et renvoyées avec leur décalage.
- L'identifiant est attribué par le serveur. Pour activer ou désactiver, renvoyer la planification en
  entier par `PUT` avec `enabled` modifié.
- Si le job précédent n'est pas terminé, l'échéance est sautée. Après un arrêt du serveur, les échéances
  manquées donnent une seule exécution.
- Les jobs produits apparaissent dans `/oapi/jobs` (champ `scheduleID`), au nom du propriétaire.

## Configuration

| Variable | Défaut | Rôle |
|---|---|---|
| `ALGORITHMS_DIR` | `/algorithms` | dossier des modèles et scripts |
| `ENABLED_PROVIDERS` | `native,gdal,model,script` | fournisseurs publiés |
| `RESULTS_DIR` | `/results` | sorties des jobs |
| `OUTPUT_DIRS` | (vide) | dossiers où un client peut choisir d'écrire une sortie |
| `STATE_DIR` | `/state` | base SQLite et profil QGIS |
| `QGIS_AUTH_CONFIGS` | (vide) | configurations d'authentification `basic` (JSON), voir plus haut |
| `QGIS_AUTH_PASSWORD_FILE` | `/state/qgis-auth.pwd`, généré | mot de passe principal de `qgis-auth.db` |
| `ADMIN_GROUPS` | (vide) | groupes administrateurs |
| `AUTH_ENABLED` | `true` | `false` = développement, utilisateur anonyme administrateur |
| `PUBLISH_ADMIN_ONLY` | `false` | publication réservée aux administrateurs |
| `PUBLIC_BASE_URL` | (vide) | URL publique, **à renseigner derrière un proxy TLS** |
| `MAX_CONCURRENT_JOBS` | `2` | jobs simultanés |
| `JOB_TIMEOUT_SECONDS` | `3600` | durée maximale d'un job |
| `SCHEDULER_ENABLED` | `true` | active le planificateur |
| `TZ` | UTC (`Europe/Paris` dans le compose) | fuseau du serveur |
| `PUID`, `PGID` | `10001` | utilisateur de l'API dans le conteneur ; `0` en Docker rootless |
| `LOG_LEVEL` | `INFO` | niveau de journalisation |

La liste complète est dans [CLAUDE.md](CLAUDE.md), section 7.

Volumes : `/algorithms` (accessible en écriture à `PUID:PGID` pour publier par l'API), `/data`
(données d'entrée), `/results`, `/state`. Réglages et connexions QGIS : voir
[Réglages QGIS](#réglages-qgis--connexions-postgresql-ogc).

## Développement

Sans QGIS, avec le catalogue factice (PowerShell) :

```powershell
python -m venv .venv
.venv\Scripts\pip install -e ".[dev]"
$env:BACKEND="stub"; .venv\Scripts\uvicorn app.main:create_app --factory --reload
.venv\Scripts\pytest
```

## Passer de la 0.2 à la 0.3

Il n'y a **pas de migration automatique** : les jobs et les planifications de la 0.2 ne sont pas repris, il
faut recréer les planifications.

| Sujet | 0.2 | 0.3 |
|---|---|---|
| Socle | pygeoapi + conteneur worker | FastAPI, un seul conteneur |
| Processus générique `qgis` (`algorithm`, `parameters`) | disponible | supprimé : un processus par algorithme |
| Publication | `POST /oapi/worker/models` et `/scripts`, admins | `POST`/`PUT`/`DELETE /oapi/processes`, tout utilisateur par défaut |
| Prise en compte d'un modèle | après redémarrage | immédiate |
| Corps d'une planification | `process_id`, `trigger`, `trigger_args` | `processId`, `schedule` |
| Activer / désactiver | `POST /schedules/{id}/enable` et `/disable` | `PUT /schedules/{id}` |
| Jeton `Bearer` Azure AD | validé par l'API | **non géré** : c'est au proxy de le valider et de poser les en-têtes |
| `ALLOWED_USERS`, `ALLOWED_GROUPS`, `ADMIN_USERS` | disponibles | supprimés (`ADMIN_GROUPS` seul) |
| `GET /me` | disponible | supprimé |
| Stockage | TinyDB (PostgreSQL ou MongoDB en option) | SQLite |
| Redémarrage planifié (`QGIS_RESTART_*`) | disponible | supprimé, devenu inutile |
| Documentation | interface pygeoapi | `/docs` |

Le code de la 0.2 reste disponible sous le tag `0.2`.

## Limites connues

- Les champs `outputs`, `response` et `subscriber` d'une exécution sont ignorés.
- Les journaux ne sont pas purgés automatiquement.
- La progression d'un job passe de 0 à 100 sans étape intermédiaire.
- Un redémarrage marque les jobs en cours `failed` ; une seule instance de l'API est possible.
- Les autorisations ne se règlent pas algorithme par algorithme.
- La construction de l'image Docker et le fonctionnement derrière un reverse proxy restent à valider
  (voir [CLAUDE.md](CLAUDE.md), section 11).

## Licence

GNU GPL v3, voir [LICENSE](LICENSE).
