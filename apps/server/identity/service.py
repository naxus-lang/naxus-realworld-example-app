"""Bind the Google configuration to one private Native listener and one API."""
from contextlib import contextmanager
import secrets

from .credentials import Credentials
from .gateway import serve
from .oidc import Google


@contextmanager
def google_api(*, origin, client_id, client_secret, private_key, csrf_key, start_native):
    """start_native(bridge) must yield a private port and stop the child on exit.

    Only the fresh bridge and the database service configuration are needed by
    the child. The caller supplies long-lived keys from its secret provider.
    """
    google = Google(client_id, client_secret, origin)
    keys = Credentials(google, private_key, csrf_key)
    bridge = secrets.token_hex(32)
    with start_native(bridge) as port, serve(port, bridge, keys) as api:
        yield api
