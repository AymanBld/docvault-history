"""Stockage Nextcloud (WebDAV) teste contre un faux serveur WebDAV en memoire."""
from __future__ import annotations

import httpx
import pytest

from app.config import Settings
from app.services.storage import NextcloudStorage, StorageError


class FakeWebDAV:
    """Implemente le sous-ensemble WebDAV utilise par l'agent (MKCOL, PUT, GET, DELETE, PROPFIND)."""

    PREFIX = "/remote.php/dav/files/docvault"

    def __init__(self):
        self.dirs = {""}
        self.files: dict[str, bytes] = {}
        self.calls: list[tuple[str, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["authorization"].startswith("Basic ")
        path = httpx.URL(str(request.url)).path
        assert path.startswith(self.PREFIX)
        rel = path[len(self.PREFIX):].strip("/")
        parent = rel.rpartition("/")[0]
        self.calls.append((request.method, rel))
        if request.method == "MKCOL":
            if rel in self.dirs:
                return httpx.Response(405)
            if parent not in self.dirs:
                return httpx.Response(409)
            self.dirs.add(rel)
            return httpx.Response(201)
        if request.method == "PUT":
            if parent not in self.dirs:
                return httpx.Response(409)
            self.files[rel] = request.content
            return httpx.Response(201)
        if request.method == "GET":
            return httpx.Response(200, content=self.files[rel]) if rel in self.files else httpx.Response(404)
        if request.method == "PROPFIND":
            return httpx.Response(207) if (rel in self.files or rel in self.dirs) else httpx.Response(404)
        if request.method == "DELETE":
            if rel not in self.files and rel not in self.dirs:
                return httpx.Response(404)
            self.files = {k: v for k, v in self.files.items() if not (k == rel or k.startswith(rel + "/"))}
            self.dirs = {d for d in self.dirs if not (d == rel or d.startswith(rel + "/"))}
            return httpx.Response(204)
        return httpx.Response(405)


@pytest.fixture
def webdav():
    return FakeWebDAV()


@pytest.fixture
def storage(webdav):
    settings = Settings(nextcloud_url="http://nextcloud", nextcloud_user="docvault",
                        nextcloud_password="app-password", nextcloud_root="DocVault")
    return NextcloudStorage(settings, transport=httpx.MockTransport(webdav))


def test_put_creates_folder_tree_and_get_roundtrip(storage, webdav):
    storage.put("tenant-1/Factures/2026/03/DCV-2026-000001_f.pdf", b"%PDF-data", "application/pdf")
    assert "DocVault/tenant-1/Factures/2026/03" in webdav.dirs
    assert storage.get("tenant-1/Factures/2026/03/DCV-2026-000001_f.pdf") == b"%PDF-data"
    assert storage.exists("tenant-1/Factures/2026/03/DCV-2026-000001_f.pdf")
    # Les dossiers deja crees ne sont pas recrees
    mkcols = [c for c in webdav.calls if c[0] == "MKCOL"]
    storage.put("tenant-1/Factures/2026/03/autre.pdf", b"x")
    assert [c for c in webdav.calls if c[0] == "MKCOL"] == mkcols


def test_delete_tree_purges_only_the_tenant(storage, webdav):
    storage.put("tenant-1/Contrats/2026/01/a.pdf", b"a")
    storage.put("tenant-2/Contrats/2026/01/b.pdf", b"b")
    storage.delete_tree("tenant-1")
    assert not storage.exists("tenant-1/Contrats/2026/01/a.pdf")
    assert storage.get("tenant-2/Contrats/2026/01/b.pdf") == b"b"
    storage.put("tenant-1/Contrats/2026/01/c.pdf", b"c")  # recreation apres purge
    assert storage.get("tenant-1/Contrats/2026/01/c.pdf") == b"c"


def test_missing_file_and_path_traversal(storage):
    with pytest.raises(StorageError):
        storage.get("tenant-1/absent.pdf")
    with pytest.raises(StorageError):
        storage.put("tenant-1/../tenant-2/x.pdf", b"x")


def test_ping(storage):
    ok, detail = storage.ping()
    assert ok and "Nextcloud" in detail


def test_unreachable_nextcloud_raises_storage_error():
    def boom(request):
        raise httpx.ConnectError("refused")

    settings = Settings(nextcloud_url="http://nextcloud", nextcloud_user="u", nextcloud_password="p")
    s = NextcloudStorage(settings, transport=httpx.MockTransport(boom))
    with pytest.raises(StorageError):
        s.put("t/x.pdf", b"x")
    assert s.ping()[0] is False
