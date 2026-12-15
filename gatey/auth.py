"""Who is calling? Turn an `Authorization: Bearer gk-...` header into a VirtualKey, or refuse."""

from __future__ import annotations

from gatey.errors import GatewayHTTPError
from gatey.keys import KeyStore, VirtualKey


def _refuse(why: str) -> GatewayHTTPError:
    # Never repeat the presented secret: error messages end up in logs.
    return GatewayHTTPError(401, f"{why}. Send 'Authorization: Bearer <your gatey key>'.", "invalid_request_error", "invalid_api_key")


def authenticate(header: str | None, keys: KeyStore) -> VirtualKey:
    if not header:
        raise _refuse("missing API key")
    scheme, _, secret = header.partition(" ")
    if scheme.lower() != "bearer" or not secret.strip():
        raise _refuse("malformed Authorization header")
    key = keys.verify(secret.strip())
    if key is None:
        raise _refuse("invalid or revoked API key")
    return key
