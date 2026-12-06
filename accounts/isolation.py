"""
Keep every school's users and sessions separate: a session started at one
school never works at another.

Today each school has its own schema, so its users and sessions are already
stored apart; binding the session to the school is a second, explicit
guard that also holds once schools share tables.
"""
from django.db import connection

SESSION_SCHOOL_KEY = '_school'


def current_school_key():
    """Identifies the school the current request or task is for."""
    return connection.schema_name


def bind_session_to_school(sender, request, user, **kwargs):
    """user_logged_in receiver: remember which school the session belongs to."""
    if request is not None and hasattr(request, 'session'):
        request.session[SESSION_SCHOOL_KEY] = current_school_key()
