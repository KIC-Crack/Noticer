import re
from datetime import UTC, datetime
from xml.etree.ElementTree import ParseError

from defusedxml.common import DefusedXmlException
from defusedxml.ElementTree import fromstring


def xml(data):
    if (
        not isinstance(data, str)
        or not data.lstrip().startswith("<")
        or len(data) > 250000
    ):
        return None
    try:
        return fromstring(data)
    except (ParseError, DefusedXmlException, ValueError):
        return None


def value(tree, query):
    return (tree.findtext(query) or "").strip() if tree is not None else ""


def safe_int(data, default=0):
    try:
        return int(data)
    except (ValueError, TypeError):
        return default


def decoded_text(data):
    if not isinstance(data, bytes):
        return data if isinstance(data, str) else ""
    if data.startswith(b"\x28\xb5\x2f\xfd"):
        import zstandard

        try:
            data = zstandard.ZstdDecompressor().decompress(data, max_output_size=250000)
        except zstandard.ZstdError:
            return ""
    return data.decode("utf-8", errors="replace")


def image_details(row):
    message = xml(decoded_text(row["content"]).split(":\n", 1)[-1])
    image = None
    if message is not None:
        image = message if message.tag == "img" else message.find(".//img")
    identifiers = []
    if image is not None:
        for attr in ("md5", "cdnthumbmd5", "filemd5"):
            candidate = image.get(attr, "")
            if re.fullmatch(r"[a-fA-F0-9]{32}", candidate):
                identifiers.extend((candidate.lower(), candidate))
    identifiers.extend(
        str(row[key]) for key in ("external_msg_id", "local_id") if row.get(key)
    )
    return {
        "account_dir": row["account_dir"],
        "identifiers": list(dict.fromkeys(identifiers)),
        "sent_at": row["sent_at"],
    }


def parse(row, channel, own_id, scope):
    body = decoded_text(row["content"])
    body = body or ""
    sender = row["sender_external_id"] or ""
    if channel["channel_type"] == "group":
        prefix, marker, rest = body.partition(":\n")
        if (
            marker
            and prefix
            and len(prefix) <= 128
            and prefix.isascii()
            and all(character.isalnum() or character in "_-" for character in prefix)
        ):
            sender = sender or prefix
            body = rest
    local_type = safe_int(row["local_type"])
    subtype = local_type >> 32
    local_type = local_type & 0xFFFFFFFF
    msg_type = {
        1: "text",
        3: "image",
        34: "voice",
        43: "video",
        10000: "system",
        10002: "system",
    }.get(
        local_type,
        "unknown",
    )
    extra_root = xml(decoded_text(row["msg_extra"]))
    mentions = value(extra_root, ".//atuserlist")
    mention_ids = set(mentions.split(","))
    sent = datetime.fromtimestamp(row["sent_at"], UTC)
    channel_id = channel["external_channel_id"]
    message_id = row["external_msg_id"]
    if message_id in ("0", 0, "", None):
        message_id = f"{scope}:{row['local_id']}"
    result = {
        "platform": "wechat_linux",
        "external_msg_id": str(message_id)[:128],
        "external_channel_id": channel_id,
        "channel_name": channel["display_name"],
        "channel_type": channel["channel_type"],
        "sender_external_id": sender[:128],
        "sender_name": (row["sender_name"] or sender or channel["display_name"])[:128],
        "msg_type": msg_type,
        "sent_at": sent.isoformat(),
        "is_at_all": "notify@all" in mention_ids or "@所有人" in body[:40],
        "is_at_me": bool(own_id and own_id in mention_ids),
    }
    root = xml(body)
    if local_type == 49:
        app = (
            root
            if root is not None and root.tag == "appmsg"
            else (root.find(".//appmsg") if root is not None else None)
        )
        card_type = safe_int(value(app, "type"), subtype)
        title = value(app, "title")
        description = value(app, "des")
        if card_type == 6:
            result["msg_type"] = "file"
            result["media"] = {
                "filename": title[:255],
                "size_bytes": max(0, safe_int(value(app, "appattach/totallen"))),
            }
        elif card_type == 57:
            result["msg_type"] = "text"
            result["content_text"] = title[:25000]
            result["quote"] = {
                "external_msg_id": value(app, "refermsg/svrid")[:128] or None,
                "sender_name": value(app, "refermsg/displayname")[:128] or None,
                "excerpt": value(app, "refermsg/content")[:1000],
            }
        elif card_type == 87 or value(root, ".//announcement"):
            result.update(
                msg_type="announcement",
                is_announcement=True,
                is_at_all=True,
                content_text=(value(root, ".//announcement") or description or title)[
                    :25000
                ],
            )
        elif app is not None:
            result["msg_type"] = "card"
            result["card"] = {
                "card_type": {
                    5: "link",
                    19: "merged_forward",
                    33: "miniprogram",
                    36: "miniprogram",
                }.get(card_type, "other"),
                "title": title[:255],
                "description": description[:1000] or None,
                "url": value(app, "url")[:2048] or None,
                "app_name": value(app, "sourcedisplayname")[:128] or None,
            }
    elif local_type in {10000, 10002}:
        target = (
            value(root, ".//revokemsg/newmsgid")
            or value(root, "newmsgid")
            or value(root, ".//newmsgid")
        )
        if target:
            result.update(msg_type="recalled", recalled_external_msg_id=target[:128])
    elif local_type == 34:
        voice = (
            root.find(".//voicemsg")
            if root is not None and root.tag != "voicemsg"
            else root
        )
        if voice is not None:
            result["media"] = {
                "duration_sec": max(0, safe_int(voice.get("voicelength")) // 1000)
            }
    elif local_type == 1:
        result["content_text"] = body[:25000]
    return result
