import os


def _parse_allowed_emails() -> set[str]:
    raw = os.environ.get("ALLOWED_EMAILS", "")
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def handler(event, context):
    allowed = _parse_allowed_emails()
    if allowed:
        email = (
            event.get("request", {})
            .get("userAttributes", {})
            .get("email", "")
            .strip()
            .lower()
        )
        if email not in allowed:
            raise Exception(f"Access denied: email '{email}' is not authorized.")
    return event
