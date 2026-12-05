"""Test helpers for account email flows."""
from contextlib import contextmanager
from unittest.mock import patch


@contextmanager
def sending_account_emails(testcase):
    """
    Run queued account emails synchronously, as if the request committed and
    a Celery worker picked them up. Use around the request that queues them.
    """
    from accounts.tasks import send_account_email

    def run_now(*args):
        return send_account_email.apply(args=args)

    with patch('accounts.services.send_account_email.delay', side_effect=run_now), \
            testcase.captureOnCommitCallbacks(execute=True):
        yield
