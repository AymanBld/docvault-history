"""
Transfere l'archive locale de DocVault vers Nextcloud (a lancer une fois, en passant du stockage local a Nextcloud).

    NEXTCLOUD_URL=... NEXTCLOUD_USER=... NEXTCLOUD_PASSWORD=... \
    DATABASE_URL=sqlite:///.../agent.db python scripts/migrate_to_nextcloud.py /chemin/vers/archive

Chaque fichier est copie avec le meme chemin relatif (meme arborescence par entreprise), puis relu et compare
octet par octet. Les fichiers locaux ne sont pas supprimes. Les documents archives sont ensuite marques
comme stockes dans Nextcloud. Relancer le script est sans risque : les fichiers deja presents sont verifies.
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from sqlalchemy import update  # noqa: E402

from app.config import get_settings  # noqa: E402
from app.database import SessionLocal, init_db  # noqa: E402
from app.models import Document  # noqa: E402
from app.services.storage import NextcloudStorage  # noqa: E402


def main(archive_dir: str) -> int:
    settings = get_settings()
    if not settings.use_nextcloud:
        print("NEXTCLOUD_URL, NEXTCLOUD_USER et NEXTCLOUD_PASSWORD doivent etre definis.")
        return 2
    root = Path(archive_dir)
    remote = NextcloudStorage(settings)
    ok, detail = remote.ping()
    if not ok:
        print("Nextcloud injoignable :", detail)
        return 1

    files = sorted(p for p in root.rglob("*") if p.is_file() and not p.name.endswith(".part"))
    copied = verified = 0
    for path in files:
        relative = path.relative_to(root).as_posix()
        content = path.read_bytes()
        if remote.exists(relative) and remote.get(relative) == content:
            verified += 1
            continue
        remote.put(relative, content)
        if remote.get(relative) != content:
            print("ECHEC de verification :", relative)
            return 1
        copied += 1

    init_db()
    with SessionLocal() as db:
        result = db.execute(update(Document).where(Document.storage_path.is_not(None)).values(storage_backend="nextcloud"))
        db.commit()
        moved = result.rowcount
    print(f"{len(files)} fichier(s) : {copied} copie(s), {verified} deja present(s) ; {moved} document(s) rattache(s) a Nextcloud.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1] if len(sys.argv) > 1 else str(get_settings().local_storage_dir)))
