"""Hidden format characters in corpus text, shown as visible markers. Kept apart from the server so the hooks
can use it without loading the MCP stack."""

import re

_INVISIBLE = re.compile(
    r"[\u00ad\u034f\u061c\u115f\u1160\u17b4\u17b5\u180b-\u180f\u200b-\u200f\u202a-\u202e\u2060-\u206f\u3164"
    r"\ufe00-\ufe0f\ufeff\uffa0\ufff0-\ufffb\U0001bca0-\U0001bca3\U0001d173-\U0001d17a\U000e0000-\U000e0fff]"
)


def show_invisible(text: str) -> str:
    """Replace hidden format characters with visible `<U+XXXX>` markers."""
    return _INVISIBLE.sub(lambda m: f"<U+{ord(m.group()):04X}>", text)
