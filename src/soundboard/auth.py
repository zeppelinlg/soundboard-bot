"""Jetons signés : lien de connexion remis par le bot, puis session du navigateur.

Pas de compte ni de mot de passe : l'identité vient de Discord. Le bot remet un lien
personnel de courte durée (commande `/soundboard`, réponse visible du seul demandeur) ;
l'ouvrir pose un cookie de session.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import json
import time
from typing import Any

LOGIN = "login"
SESSION = "session"

LOGIN_TTL_S = 10 * 60
SESSION_TTL_S = 30 * 24 * 3600

NAME_MAX_LENGTH = 24


def _encode(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _decode(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class Signer:
    def __init__(self, key: bytes) -> None:
        self._key = key

    def _signature(self, body: str) -> str:
        return _encode(hmac.new(self._key, body.encode("ascii"), hashlib.sha256).digest())

    def issue(self, kind: str, ttl_s: int, *, uid: str, name: str) -> str:
        payload = {
            "k": kind,
            "exp": int(time.time()) + ttl_s,
            "uid": uid,
            "n": name[:NAME_MAX_LENGTH],
        }
        body = _encode(json.dumps(payload, separators=(",", ":"), ensure_ascii=False).encode())
        return f"{body}.{self._signature(body)}"

    def verify(self, token: str, kind: str) -> dict[str, Any] | None:
        """Rend le contenu du jeton s'il est authentique, du bon type et non expiré."""
        body, _, signature = token.partition(".")
        if not body or not signature:
            return None
        try:
            if not hmac.compare_digest(signature.encode(), self._signature(body).encode()):
                return None
            payload = json.loads(_decode(body))
        except (ValueError, binascii.Error, UnicodeError):
            return None
        if not isinstance(payload, dict) or payload.get("k") != kind:
            return None
        if not isinstance(payload.get("exp"), int) or payload["exp"] < time.time():
            return None
        if not isinstance(payload.get("uid"), str) or not isinstance(payload.get("n"), str):
            return None
        return payload

    def login_url(self, public_url: str, *, uid: str, name: str) -> str:
        return f"{public_url}/auth?token={self.issue(LOGIN, LOGIN_TTL_S, uid=uid, name=name)}"
