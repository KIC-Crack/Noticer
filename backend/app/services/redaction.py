from ipaddress import ip_address
from urllib.parse import urlsplit

import regex

BUILTINS = (
    (r"(?<!\d)[1-9]\d{5}(19|20)\d{2}(0[1-9]|1[0-2])(0[1-9]|[12]\d|3[01])\d{3}[\dXx](?!\d)", "[ID_CARD]"),
    (r"(?<!\d)\d{16,19}(?!\d)", "[BANK_CARD]"),
    (r"(?<!\d)1[3-9]\d{9}(?!\d)", "[PHONE]"),
)


def local_endpoint(url):
    host = urlsplit(str(url)).hostname
    if host in {"localhost", "host.docker.internal"}:
        return True
    try:
        address = ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_private


def protect(text, profile, config):
    if not config.enable_pii_redaction or local_endpoint(profile.base_url):
        return text
    patterns = [*BUILTINS, *((pattern, "[REDACTED]") for pattern in config.pii_custom_regexes)]
    for pattern, replacement in patterns:
        try:
            text = regex.sub(pattern, replacement, text, timeout=0.05)
        except TimeoutError:
            return "[内容因脱敏规则超时未发送]"
    return text
