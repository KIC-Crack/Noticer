"""Resolve and decode an authorized conversation's local image cache in memory."""

from datetime import datetime
from hashlib import md5
from pathlib import Path
from zoneinfo import ZoneInfo

MAX_IMAGE = 10 * 1024 * 1024
HEADERS = (
    ("image/jpeg", b"\xff\xd8\xff"),
    ("image/png", b"\x89PNG\r\n\x1a\n"),
    ("image/gif", b"GIF87a"),
    ("image/gif", b"GIF89a"),
    ("image/webp", b"RIFF"),
)


def decode_image(data):
    if not data or len(data) > MAX_IMAGE:
        return None
    for mime, header in HEADERS:
        if len(data) < len(header):
            continue
        key = data[0] ^ header[0]
        if not all(
            byte ^ key == expected
            for byte, expected in zip(data[: len(header)], header, strict=True)
        ):
            continue
        if mime == "image/webp" and (
            len(data) < 12 or bytes(byte ^ key for byte in data[8:12]) != b"WEBP"
        ):
            continue
        decoded = (
            data
            if not key
            else data.translate(bytes(index ^ key for index in range(256)))
        )
        return mime, decoded
    return None


def read_image(path, root):
    path = path.resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        return None
    try:
        with path.open("rb") as file:
            result = decode_image(file.read(MAX_IMAGE + 1))
    except OSError:
        return None
    return (path.name, *result) if result else None


def wechat_image(root, info, channel, thumbnails=False):
    if not info.get("account_dir") or not info.get("identifiers"):
        return None
    account = Path(info["account_dir"]).resolve()
    if not account.is_relative_to(root.resolve()):
        return None
    hashed = md5(channel.encode(), usedforsecurity=False).hexdigest()
    months = {
        datetime.fromtimestamp(info["sent_at"], tz).strftime("%Y-%m")
        for tz in (None, ZoneInfo("Asia/Shanghai"))
    }
    attach = account / "msg" / "attach" / hashed
    folders = [
        folder
        for month in sorted(months)
        for folder in (
            attach / month / "Img",
            attach / "Img" / month,
            account / "FileStorage" / "MsgAttach" / hashed / "Image" / month,
        )
    ]
    suffixes = (
        ("_t.dat", "_t.jpg", "_thumb.dat")
        if thumbnails
        else (".dat", ".jpg", ".png", ".gif", ".webp")
    )
    for folder in folders:
        for identifier in info["identifiers"]:
            if (
                not identifier.isascii()
                or not identifier.isalnum()
                or len(identifier) > 64
            ):
                continue
            for suffix in suffixes:
                if found := read_image(folder / (identifier + suffix), account):
                    return found
    return None
