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


def parse_price_to_cp(text: str, copper_per_gold: int = 10000) -> int:
    """Parse various price formats to copper.

    Accepts:
    - plain copper integer (e.g., "1250")
    - gold.silver (e.g., "2.50" meaning 2g 50s)
    - forms like "2g 50s" or "2g" or "50s"
    """
    if text is None:
        return 0
    s = str(text).strip().lower()
    if not s:
        return 0
    # Try gold.silver numeric
    try:
        if any(ch.isalpha() for ch in s):
            raise ValueError
        # e.g., 2.50 -> 2g 50s
        parts = s.split(":") if ":" in s else s.split(".")
        if len(parts) == 1:
            return int(float(parts[0]))  # treat as copper
        g = int(float(parts[0]))
        # seconds part is silver, not fractional gold; multiply by 100
        slv = int(float(parts[1]))
        return g * copper_per_gold + slv * 100
    except Exception:
        pass
    # Words like 2g 50s, 2g, 50s
    g_match = re.search(r"(\d+)\s*g", s)
    s_match = re.search(r"(\d+)\s*s", s)
    if g_match or s_match:
        g = int(g_match.group(1)) if g_match else 0
        slv = int(s_match.group(1)) if s_match else 0
        return g * copper_per_gold + slv * 100
    # Fallback to int copper
    try:
        return int(float(s))
    except Exception:
        return 0
