import re
import sqlite3
from contextlib import closing, contextmanager
from pathlib import Path


class SourceReadError(Exception):
    pass


@contextmanager
def open_readonly(path: Path, key_file: Path | None):
    uri = path.resolve().as_uri() + "?mode=ro"
    driver = sqlite3
    key = None
    try:
        if key_file is not None:
            from sqlcipher3 import dbapi2 as sqlcipher

            driver = sqlcipher
            key = key_file.read_text(encoding="ascii").strip()
            if not re.fullmatch(r"[0-9a-fA-F]{64}(?:[0-9a-fA-F]{32})?", key):
                raise SourceReadError("SQLCipher 密钥文件格式错误")
        with closing(driver.connect(uri, uri=True, timeout=2)) as db:
            if key:
                if not db.execute("PRAGMA cipher_version").fetchone():
                    raise SourceReadError("SQLCipher 不可用")
                db.execute(f"""PRAGMA key = "x'{key}'" """)
                db.execute("PRAGMA cipher_compatibility = 4")
            db.execute("PRAGMA query_only = ON")
            db.execute("PRAGMA busy_timeout = 2000")
            db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            yield db
    except (driver.Error, OSError, ImportError, UnicodeError) as exc:
        raise SourceReadError("无法以只读模式访问数据源") from exc
