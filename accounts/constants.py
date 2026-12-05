"""Account constants shared by models and views.

Kept free of imports so model modules can use them without import cycles.
"""

# Invitations are often shared by hand (WhatsApp, QR code in the staff room)
# rather than by email, so give people a realistic window to act on them.
INVITATION_EXPIRY_HOURS = 7 * 24
INVITATION_EXPIRY_DAYS = INVITATION_EXPIRY_HOURS // 24

# Temporary passwords get read aloud or copied by hand, so the alphabet drops
# characters that are easy to confuse (0/o, 1/l/i) and uses lowercase only.
TEMP_PASSWORD_ALPHABET = 'abcdefghjkmnpqrstuvwxyz23456789'
TEMP_PASSWORD_LENGTH = 10
