"""
Parametres qu'une entreprise peut renseigner (exposes en JSON Schema par /config-schema).

Les champs `secret: true` (mot de passe IMAP) ne sont jamais renvoyes : ils
sont chiffres dans `Tenant.secrets_enc` (voir crypto.py).
"""
from __future__ import annotations

import re
from unicodedata import decimal

from ..envelope import AgentError

GROUPS = [
    ("profil", "Profil de l'entreprise"),
    ("traitement", "Numerisation et classement"),
    ("alertes", "Alertes et notifications"),
    ("conservation", "Conservation legale"),
    ("import", "Import automatique"),
]
# Seuls ces groupes sont modifiables depuis la page Parametres ; les autres restent reglables par le noyau
# (configuration transmise a /tenant/activate) et gardent sinon leur valeur par defaut.
UI_GROUPS = [g for g in GROUPS if g[0] in ("profil", "traitement")]

NIF_DIGIT = r"[\d٠-٩۰-۹]"
NIF_GROUPED_DIGIT = rf"[\s‐‑–—-]*{NIF_DIGIT}"
NIF_PATTERN = rf"^\s*(?:{NIF_DIGIT}(?:{NIF_GROUPED_DIGIT}){{14}}(?:(?:{NIF_GROUPED_DIGIT}){{5}})?)?\s*$"
NIF_FORMAT_ERROR = "Saisissez un NIF de 15 ou 20 chiffres, ou laissez le champ vide."

CONFIG_SCHEMA: dict = {
    "type": "object",
    "title": "Parametres DocVault",
    "properties": {
        "raison_sociale": {"type": "string", "group": "profil", "default": "", "maxLength": 120,
                           "description": "Raison sociale de votre entreprise (distingue les factures d'achat et de vente)"},
        "nif_entreprise": {"type": "string", "group": "profil", "default": "", "pattern": NIF_PATTERN,
                           "description": "NIF de votre entreprise (15 ou 20 chiffres, facultatif)"},
        "langues_ocr": {"type": "string", "group": "traitement", "default": "fra+eng+ara",
                        "pattern": r"^[a-z_]{3,8}(\+[a-z_]{3,8}){0,3}$",
                        "description": "Langues Tesseract separees par '+' (fra = francais, ara = arabe, eng = anglais)"},
        "seuil_confiance": {"type": "number", "group": "traitement", "default": 0.6, "minimum": 0, "maximum": 1,
                            "description": "Confiance minimale de classification pour un archivage automatique (0 a 1)"},
        "archivage_automatique": {"type": "boolean", "group": "traitement", "default": False,
                                  "description": "Archiver sans validation humaine quand la confiance est suffisante"},
        "workflow_approbation": {"type": "boolean", "group": "traitement", "default": False,
                                 "description": "Soumettre les factures d'achat a un circuit d'approbation avant paiement"},
        "alertes_actives": {"type": "boolean", "group": "alertes", "default": True,
                            "description": "Envoyer les alertes au tableau de bord du noyau"},
        "delai_alerte_contrat_jours": {"type": "integer", "group": "alertes", "default": 30, "minimum": 1, "maximum": 365,
                                       "description": "Alerter quand un contrat expire dans moins de N jours"},
        "emails_notification": {"type": "string", "group": "alertes", "default": "", "maxLength": 300,
                                "description": "Adresses e-mail recevant le resume quotidien (separees par des virgules)"},
        "conservation_ans": {"type": "integer", "group": "conservation", "default": 10, "minimum": 1, "maximum": 50,
                             "description": "Duree de conservation des pieces comptables, contrats et bulletins de paie (annees)"},
        "conservation_autres_ans": {"type": "integer", "group": "conservation", "default": 5, "minimum": 1, "maximum": 50,
                                    "description": "Duree de conservation des autres documents (annees)"},
        "duree_max_partage_jours": {"type": "integer", "group": "conservation", "default": 30, "minimum": 1, "maximum": 365,
                                    "description": "Duree maximale de validite d'un lien de partage"},
        "dossier_surveille": {"type": "boolean", "group": "import", "default": False,
                              "description": "Importer automatiquement les fichiers deposes dans le dossier « _A_traiter »"},
        "imap_actif": {"type": "boolean", "group": "import", "default": False,
                       "description": "Importer les pieces jointes recues sur une boite e-mail (IMAP)"},
        "imap_hote": {"type": "string", "group": "import", "default": "", "maxLength": 120,
                      "description": "Serveur IMAP (ex. imap.entreprise.dz)"},
        "imap_port": {"type": "integer", "group": "import", "default": 993, "minimum": 1, "maximum": 65535,
                      "description": "Port IMAP (993 = SSL)"},
        "imap_utilisateur": {"type": "string", "group": "import", "default": "", "maxLength": 120,
                             "description": "Identifiant de la boite e-mail"},
        "imap_dossier": {"type": "string", "group": "import", "default": "INBOX", "maxLength": 60,
                         "description": "Dossier a surveiller"},
        "imap_mot_de_passe": {"type": "string", "group": "import", "default": "", "secret": True, "maxLength": 200,
                              "description": "Mot de passe (stocke chiffre, jamais affiche)"},
    },
    "additionalProperties": False,
}

SECRET_KEYS = {k for k, v in CONFIG_SCHEMA["properties"].items() if v.get("secret")}
DEFAULTS = {key: spec["default"] for key, spec in CONFIG_SCHEMA["properties"].items() if key not in SECRET_KEYS}
EMAIL_RE = re.compile(r"^[\w.+-]+@[\w-]+(\.[\w-]+)+$")


def validate_config(raw: dict | None, base: dict | None = None) -> dict:
    """Valide et complete une configuration ; les cles inconnues sont ignorees (robustesse)."""
    config = {**DEFAULTS, **{k: v for k, v in (base or {}).items() if k in DEFAULTS}}
    for key, value in (raw or {}).items():
        spec = CONFIG_SCHEMA["properties"].get(key)
        if spec is None or key in SECRET_KEYS:
            continue
        kind = spec["type"]
        try:
            if kind == "boolean":
                if isinstance(value, str):
                    value = value.strip().lower() in {"1", "true", "oui", "on", "yes"}
                value = bool(value)
            elif kind == "integer":
                value = int(value)
            elif kind == "number":
                value = float(value)
            else:
                value = str(value).strip()
        except (TypeError, ValueError):
            raise AgentError(f"Parametre '{key}' invalide", 422)
        if ("minimum" in spec and value < spec["minimum"]) or ("maximum" in spec and value > spec["maximum"]):
            raise AgentError(f"Parametre '{key}' hors limites", 422)
        if kind == "string" and len(value) > spec.get("maxLength", 500):
            raise AgentError(f"Parametre '{key}' trop long", 422)
        if "pattern" in spec and not re.match(spec["pattern"], value):
            if key == "nif_entreprise":
                raise AgentError(NIF_FORMAT_ERROR, 422)
            raise AgentError(f"Parametre '{key}' mal forme", 422)
        if key == "nif_entreprise":
            value = "".join(str(decimal(char)) for char in value if char.isdecimal())
        if key == "emails_notification" and value:
            emails = [e.strip() for e in value.split(",") if e.strip()]
            if not all(EMAIL_RE.match(e) for e in emails):
                raise AgentError("Adresse e-mail de notification invalide", 422)
            value = ", ".join(emails)
        config[key] = value
    return config


def public_schema() -> dict:
    """Schema expose au noyau (sans les champs internes `group` / `secret`)."""
    props = {}
    for key, spec in CONFIG_SCHEMA["properties"].items():
        props[key] = {k: v for k, v in spec.items() if k not in {"group", "secret"}}
        if spec.get("secret"):
            props[key]["writeOnly"] = True
    return {**CONFIG_SCHEMA, "properties": props}


UI_KEYS = {key for key, spec in CONFIG_SCHEMA["properties"].items() if spec["group"] in {g[0] for g in UI_GROUPS}}
