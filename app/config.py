"""
Configuration de l'agent DocVault.

Toute la configuration passe par des variables d'environnement (contrat
d'integration, section 7 : aucun secret en dur dans le code). Docker Compose
configure PostgreSQL et Nextcloud ; les tests peuvent utiliser SQLite et le stockage local.

Les secrets non fournis (cle de session, cle maitre de chiffrement) sont
generes UNE fois puis conserves dans DATA_DIR avec des droits 0600 : ils
survivent ainsi aux redemarrages sans jamais figurer dans le code.
"""
from __future__ import annotations

import logging
import os
import secrets
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

log = logging.getLogger("docvault.config")

BASE_DIR = Path(__file__).resolve().parent.parent
APP_VERSION = "2.0.0"


def _bool(name: str, default: bool) -> bool:
    value = os.getenv(name)
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "oui", "on"}


def _env(name: str, default: str = "") -> str:
    return os.getenv(name, default)


def _data_dir() -> Path:
    return Path(_env("DATA_DIR", str(BASE_DIR / "data")))


def _nextcloud_password() -> str:
    path = _env("NEXTCLOUD_PASSWORD_FILE")
    return Path(path).read_text(encoding="utf-8").strip() if path else _env("NEXTCLOUD_PASSWORD")


@dataclass(frozen=True)
class Settings:
    # --- Identite / reseau -------------------------------------------------
    agent_slug: str = "docvault"
    agent_version: str = APP_VERSION
    noyau_url: str = field(default_factory=lambda: _env("NOYAU_URL", "http://localhost:8000").rstrip("/"))
    noyau_timeout: float = field(default_factory=lambda: float(_env("NOYAU_TIMEOUT", "5")))
    public_url: str = field(default_factory=lambda: _env("PUBLIC_URL", "").rstrip("/"))  # liens de partage absolus

    # --- Persistance -------------------------------------------------------
    data_dir: Path = field(default_factory=_data_dir)
    database_url: str = field(
        default_factory=lambda: _env("DATABASE_URL", f"sqlite:///{_data_dir() / 'docvault.db'}")
    )
    staging_dir: Path = field(default_factory=lambda: Path(_env("STAGING_DIR", str(_data_dir() / "staging"))))

    # --- Stockage d'archive : Nextcloud (WebDAV) ou local -------------------
    nextcloud_url: str = field(default_factory=lambda: _env("NEXTCLOUD_URL").rstrip("/"))
    nextcloud_user: str = field(default_factory=lambda: _env("NEXTCLOUD_USER"))
    nextcloud_password: str = field(default_factory=_nextcloud_password)
    # Adresse de Nextcloud vue par le navigateur (liens "ouvrir dans Nextcloud") si differente de NEXTCLOUD_URL.
    nextcloud_public_url: str = field(default_factory=lambda: _env("NEXTCLOUD_PUBLIC_URL").rstrip("/"))
    nextcloud_root: str = field(default_factory=lambda: _env("NEXTCLOUD_ROOT", "DocVault").strip("/"))
    nextcloud_verify_tls: bool = field(default_factory=lambda: _bool("NEXTCLOUD_VERIFY_TLS", True))
    local_storage_dir: Path = field(
        default_factory=lambda: Path(_env("LOCAL_STORAGE_DIR", str(_data_dir() / "archive")))
    )

    # --- OCR ---------------------------------------------------------------
    # Francais + anglais + arabe ; l'ecriture de chaque page (latine / arabe) est detectee et seules les
    # langues utiles sont passees a Tesseract (l'arabe active sur une page latine produit des caracteres parasites).
    ocr_default_langs: str = field(default_factory=lambda: _env("OCR_LANGS", "fra+eng+ara"))
    # psm 4 : colonne unique de taille variable -> conserve les lignes des tableaux (factures, bons).
    ocr_psm: int = field(default_factory=lambda: int(_env("OCR_PSM", "4")))
    ocr_dpi: int = field(default_factory=lambda: int(_env("OCR_DPI", "300")))
    ocr_max_pages: int = field(default_factory=lambda: int(_env("OCR_MAX_PAGES", "30")))
    # Une page dont la couche texte contient moins de N caracteres est consideree numerisee.
    ocr_min_native_chars: int = field(default_factory=lambda: int(_env("OCR_MIN_NATIVE_CHARS", "40")))
    # En dessous de cette confiance, un second mode de segmentation est essaye et le meilleur est garde.
    ocr_retry_below: float = field(default_factory=lambda: float(_env("OCR_RETRY_BELOW", "70")))
    ocr_preprocess: bool = field(default_factory=lambda: _bool("OCR_PREPROCESS", True))
    # Duree maximale d'une passe Tesseract (secondes) : une page tres bruitee ne bloque jamais la file.
    ocr_pass_timeout: int = field(default_factory=lambda: int(_env("OCR_PASS_TIMEOUT", "60")))
    tesseract_cmd: str = field(default_factory=lambda: _env("TESSERACT_CMD"))
    # OCRmyPDF (facultatif) : produit des PDF/A cherchables pour l'archivage longue duree.
    use_ocrmypdf: bool = field(default_factory=lambda: _bool("USE_OCRMYPDF", True))

    # --- Execution des traitements ----------------------------------------
    process_inline: bool = field(default_factory=lambda: _bool("PROCESS_INLINE", False))
    workers: int = field(default_factory=lambda: int(_env("OCR_WORKERS", "2")))
    parser_isolation: bool = field(default_factory=lambda: _bool("PARSER_ISOLATION", True))
    parser_timeout: int = field(default_factory=lambda: int(_env("PARSER_TIMEOUT", "300")))
    parser_memory_mb: int = field(default_factory=lambda: int(_env("PARSER_MEMORY_MB", "3072")))
    scheduler_enabled: bool = field(default_factory=lambda: _bool("SCHEDULER_ENABLED", True))
    scheduler_interval: int = field(default_factory=lambda: int(_env("SCHEDULER_INTERVAL", "600")))

    # --- Antivirus ClamAV (facultatif) -----------------------------------
    clamav_host: str = field(default_factory=lambda: _env("CLAMAV_HOST"))
    clamav_port: int = field(default_factory=lambda: int(_env("CLAMAV_PORT", "3310")))
    clamav_required: bool = field(default_factory=lambda: _bool("CLAMAV_REQUIRED", False))

    # --- Notifications e-mail (facultatif) --------------------------------
    smtp_host: str = field(default_factory=lambda: _env("SMTP_HOST"))
    smtp_port: int = field(default_factory=lambda: int(_env("SMTP_PORT", "587")))
    smtp_user: str = field(default_factory=lambda: _env("SMTP_USER"))
    smtp_password: str = field(default_factory=lambda: _env("SMTP_PASSWORD"))
    smtp_from: str = field(default_factory=lambda: _env("SMTP_FROM", "docvault@localhost"))
    smtp_tls: bool = field(default_factory=lambda: _bool("SMTP_TLS", True))

    # --- Securite ----------------------------------------------------------
    max_upload_mb: int = field(default_factory=lambda: int(_env("MAX_UPLOAD_MB", "25")))
    session_secret: str = field(default_factory=lambda: _env("SESSION_SECRET"))
    session_https_only: bool = field(default_factory=lambda: _bool("SESSION_HTTPS_ONLY", False))
    master_key: str = field(default_factory=lambda: _env("DOCVAULT_MASTER_KEY"))
    admin_token: str = field(default_factory=lambda: _env("DOCVAULT_ADMIN_TOKEN"))
    login_max_attempts: int = field(default_factory=lambda: int(_env("LOGIN_MAX_ATTEMPTS", "5")))
    login_window_seconds: int = field(default_factory=lambda: int(_env("LOGIN_WINDOW_SECONDS", "60")))
    send_events: bool = field(default_factory=lambda: _bool("SEND_EVENTS", True))

    @property
    def use_nextcloud(self) -> bool:
        return bool(self.nextcloud_url and self.nextcloud_user and self.nextcloud_password)

    @property
    def use_smtp(self) -> bool:
        return bool(self.smtp_host)

    @property
    def max_upload_bytes(self) -> int:
        return self.max_upload_mb * 1024 * 1024


def _persistent_secret(settings: Settings, attr: str, filename: str, factory) -> None:
    """Charge (ou cree une fois) un secret dans DATA_DIR si la variable d'environnement est absente."""
    if getattr(settings, attr):
        return
    path = settings.data_dir / filename
    if path.exists():
        value = path.read_text(encoding="utf-8").strip()
    else:
        value = factory()
        path.write_text(value, encoding="utf-8")
        try:
            path.chmod(0o600)
        except OSError:  # systemes de fichiers sans droits POSIX (ex. /mnt/c)
            pass
        log.warning("%s absent : secret genere et conserve dans %s", attr.upper(), path)
    object.__setattr__(settings, attr, value)


@lru_cache
def get_settings() -> Settings:
    settings = Settings()
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    settings.staging_dir.mkdir(parents=True, exist_ok=True)

    def _fernet_key() -> str:
        from cryptography.fernet import Fernet

        return Fernet.generate_key().decode()

    _persistent_secret(settings, "session_secret", "session.key", lambda: secrets.token_urlsafe(48))
    _persistent_secret(settings, "master_key", "master.key", _fernet_key)

    if settings.database_url.startswith("sqlite:///"):
        Path(settings.database_url.removeprefix("sqlite:///")).parent.mkdir(parents=True, exist_ok=True)
    if not settings.use_nextcloud:
        settings.local_storage_dir.mkdir(parents=True, exist_ok=True)
    return settings
