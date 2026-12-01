import gzip
import shutil
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

from sqlalchemy.engine import make_url

from app.db.session import now


def backup(settings):
    url = make_url(settings.database_url)
    if url.get_backend_name() != "sqlite" or url.database in (None, ":memory:"):
        return None
    source = Path(url.database).resolve()
    root = settings.backup_dir
    root.mkdir(parents=True, exist_ok=True)
    target = root / f"noticer_{now():%Y%m%d}.db.gz"
    with tempfile.TemporaryDirectory(dir=root) as temp:
        database = Path(temp) / "snapshot.db"
        compressed = Path(temp) / "snapshot.db.gz"
        with closing(sqlite3.connect(source.as_uri() + "?mode=ro", uri=True, timeout=5)) as src:
            with closing(sqlite3.connect(database)) as dst:
                src.backup(dst, pages=200, sleep=0.05)
                if dst.execute("PRAGMA integrity_check").fetchone() != ("ok",):
                    raise RuntimeError("SQLite 备份完整性校验失败")
        with database.open("rb") as src, gzip.open(compressed, "wb") as dst:
            shutil.copyfileobj(src, dst)
        compressed.replace(target)
    for old in sorted(root.glob("noticer_*.db.gz"), reverse=True)[settings.backup_keep_days :]:
        old.unlink()
    return target
