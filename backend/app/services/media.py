import io
from pathlib import Path

from PIL import Image, UnidentifiedImageError

from app.db.security import digest

MAX_IMAGE = 10 * 1024 * 1024
MIME_BY_FORMAT = {"JPEG": "image/jpeg", "PNG": "image/png", "WEBP": "image/webp", "GIF": "image/gif"}


def verify_image(content, declared):
    try:
        with Image.open(io.BytesIO(content)) as image:
            mime = MIME_BY_FORMAT.get(image.format)
            image.verify()
            return mime == declared and mime in MIME_BY_FORMAT.values()
    except (OSError, SyntaxError, ValueError, UnidentifiedImageError, Image.DecompressionBombError):
        return False


def channel_directory(root, platform, channel):
    return root / platform / digest(channel)


def media_id_valid(value):
    return len(value) == 26 and value.isascii() and value.isalnum()


def media_path(root, stored):
    if not stored:
        return None
    root = root.resolve()
    candidate = (root / Path(stored)).resolve()
    return candidate if candidate.is_relative_to(root) else None
