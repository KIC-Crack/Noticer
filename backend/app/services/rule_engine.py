import regex

from app.schemas import FilterRules


def evaluate(message, channel):
    if not channel.is_enabled:
        return False, "channel_disabled"
    if message.msg_type == "recalled":
        return False, "recalled_event"
    rules = FilterRules.model_validate(channel.filter_rules_json)
    sender = {message.sender_name, message.sender_external_id}
    if sender.intersection(rules.block_senders):
        return False, "blocked_sender"
    if (message.is_announcement or message.msg_type == "announcement") and rules.always_pass_announcement:
        return True, "override:announcement"
    if message.is_at_all and rules.always_pass_at_all:
        return True, "override:at_all"
    if message.is_at_me and rules.always_pass_at_me:
        return True, "override:at_me"
    text = (message.content_text or "").strip()
    if message.msg_type == "text" and not (message.quote or message.card):
        if text in rules.exclude_keywords or len(text) < rules.min_text_length:
            return False, "noise_short_circuit"
    if channel.filter_mode == "all":
        return True, "mode:all"
    if sender.intersection(rules.allow_senders):
        return True, "rule:sender"
    body = "\n".join(
        (text, message.quote.excerpt if message.quote else "", message.card.title if message.card else "")
    )
    if any(word.casefold() in body.casefold() for word in rules.include_keywords):
        return True, "rule:keyword"
    for pattern in rules.include_regexes:
        try:
            if regex.search(pattern, body, timeout=0.025):
                return True, "rule:regex"
        except TimeoutError:
            continue
    if message.msg_type in {"image", "card", "file"} and not rules.allow_senders:
        return True, "rule:media"
    return False, "rule_miss"
