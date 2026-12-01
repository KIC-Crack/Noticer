"""Validate supplied SQLCipher credentials against authorized, read-only databases."""

import argparse
import json
import os
import re
import sqlite3
import tempfile
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from threading import RLock

PROFILES = {"A": "SHA256", "B": "SHA512"}
SQLITE_HEADER = b"SQLite format 3\x00"


class SourceReadError(Exception):
    pass


class SourceNotReady(SourceReadError):
    pass


def profile_order(override):
    if not override:
        return ("A", "B")
    name = str(override).upper().replace("-", "")
    name = next((key for key, digest in PROFILES.items() if name == digest), name)
    if name not in PROFILES:
        raise SourceReadError("WECHAT_SQLCIPHER_PROFILE 需为 A/SHA256 或 B/SHA512")
    return (name,)


def valid_key(key):
    return isinstance(key, str) and re.fullmatch(
        r"[0-9a-fA-F]{64}(?:[0-9a-fA-F]{32})?", key
    )


def read_supplied_keys(path):
    try:
        raw = path.read_text(encoding="ascii").strip() if path else ""
        data = json.loads(raw) if raw.startswith("{") else {"raw_key": raw}
        return data if isinstance(data, dict) else {}
    except (OSError, UnicodeError, ValueError):
        return {}


@contextmanager
def connect(path, key=None, profile="B"):
    uri = path.resolve().as_uri() + "?mode=ro"
    driver = sqlite3
    try:
        if key is not None:
            from sqlcipher3 import dbapi2 as sqlcipher

            driver = sqlcipher
            if not valid_key(key):
                raise SourceReadError("SQLCipher 密钥文件格式错误")
        with closing(driver.connect(uri, uri=True, timeout=2)) as db:
            if key:
                if not db.execute("PRAGMA cipher_version").fetchone():
                    raise SourceReadError("SQLCipher 不可用")
                digest = PROFILES[profile]
                db.execute(f"""PRAGMA key = "x'{key}'" """)
                db.execute("PRAGMA cipher_compatibility = 4")
                db.execute("PRAGMA cipher_page_size = 4096")
                db.execute("PRAGMA kdf_iter = 256000")
                db.execute(f"PRAGMA cipher_hmac_algorithm = HMAC_{digest}")
                db.execute(f"PRAGMA cipher_kdf_algorithm = PBKDF2_HMAC_{digest}")
            db.execute("PRAGMA query_only = ON")
            db.execute("PRAGMA trusted_schema = OFF")
            db.execute("PRAGMA busy_timeout = 2000")
            db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            yield db
    except (driver.Error, OSError, ImportError, UnicodeError) as exc:
        raise SourceReadError("无法以只读模式访问数据源") from exc


@contextmanager
def open_readonly(path: Path, key_file: Path | None):
    """The original export driver uses the SQLCipher 4 default profile."""
    key = read_supplied_keys(key_file).get("raw_key") if key_file is not None else None
    if key_file is not None and not valid_key(key):
        raise SourceReadError("SQLCipher 密钥文件格式错误")
    with connect(path, key) as db:
        yield db


class KeyManager:
    def __init__(self, key_file=None, cache_file=None, profile=None, force=False):
        self.key_file = key_file
        self.cache_file = cache_file
        self.profiles = profile_order(profile)
        self.force = force
        self.lock = RLock()
        self.cache = self.read_cache()

    def read_cache(self):
        if self.cache_file is None:
            return {}
        try:
            if os.name != "nt" and self.cache_file.stat().st_mode & 0o077:
                return {}
            data = json.loads(self.cache_file.read_text(encoding="utf-8"))
            accounts = data.get("accounts", {})
            return {
                name: entries
                for name, entries in accounts.items()
                if isinstance(entries, dict)
            }
        except (OSError, ValueError, AttributeError):
            return {}

    def record(self, account, relative, key, profile):
        entry = {"raw_key": key, "profile": profile}
        if self.cache.setdefault(account, {}).get(relative) == entry:
            return
        self.cache[account][relative] = entry
        if self.cache_file is None:
            return
        folder = self.cache_file.parent
        folder.mkdir(mode=0o700, parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w", encoding="utf-8", dir=folder, delete=False
        ) as cache:
            temporary = Path(cache.name)
        try:
            temporary.write_text(json.dumps({"accounts": self.cache}), encoding="utf-8")
            temporary.chmod(0o600)
            temporary.replace(self.cache_file)
        finally:
            temporary.unlink(missing_ok=True)

    def candidates(self, account, relative):
        supplied = read_supplied_keys(self.key_file)
        keys = supplied.get("keys")
        explicit = keys.get(relative) if isinstance(keys, dict) else None
        explicit = explicit or supplied.get("raw_key")
        account_cache = self.cache.get(account, {})
        entry = account_cache.get(relative) if isinstance(account_cache, dict) else None
        cached_key = entry.get("raw_key") if isinstance(entry, dict) else None
        cached_profile = entry.get("profile") if isinstance(entry, dict) else None
        order = self.profiles
        if cached_profile in order and not self.force:
            order = (
                cached_profile,
                *[profile for profile in order if profile != cached_profile],
            )
        candidates = [(explicit, profile) for profile in order if valid_key(explicit)]
        if cached_key != explicit and valid_key(cached_key) and not self.force:
            candidates.extend((cached_key, profile) for profile in order)
        return candidates

    @contextmanager
    def open(self, path, storage):
        try:
            with path.open("rb") as file:
                header = file.read(len(SQLITE_HEADER))
        except OSError as exc:
            raise SourceReadError("数据库文件不可读") from exc
        if header == SQLITE_HEADER:
            with connect(path) as db:
                yield db
            return

        relative = path.relative_to(storage).as_posix()
        account = str(storage.parent.resolve())
        with self.lock:
            candidates = self.candidates(account, relative)
        for key, profile in candidates:
            with ExitStack() as stack:
                try:
                    db = stack.enter_context(connect(path, key, profile))
                except SourceReadError:
                    continue
                with self.lock:
                    self.record(account, relative, key, profile)
                yield db
                return
        raise SourceReadError("无法验证授权数据库密钥或 SQLCipher 4 配置")


def configured_path(variable, default=None):
    value = os.getenv(variable)
    return Path(value).expanduser().resolve() if value else default


def default_root():
    return configured_path(
        "WECHAT_DATA_ROOT",
        configured_path("WECHAT_HOME", Path.home()) / "xwechat_files",
    )


def configured_manager(force=False):
    state = configured_path("BRIDGE_STATE_DIR", Path("bridge_state"))
    return KeyManager(
        configured_path("WECHAT_SQLCIPHER_KEY_FILE"),
        state / "key_cache.json",
        os.getenv("WECHAT_SQLCIPHER_PROFILE"),
        force=force,
    )


def main():
    from bridge.wcdb_reader import database_files, discover_storage

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_mutually_exclusive_group(required=True)
    commands.add_argument("--verify", action="store_true")
    commands.add_argument(
        "--reextract", action="store_true", help="按当前授权密钥重新验证并刷新本地缓存"
    )
    args = parser.parse_args()
    try:
        if os.getenv("WECHAT_SOURCE_MODE") == "sqlite_export":
            path = configured_path("WECHAT_SOURCE_DB")
            if path is None:
                raise SourceReadError("缺少 WECHAT_SOURCE_DB")
            with open_readonly(path, configured_path("WECHAT_SQLCIPHER_KEY_FILE")):
                pass
            print("已验证导出数据库")
            return
        storage = discover_storage(default_root())
        if storage is None:
            raise SourceNotReady("等待微信账户数据库目录")
        manager = configured_manager(force=args.reextract)
        files = database_files(storage)
        if not files:
            raise SourceNotReady("等待数据库分片")
        for path in files:
            with manager.open(path, storage):
                pass
        print(f"已验证 {len(files)} 个只读数据库")
    except (SourceReadError, OSError) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
