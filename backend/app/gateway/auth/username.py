"""Username rules for the display name (login stays email-based).

Plan: docs/plans/2026-11-28-user-account-system-plan.md (Q6, Q24).

- NFC first, then trim. Compatibility ideographs (U+F900–FAFF) that NFC maps onto the
  basic block become the basic-block character, so two look-alike spellings can never
  coexist (the DB's ``lower()`` does not fold them). NFKC is deliberately *not* used: it
  would turn full-width letters into ASCII, which conflicts with "letters and digits are
  ASCII only, display keeps what the user typed".
- 2–32 Unicode code points (Python ``len``; the frontend pre-check uses ``Array.from``).
- Allowed: Han in U+4E00–9FFF only, ASCII letters/digits, ``_`` ``.`` ``-``. Extension
  blocks and supplementary planes are rejected on purpose — testing ``unicodedata.name``
  for the ``CJK UNIFIED IDEOGRAPH`` prefix would let extensions B–H through (same name
  prefix) and most fonts render those as boxes.
- At least one Han/letter/digit — pure ``_-.`` is not a name.
"""

from __future__ import annotations

import unicodedata

USERNAME_MIN_LENGTH = 2
USERNAME_MAX_LENGTH = 32

_HAN_FIRST = 0x4E00
_HAN_LAST = 0x9FFF
_NAME_PUNCTUATION = frozenset("_.-")


class UsernameValidationError(ValueError):
    """The username does not satisfy the format rules (HTTP layer: 422 ``username_invalid``)."""


def _is_han(ch: str) -> bool:
    return _HAN_FIRST <= ord(ch) <= _HAN_LAST


def _is_ascii_alnum(ch: str) -> bool:
    return "a" <= ch <= "z" or "A" <= ch <= "Z" or "0" <= ch <= "9"


def validate_username(raw: str) -> str:
    """Normalize and validate *raw*; return the form that gets stored and displayed.

    Raises ``UsernameValidationError`` for anything that is not a well-formed name,
    including non-string input.
    """
    if not isinstance(raw, str):
        raise UsernameValidationError("username must be a string")
    value = unicodedata.normalize("NFC", raw).strip()
    if not USERNAME_MIN_LENGTH <= len(value) <= USERNAME_MAX_LENGTH:
        raise UsernameValidationError(f"username must be {USERNAME_MIN_LENGTH}-{USERNAME_MAX_LENGTH} characters")
    has_name_char = False
    for ch in value:
        if _is_han(ch) or _is_ascii_alnum(ch):
            has_name_char = True
        elif ch not in _NAME_PUNCTUATION:
            raise UsernameValidationError("username contains unsupported characters")
    if not has_name_char:
        raise UsernameValidationError("username needs at least one letter, digit or Han character")
    return value


def username_lookup_key(value: str) -> str:
    """Key for case-insensitive uniqueness: NFC then ``casefold``.

    For the allowed alphabet ``casefold`` equals the DB's ``lower(username)``, so this is
    the value to compare against ``lower(username)`` in application-level checks.
    """
    return unicodedata.normalize("NFC", value).casefold()
