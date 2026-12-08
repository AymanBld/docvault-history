"""
Secrets au repos.

* Les cles API des tenants ne sont JAMAIS stockees en clair :
    - `api_key_hash` (SHA-256) sert a l'authentification et a la recherche ;
    - `api_key_enc` (Fernet / AES-128-CBC + HMAC) permet a l'agent de
      re-signer ses appels sortants vers le noyau (webhook d'alertes).
* Les autres secrets d'un tenant (mot de passe IMAP...) sont chiffres de
  la meme facon.

La cle maitre vient de DOCVAULT_MASTER_KEY (ou d'un fichier genere une
fois dans DATA_DIR, voir config.py).
"""
from __future__ import annotations

import hashlib
import hmac
from functools import lru_cache

from cryptography.fernet import Fernet, InvalidToken

from .config import get_settings


@lru_cache
def _fernet() -> Fernet:
    return Fernet(get_settings().master_key.encode())


def encrypt(value: str) -> str:
    return _fernet().encrypt(value.encode("utf-8")).decode("ascii")


def decrypt(token: str | None) -> str | None:
    if not token:
        return None
    try:
        return _fernet().decrypt(token.encode("ascii")).decode("utf-8")
    except InvalidToken:
        return None


def hash_secret(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def same_hash(expected_hash: str | None, provided: str | None) -> bool:
    if not expected_hash or not provided:
        return False
    return hmac.compare_digest(expected_hash, hash_secret(provided))


def hash_password(password: str, salt: bytes | None = None) -> str:
    """PBKDF2-SHA256 (mots de passe des liens de partage)."""
    import os

    salt = salt or os.urandom(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, 200_000)
    return f"pbkdf2${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str | None) -> bool:
    if not stored:
        return True
    try:
        _, salt_hex, digest_hex = stored.split("$")
    except ValueError:
        return False
    candidate = hash_password(password, bytes.fromhex(salt_hex)).split("$")[2]
    return hmac.compare_digest(candidate, digest_hex)
