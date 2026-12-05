"""Phone numbers used as sign-in identifiers.

Kept separate from accounts.services so the User model can import it
without pulling in mail and template machinery.
"""
import re

from communications.utils import normalize_phone_number

_E164 = re.compile(r'\+\d{10,15}')


def normalize_login_phone(raw):
    """
    Return ``raw`` as an E.164 number (``+233241234567``), or None if it
    isn't a recognisable phone number.

    Accepts the ways people type Ghanaian numbers: ``024 123 4567``,
    ``0241234567``, ``233241234567``, ``+233 24 123 4567``.
    """
    if not raw:
        return None
    normalized = normalize_phone_number(str(raw))
    if normalized and _E164.fullmatch(normalized):
        return normalized
    return None


def format_local_phone(e164):
    """Show a +233 number the way people write it locally: 024 123 4567."""
    if e164 and e164.startswith('+233') and len(e164) == 13:
        local = '0' + e164[4:]
        return f'{local[:3]} {local[3:6]} {local[6:]}'
    return e164 or ''
