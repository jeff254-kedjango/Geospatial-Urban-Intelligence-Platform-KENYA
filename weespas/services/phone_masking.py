"""THE partial phone number a shop sees for a buyer (Owner direction of 2026-12-22): one function, here, in the
service that holds people's phone numbers. Nothing else in the code base masks a number for a shop, and no shop-facing
answer of a mere transaction ever carries more of a number than ``mask_for_shop`` returns.

(``services/sms_service.mask_phone`` is a different thing: the hint shown to the PERSON who just typed that number at
sign-in, and in logs. It is never shown to a shop.)

THE RULE (deterministic: a number always masks the same way, for every shop and every request — several views of one
number are the same view, so nothing can be combined):

  1. Split the digits into a KEPT PREFIX and the REST.
       * ``+<country code>…`` or ``00<country code>…``  → the prefix is the country code (ITU-T E.164 assignment,
         1 – 3 digits) and the FIRST digit of the national number (the digit that starts the network / area code);
       * ``0…`` (national trunk form)                    → the prefix is the ``0`` and the first digit after it;
       * anything else (a bare national number)          → the prefix is its first digit.
     So ``+254 712 345 678``, ``0712 345 678`` and ``712 345 678`` — one Kenyan number in three writings — have the
     same REST (``12345678``) and therefore the same revealed digits.
  2. In the REST (k digits, counted from its first digit, index 0): MASK index 0, every third index after it
     (3, 6, 9 …) and the last two; then, while fewer than ``max(4, ceil(k / 2))`` digits are masked, mask the
     right-most digit still revealed. Everything else in the REST is shown.
     Consequences: at most ``floor(k / 2)`` digits of the REST are shown, at least 4 are hidden (10 000 candidates at
     the very least), and the last two digits are never shown.
  3. A masked digit is ``X``. Separators the account's number carries (spaces, hyphens, dots, parentheses) stay where
     they are; nothing else is added.
  4. FULLY MASKED (every digit ``X``; the ``+`` and the separators stay): a number whose REST has fewer than 6 digits
     or that has more than 15 digits (not a possible E.164 number). MALFORMED (a character that is neither a digit
     nor one of ``+ - . ( )`` or a space, a ``+`` anywhere but first, an unassigned country code, or no digit at
     all): the constant ``XXXXXXXXXX`` — nothing of the text is echoed.

The Owner's three examples (written as illustrations; they do not follow one common rule) under THIS rule:

    0712 345678        → 07X2 3X56XX        (Owner: "07X2 3X45XX" — the same positions hidden and shown)
    +1 234 567 8901    → +1 2X4 5X7 8XXX    (Owner: "+1 23X XX457X")
    +254712679123      → +2547X26X91XX      (Owner: "+254X12679XXX")

The country-code table decides only WHERE the national number starts (so that one number masks alike in every
writing); a code whose two-digit stem is not assigned is refused as malformed. It is not a validation of numbers.
"""
from __future__ import annotations

MASK = "X"
MALFORMED = MASK * 10
_SEPARATORS = frozenset(" -.()")
MIN_REST = 6            # a REST shorter than this is masked entirely
MIN_MASKED = 4
MAX_DIGITS = 15         # E.164

# ITU-T E.164 country calling codes. One-digit: 1 (NANP) and 7. Two-digit codes listed; every other assigned code
# has three digits and starts with one of the two-digit stems of ``_THREE_DIGIT_STEMS``.
_TWO_DIGIT = frozenset(
    "20 27 30 31 32 33 34 36 39 40 41 43 44 45 46 47 48 49 51 52 53 54 55 56 57 58 60 61 62 63 64 65 66 81 82 84 86 "
    "90 91 92 93 94 95 98".split())
_THREE_DIGIT_STEMS = frozenset("21 22 23 24 25 26 29 35 37 38 42 50 59 67 68 69 80 85 87 88 96 97 99".split())


def _country_code_length(digits: str) -> int:
    """How many leading digits of an international number are its country code; 0 = not an assigned code."""
    if not digits:
        return 0
    if digits[0] in "17":
        return 1
    if digits[:2] in _TWO_DIGIT:
        return 2
    if digits[:2] in _THREE_DIGIT_STEMS and len(digits) >= 3:
        return 3
    return 0


def _masked_indices(k: int) -> frozenset[int]:
    """The indices of a REST of ``k`` digits that are hidden (rule 2)."""
    hidden = {i for i in range(k) if i % 3 == 0 or i >= k - 2}
    need = max(MIN_MASKED, -(-k // 2))
    i = k - 1
    while len(hidden) < need and i >= 0:
        hidden.add(i)                                  # set: an index already hidden changes nothing
        i -= 1
    return frozenset(hidden)


def mask_for_shop(phone: str | None) -> str | None:
    """The partial number a shop may see for a buyer. ``None`` in, ``None`` out (no number on the account)."""
    if phone is None:
        return None
    text = str(phone).strip()
    if not text:
        return None
    digit_positions = [i for i, ch in enumerate(text) if ch.isascii() and ch.isdigit()]
    if not digit_positions or len(text) > 40:
        return MALFORMED
    for i, ch in enumerate(text):
        if ch.isascii() and ch.isdigit():
            continue
        if ch == "+":
            if i != 0:
                return MALFORMED
            continue
        if ch not in _SEPARATORS:
            return MALFORMED
    digits = "".join(text[i] for i in digit_positions)

    if text[0] == "+" or digits.startswith("00"):
        skip = 0 if text[0] == "+" else 2              # the international prefix "00" is kept as written
        cc = _country_code_length(digits[skip:])
        if cc == 0:
            return MALFORMED
        prefix = skip + cc + 1
    elif digits[0] == "0":
        prefix = 2
    else:
        prefix = 1

    rest = len(digits) - prefix
    if rest < MIN_REST or len(digits) > MAX_DIGITS:
        hidden_digits = set(range(len(digits)))        # fully masked
    else:
        hidden_digits = {prefix + i for i in _masked_indices(rest)}

    out = list(text)
    for n, pos in enumerate(digit_positions):
        if n in hidden_digits:
            out[pos] = MASK
    return "".join(out)
