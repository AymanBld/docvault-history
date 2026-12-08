# DocVault 2.0 — agent métier de gestion documentaire (GED)

Agent de la filière **automatisation métier** pour la plateforme multi-agents (Noyau v1 externe).
Équipe ANI — ESTIN, 2026-2027.

DocVault **numérise** les PDF, scans et photos, en **extrait les informations**, puis **archive** les documents. Il les rend **retrouvables en quelques millisecondes**, aide à les **gérer** (approbations, versions, partage, conservation légale) et en donne une **vue analytique** (catégories, origine, évolution, statuts).

---

## 1. Démarrage

### Démarrer sur un nouvel ordinateur

Clonez ce dépôt, lancez Docker Desktop ou Docker Engine avec Compose v2, puis ouvrez un terminal dans le dossier qui contient `compose.yaml`.

```sh
docker compose up --build --wait
```

Compose démarre DocVault, PostgreSQL, Nextcloud et ClamAV. Le premier démarrage génère les secrets et peut prendre quelques minutes. Vérifiez l'état de l'agent sur [localhost:8090/health](http://localhost:8090/health).

### Relier DocVault au Noyau

Le Noyau fourni par l'enseignant s'exécute séparément. DocVault l'utilise pour la connexion des comptes, la souscription des entreprises et le bus d'échange. Les deux services doivent pouvoir se joindre.

- **Noyau lancé directement sur la même machine.** Par défaut, DocVault contacte `http://host.docker.internal:8000` et communique au Noyau `http://localhost:8090` comme adresse de retour. Le port 8000 du Noyau doit être joignable depuis Docker.
- **Noyau dans un conteneur sur la même machine.** Dans `.env`, renseignez `NOYAU_NETWORK` avec le nom du réseau Docker du Noyau, `NOYAU_URL` avec son adresse sur ce réseau (par exemple `http://noyau:8000`) et `DOCVAULT_CALLBACK_URL=http://docvault-agent:8090`. Démarrez avec `docker compose -f compose.yaml -f compose.noyau.yaml up --build --wait`.
- **Noyau sur une autre machine.** Dans `.env`, définissez `NOYAU_URL` avec l'adresse du Noyau et `DOCVAULT_CALLBACK_URL` avec une adresse de DocVault accessible depuis le Noyau sur le réseau privé. Pour publier directement le port sur ce réseau, définissez `DOCVAULT_BIND_ADDRESS` avec l'adresse IP privée de la machine DocVault.

Le fichier [`.env.example`](.env.example) indique les réglages disponibles. Relancez Compose après avoir modifié `.env`.

Pour soumettre DocVault au catalogue du Noyau, lancez cette commande depuis le dépôt de l'agent.

```sh
docker compose exec docvault python scripts/submit_agent.py
```

L'administrateur de la plateforme certifie et publie l'agent dans le Noyau. Si DocVault figure déjà au catalogue, vérifiez avec cet administrateur que la fiche pointe vers votre instance. Souscrivez ensuite à DocVault depuis un compte d'entreprise du Noyau, puis connectez-vous avec ce compte dans [DocVault](http://localhost:8090/ui). Vous pouvez importer un PDF fictif depuis `samples/`.

### Arrêter ou redémarrer

```sh
docker compose stop
docker compose up --wait
```

Les bases, les archives et les secrets restent dans les volumes Docker. Si les ports hôte sont occupés, changez `DOCVAULT_PORT` ou `NEXTCLOUD_PORT` dans `.env`. Utilisez le nouveau port dans le navigateur et dans `DOCVAULT_CALLBACK_URL` si le Noyau passe par le port hôte. Pour une installation avec `compose.noyau.yaml`, conservez les deux options `-f` lors du redémarrage.

### Scénario de démonstration complet

```sh
docker compose exec docvault python scripts/demo_scenario.py --admin-email admin@example.dz
```

Remplacez `admin@example.dz` par le compte administrateur de votre Noyau de test et saisissez son mot de passe à l'invite. Le scénario crée une entreprise de test, importe huit documents fictifs, publie une commande, une expédition et une facture sur le bus, puis vérifie la recherche et le rapprochement.

---

## 2. Accès et rôles

| Espace | Connexion | Droits |
|---|---|---|
| **Administrateur d'entreprise** | Compte `company_admin` du noyau (e-mail et mot de passe) | Tous les droits sur les données de son entreprise |
| **Utilisateur d'entreprise** | Compte `company_user` du noyau | Consulter, importer, corriger, valider, commenter, partager. Pas de suppression, destruction, paramètres, gel juridique ni approbation. |
| **Administrateur de la plateforme** (`/ui/admin`) | Compte `platform_admin` du noyau ou `DOCVAULT_ADMIN_TOKEN` | Supervision : entreprises, volumes, santé des composants, file de traitement, reprise des traitements bloqués. **Aucun accès au contenu des documents.** |

---

## 3. Fonctionnalités

### Numérisation (OCR)
- Le texte natif des PDF est lu directement, **sauf s'il est inexploitable** (caractères mal encodés, simple mention « Scanned with… » posée sur un scan pleine page) : la page est alors lue par OCR.
- Les pages scannées passent par **Tesseract 5** en **français, anglais et arabe**, avec :
  - la **détection de l'écriture** de chaque page (OSD) : une page latine est lue en français + anglais **sans l'arabe**, qui faisait apparaître des caractères parasites sur les scans bruités ; une page arabe est lue avec toutes les langues ;
  - la **détection d'orientation** à 90, 180 ou 270° dès la première lecture ;
  - une **résolution adaptée** à la taille de la page (une photo de téléphone est agrandie, une page géante est réduite) ;
  - un **redressement** automatique (profil de projection, de -6° à +6°) ;
  - un **nettoyage des scans pâles ou bruités** : filtre médian, égalisation du fond (ombres), binarisation d'Otsu ;
  - un **seuillage adaptatif** en dernier recours ; chaque passe est limitée dans le temps (`OCR_PASS_TIMEOUT`).
- Si la confiance est faible, plusieurs stratégies sont essayées et **la meilleure lecture est retenue**.
- Un **PDF cherchable** est produit, au format **PDF/A** si OCRmyPDF est installé.
- Formats acceptés : PDF et images (PNG, JPEG, TIFF multipage, WebP). Sur mobile, on peut **prendre une photo** directement.

### Classification
- 9 catégories, des sous-types (CDD, CDI, bail, prestation, attestation, procès-verbal, avoir…), des règles **explicables** en **français, anglais et arabe** (les indices retenus sont affichés).
- **Tolérance aux erreurs d'OCR** : lettres espacées (« F A C T U R E »), chiffres lus à la place de lettres (« C0NTRAT »), mots coupés en fin de ligne, mots-titres à une lettre près (« FACTUER », « AGREEMNT »).
- **« Autre document » en dernier recours** : dès qu'une catégorie a un indice réel, elle est proposée. Si le signal est faible, la confiance est plafonnée et le document passe en validation humaine au lieu d'être rangé dans « Autre ».
- **Apprentissage** à partir des corrections : un modèle bayésien par entreprise, entraîné uniquement sur les validations humaines.
- **Découpage** des PDF qui contiennent plusieurs documents (une facture suivie de son bon de livraison, par exemple).

### Métadonnées extraites (au moins 5 par document, jusqu'à plus de 30)

| Type | Exemples |
|---|---|
| Toutes catégories | Titre, numéro, date, période, langue, devise, **wilaya** (déduite du RC ou de l'adresse), mots-clés, références légales citées |
| Facture, devis, bons | Émetteur et client avec leurs adresses ; NIF, NIS, RC, article d'imposition, RIB ; HT, remise, taux et montant de TVA, timbre, TTC, net à payer ; montant en lettres ; mode et conditions de paiement ; **lignes de détail** (désignation, quantité, **prix unitaire exact**, montant) |
| Contrat | Parties, objet, CDD ou CDI, dates de début et de fin (la fin est calculée à partir de la durée), préavis, poste, salaire ou loyer, lieu de signature, nombre d'exemplaires, juridiction |
| Bulletin de paie | Salaire de base et brut, primes, cotisations, IRG, retenue de sécurité sociale, net à payer, période, matricule, poste |
| Relevé, document administratif | Banque, compte, titulaire, période, soldes, totaux ; organisme, bénéficiaire, signataire, validité |

Autres mécanismes d'extraction :
- **Erreurs d'OCR tolérées** (« TIC » au lieu de « TTC »…), **libellés arabes** reconnus (رقم التعريف الجبائي, السجل التجاري…).

### Contrôles
- **Facture** :
  - mentions exigées par le **décret exécutif 05-468** ;
  - cohérence HT + TVA + timbre = TTC, TVA = HT × taux, taux de 19 % ou 9 % ;
  - montant en lettres égal au montant en chiffres ;
  - somme des lignes égale au total HT.
- **Contrat de travail** : terme du CDD obligatoire (**loi 90-11**, art. 12).
- Une incohérence bloque l'archivage automatique.

### Archivage et intégrité
- Dépôt dans **Nextcloud (WebDAV)** ou en local : `DocVault/<entreprise>/<Catégorie>/<AAAA>/<MM>/`. À côté de chaque fichier : le PDF cherchable et une fiche `metadata.json`.
- **SHA-256** calculé au dépôt, relu après l'écriture, puis vérifié à chaque téléchargement. Le fichier et sa fiche JSON reflètent l'état au moment de l'archivage.
- **Validation** : les imports attendent une validation par défaut. L'administrateur de l'entreprise peut activer l'archivage automatique dans les paramètres.
- **Corrections après archivage** : « Corriger les métadonnées » met à jour la fiche et la recherche dans DocVault. L'historique de la fiche conserve l'auteur, la date et les valeurs corrigées.
- **Versions** : on dépose une version corrigée, l'ancienne reste archivée et est marquée « remplacée ».
- **Doublons** : un doublon exact est refusé. Un doublon probable (même numéro et même émetteur, ou scan quasi identique) est signalé pour vérification.
- **Conservation légale** : 10 ans pour les pièces comptables, contrats et bulletins de paie, 5 ans pour les autres documents (réglable). On peut placer un **gel juridique**. La **destruction** est contrôlée : réservée à l'administrateur et confirmée en saisissant la référence.

### Gestion
- **Circuit d'approbation** des factures d'achat : à approuver → approuvée → bon à payer → payée (ou rejetée, avec un motif).
- **Étiquettes**, **commentaires**, **actions groupées** (archiver, étiqueter, relancer l'OCR, supprimer).
- **Liens de partage** sécurisés : expiration, mot de passe facultatif, nombre de téléchargements limité, révocation.
- **Rapprochement commande ↔ expédition ↔ facture** grâce aux objets du bus.

### Recherche
- Recherche **multicritère**.
- **Langage naturel** : « factures de baraka en mars 2026 de plus de 100 000 DA ».
- **Export CSV** de la liste des documents.
- **Tolérance aux fautes** : « barka » propose « baraka ».
- **Extraits surlignés**, **palette de commandes** (Ctrl+K).

### Tableau de bord
- **Documents à valider, archivés et reçus du noyau**.
- **Dépôts par mois sur six mois** et **répartition par catégorie**.

### Paramètres
Deux sections dans l'interface : **Profil de l'entreprise** et **Numérisation et classement** (langues OCR, seuil de confiance, archivage automatique…). Les autres réglages (import automatique, alertes, conservation) sont transmis par le noyau à l'activation (`/config-schema`).

### Import automatique
- **Dossier surveillé** `_A_traiter` dans Nextcloud (pratique avec l'application mobile).
- **Boîte email (IMAP)**, avec un mot de passe chiffré (configurée depuis le noyau).
- **Bus du noyau** et **API REST**.

### Interface
- Design professionnel, **thème clair ou sombre**, en **français, arabe (de droite à gauche) et anglais**.
- **Visionneuse** intégrée : zoom, navigation entre pages, **surlignage dans le document** de l'endroit d'où vient chaque métadonnée.
- Suivi **en direct** des traitements, glisser-déposer sur toute la page, raccourcis clavier (`?`).
- Graphiques accessibles (info-bulles et vue en tableau).
- **Application installable** (PWA) sur mobile.
- Aucune ressource externe chargée et une politique de sécurité (CSP) stricte.

### Robustesse et sécurité
- **File de traitement** dans un pool de threads. Au redémarrage, les documents restés « en traitement » sont **automatiquement repris**.
- **Analyse isolée** des PDF dans un processus enfant, avec limite de mémoire et de temps : un PDF piégé ne peut pas faire tomber le serveur.
- **Antivirus ClamAV** (facultatif) à chaque dépôt.
- **Clés API jamais stockées en clair** : empreinte SHA-256 pour l'authentification, chiffrement Fernet pour les appels sortants. Les secrets IMAP sont chiffrés de la même façon.
- Connexion par **compte de la plateforme** uniquement (le champ « clé API du tenant » a été retiré) ; **limitation des tentatives** de connexion, en-tête anti-CSRF, cookies `HttpOnly` et `SameSite`, isolation stricte par entreprise (testée).
- Si Nextcloud est en panne, **aucun document n'est perdu** : l'archivage est différé.
- **Migrations Alembic** automatiques : une base v1 est mise à niveau sans perte (testé sur une copie de données réelles). La route `/api/v1/maintenance/enrich` enrichit les anciens documents sans toucher aux valeurs existantes ni aux fichiers.

---

## 4. Intégration au noyau (contrat)

| Route | Rôle |
|---|---|
| `GET /health` | Santé détaillée : OCR, PDF/A, stockage, antivirus, file de traitement |
| `POST /tenant/activate` | Enregistre l'entreprise. Clé hachée et chiffrée ; une réactivation remplace la clé. |
| `POST /tenant/deactivate` | **Purge réelle** : documents, commentaires, liens, apprentissage, fichiers. Idempotent. |
| `GET /tenant/{id}/status` | `running` ou `inactive`. Les statistiques ne sont données qu'au détenteur de la clé. |
| `GET /config-schema` | JSON Schema des paramètres de l'entreprise |
| `POST /exchange/notify` | `facture` (archivée, versions, idempotence), `commande` et `expedition` (rapprochement). Types inconnus ignorés. |

Alertes envoyées au noyau, sans donnée sensible :
- `document_a_valider`, `doublon_probable`, `facture_non_conforme` ;
- `contrat_expire_bientot`, `contrat_expire` ;
- `conservation_echue`.

L'API métier complète (plus de 50 routes sous `/api/v1`) est documentée sur **`/docs`**.

---

## 5. Tests

```sh
docker compose run --rm --no-deps --build -v "${PWD}:/src:ro" -w /src docvault sh -c 'python -m pip install --target /tmp/test-deps pytest && PYTHONPATH=/tmp/test-deps python -m pytest -p no:cacheprovider -q'
```

| Fichier | Ce qui est testé |
|---|---|
| `test_contract.py` | Conformité au contrat |
| `test_isolation.py` | Étanchéité entre entreprises |
| `test_pipeline.py` | Pipeline avec le vrai Tesseract |
| `test_extraction.py` | Règles algériennes |
| `test_classification_ocr.py` | Factures et contrats **FR / EN** bien classés, y compris scans pâles, photos de téléphone, pages couchées, couche texte parasite et erreurs d'OCR ; « Autre » en dernier recours |
| `test_features.py` | Fonctionnalités v2 : au moins 5 métadonnées sur chaque échantillon, rôles, partage, versions, export, IMAP, ClamAV simulé, langues… |
| `test_migration.py` | Migration v1 → courante sans perte (alertes déjà envoyées conservées) |
| `test_nextcloud.py` | Client WebDAV |
| `test_ui.py` | Interface |

---

## 6. Organisation du code

```
app/
  main.py config.py database.py models.py      application, configuration, base, modèle de données
  crypto.py security.py ratelimit.py           chiffrement, authentification et rôles, anti-force brute
  envelope.py i18n.py i18n_extra.py            enveloppe {status,data,error}, traductions FR/AR/EN
  migrations/                                  Alembic (0001 v1 → 0002 v2 → 0003 → 0004 alertes → 0005 simplification → 0006 corrections)
  routers/  contract.py documents.py business.py admin.py public.py ui.py
  services/
    ocr.py preprocess.py isolation.py antivirus.py           lecture et sécurité des fichiers
    classifier.py learning.py splitter.py                    classement, apprentissage, découpage
    extractor.py line_items.py enrich.py amounts.py          extraction des métadonnées
    validators.py                                            décret 05-468, loi 90-11, cohérence
    pipeline.py bus.py jobs.py scheduler.py                  traitement, bus, file, tâches périodiques
    storage.py lifecycle.py sharing.py                       archive, cycle de vie, partage
    search.py nlquery.py viewer.py analytics.py charts.py    recherche, visionneuse, analyses des documents
    exports.py notifications.py inbox.py                     export CSV, email, import
  templates/ static/                                         interface (HTML, CSS et JS sans dépendance, PWA)
scripts/  init_secrets.py demo_scenario.py submit_agent.py generate_samples.py
compose.yaml                                 services Docker de l'agent
compose.noyau.yaml                           connexion au réseau d'un Noyau externe
tests/
```

## 7. Références et limites

- **Références** : décret exécutif n° 05-468 du 10/12/2005 (facture) ; loi n° 90-11 (relations de travail) ; TVA à 19 % et 9 % (lois de finances 2025 et 2026). La conservation des pièces comptables pendant 10 ans est le défaut retenu (code de commerce) ; elle reste **réglable**.
- **NIF et article d'imposition** : contrôlés comme « recommandés », leur caractère obligatoire au titre du décret 05-468 n'ayant pas été confirmé dans le texte. Le **droit de timbre** n'est que signalé.
- **Volontairement non réalisé** :
  - assistant à base de modèle de langage (LLM) : le contrat interdit tout appel réseau non déclaré ; la recherche en langage naturel est donc locale, à base de règles ;
  - publication d'un nouveau type d'objet sur le bus : le registre impose une validation préalable par l'enseignant ;
  - signature électronique qualifiée (loi 15-04) : elle exige un certificat ; les empreintes SHA-256 assurent l'intégrité ;
  - un compte Nextcloud par entreprise : l'isolation est assurée par l'agent, avec un dossier par entreprise.
