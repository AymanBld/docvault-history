"""
Stockage d'archive (WBS 4).

Deux implementations interchangeables d'une meme interface :
  * NextcloudStorage : API WebDAV de Nextcloud
      base : {NEXTCLOUD_URL}/remote.php/dav/files/{utilisateur}/
      MKCOL (creer un dossier), PUT (deposer), GET (lire), DELETE, MOVE,
      PROPFIND (tester l'existence) ; authentification Basic avec un
      "mot de passe d'application" Nextcloud (variables d'environnement) ;
  * LocalStorage : repli sur disque si Nextcloud n'est pas configure
    (developpement, tests).

Isolation : chaque tenant dispose de son propre dossier racine
    {NEXTCLOUD_ROOT}/{tenant_id}/{Categorie}/{AAAA}/{MM}/{reference}_{fichier}
et aucun chemin ne peut sortir de ce dossier (controle anti "..").
"""
from __future__ import annotations

import logging
import shutil
from abc import ABC, abstractmethod
from pathlib import Path, PurePosixPath
from urllib.parse import quote

import httpx

from ..config import Settings, get_settings

log = logging.getLogger("docvault.storage")


class StorageError(Exception):
    pass


def _check_relative(path: str) -> str:
    p = PurePosixPath(path.strip("/"))
    if not p.parts or any(part in ("..", ".", "") for part in p.parts):
        raise StorageError("Chemin de stockage invalide")
    return str(p)


def tenant_prefix(tenant_id: str) -> str:
    return _check_relative(tenant_id)


class Storage(ABC):
    name: str = "abstract"

    @abstractmethod
    def put(self, path: str, content: bytes, content_type: str = "application/octet-stream") -> None: ...

    @abstractmethod
    def get(self, path: str) -> bytes: ...

    @abstractmethod
    def exists(self, path: str) -> bool: ...

    @abstractmethod
    def delete(self, path: str) -> None: ...

    @abstractmethod
    def delete_tree(self, prefix: str) -> None: ...

    @abstractmethod
    def ping(self) -> tuple[bool, str]: ...

    @abstractmethod
    def list_files(self, prefix: str) -> list[str]:
        """Noms des fichiers directement contenus dans le dossier `prefix` (cree s'il n'existe pas)."""

    def public_location(self, path: str) -> str:
        return path


class LocalStorage(Storage):
    name = "local"

    def __init__(self, root: Path):
        self.root = root.resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _abs(self, path: str) -> Path:
        target = (self.root / _check_relative(path)).resolve()
        if self.root not in target.parents and target != self.root:
            raise StorageError("Chemin hors de la zone d'archive")
        return target

    def put(self, path: str, content: bytes, content_type: str = "application/octet-stream") -> None:
        target = self._abs(path)
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_suffix(target.suffix + ".part")
        tmp.write_bytes(content)
        tmp.replace(target)  # ecriture atomique

    def get(self, path: str) -> bytes:
        target = self._abs(path)
        if not target.is_file():
            raise StorageError("Fichier introuvable dans l'archive")
        return target.read_bytes()

    def exists(self, path: str) -> bool:
        return self._abs(path).exists()

    def delete(self, path: str) -> None:
        target = self._abs(path)
        if target.is_file():
            target.unlink()

    def delete_tree(self, prefix: str) -> None:
        target = self._abs(prefix)
        if target.is_dir():
            shutil.rmtree(target)

    def ping(self) -> tuple[bool, str]:
        return self.root.is_dir(), f"stockage local ({self.root})"

    def list_files(self, prefix: str) -> list[str]:
        folder = self._abs(prefix)
        folder.mkdir(parents=True, exist_ok=True)
        return sorted(p.name for p in folder.iterdir() if p.is_file() and not p.name.endswith(".part"))


class NextcloudStorage(Storage):
    name = "nextcloud"

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.root = settings.nextcloud_root
        self.base = f"{settings.nextcloud_url}/remote.php/dav/files/{quote(settings.nextcloud_user)}"
        self.web_base = settings.nextcloud_public_url or settings.nextcloud_url
        self.client = httpx.Client(
            auth=(settings.nextcloud_user, settings.nextcloud_password),
            timeout=httpx.Timeout(60.0, connect=10.0),
            verify=settings.nextcloud_verify_tls,
            transport=transport,
            headers={"OCS-APIRequest": "true"},
        )
        self._known_dirs: set[str] = set()

    # -- utilitaires -------------------------------------------------------
    def _full(self, path: str) -> str:
        return f"{self.root}/{_check_relative(path)}" if self.root else _check_relative(path)

    def _url(self, full_path: str) -> str:
        return f"{self.base}/{quote(full_path)}"

    def _request(self, method: str, url: str, **kwargs) -> httpx.Response:
        """Toute erreur reseau devient une StorageError (jamais d'exception httpx non geree)."""
        try:
            return self.client.request(method, url, **kwargs)
        except httpx.HTTPError as exc:
            raise StorageError(f"Nextcloud injoignable : {exc.__class__.__name__}") from exc

    def _raise(self, response: httpx.Response, action: str) -> None:
        if response.status_code >= 400:
            raise StorageError(f"Nextcloud : echec {action} (HTTP {response.status_code})")

    def _ensure_dirs(self, full_dir: str) -> None:
        current = ""
        for part in PurePosixPath(full_dir).parts:
            current = f"{current}/{part}" if current else part
            if current in self._known_dirs:
                continue
            response = self._request("MKCOL", self._url(current))
            # 201 = cree, 405 = existe deja
            if response.status_code not in (201, 405):
                self._raise(response, f"creation du dossier {current}")
            self._known_dirs.add(current)

    # -- interface ---------------------------------------------------------
    def put(self, path: str, content: bytes, content_type: str = "application/octet-stream") -> None:
        full = self._full(path)
        self._ensure_dirs(str(PurePosixPath(full).parent))
        response = self._request("PUT", self._url(full), content=content, headers={"Content-Type": content_type})
        self._raise(response, "du depot")

    def get(self, path: str) -> bytes:
        response = self._request("GET", self._url(self._full(path)))
        if response.status_code == 404:
            raise StorageError("Fichier introuvable dans Nextcloud")
        self._raise(response, "de la lecture")
        return response.content

    def exists(self, path: str) -> bool:
        response = self._request("PROPFIND", self._url(self._full(path)), headers={"Depth": "0"})
        return response.status_code in (200, 207)

    def delete(self, path: str) -> None:
        response = self._request("DELETE", self._url(self._full(path)))
        if response.status_code not in (204, 200, 404):
            self._raise(response, "de la suppression")

    def delete_tree(self, prefix: str) -> None:
        full = self._full(prefix)
        response = self._request("DELETE", self._url(full))
        if response.status_code not in (204, 200, 404):
            self._raise(response, "de la purge")
        self._known_dirs = {d for d in self._known_dirs if not (d == full or d.startswith(full + "/"))}

    def ping(self) -> tuple[bool, str]:
        try:
            response = self.client.request("PROPFIND", self.base + "/", headers={"Depth": "0"})
        except httpx.HTTPError as exc:
            return False, f"Nextcloud injoignable ({exc.__class__.__name__})"
        if response.status_code in (200, 207):
            return True, f"Nextcloud WebDAV ({self.web_base})"
        return False, f"Nextcloud a repondu HTTP {response.status_code}"

    def public_location(self, path: str) -> str:
        return f"{self.web_base}/apps/files/?dir=/{quote(str(PurePosixPath(self._full(path)).parent))}"

    def list_files(self, prefix: str) -> list[str]:
        import xml.etree.ElementTree as ET
        from urllib.parse import unquote

        full = self._full(prefix)
        self._ensure_dirs(full)
        response = self._request("PROPFIND", self._url(full) + "/", headers={"Depth": "1"})
        if response.status_code == 404:
            return []
        self._raise(response, "de la lecture du dossier")
        names = []
        ns = {"d": "DAV:"}
        try:
            tree = ET.fromstring(response.content)
        except ET.ParseError:
            return []
        for item in tree.findall("d:response", ns):
            href = unquote(item.findtext("d:href", default="", namespaces=ns)).rstrip("/")
            is_dir = item.find(".//d:resourcetype/d:collection", ns) is not None
            name = href.rsplit("/", 1)[-1]
            if not is_dir and name and not href.endswith(full):
                names.append(name)
        return sorted(names)


_storage: Storage | None = None


def get_storage() -> Storage:
    global _storage
    if _storage is None:
        settings = get_settings()
        _storage = NextcloudStorage(settings) if settings.use_nextcloud else LocalStorage(settings.local_storage_dir)
        log.info("Stockage d'archive : %s", _storage.name)
    return _storage


def set_storage(storage: Storage | None) -> None:
    """Injection (tests)."""
    global _storage
    _storage = storage
