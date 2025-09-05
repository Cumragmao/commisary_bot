import re


_NAME_RE = re.compile(r"^[A-Za-z]{1,12}$")


def normalize_character_name(name: str) -> str:
    """Validate and normalize a character name.

    Rules:
    - 1–12 characters
    - Letters A–Z only (no spaces, numbers, or special chars)
    - Normalize case: first letter uppercase, rest lowercase

    Raises ValueError if invalid.
    """
    if name is None:
        raise ValueError("Name cannot be empty.")
    raw = str(name).strip()
    if not raw:
        raise ValueError("Name cannot be empty.")
    if not _NAME_RE.match(raw):
        raise ValueError("Name must be 1-12 letters (A-Z) only.")
    return raw[:1].upper() + raw[1:].lower()

