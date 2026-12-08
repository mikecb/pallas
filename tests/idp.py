"""A stand-in identity provider for tests: it publishes a configuration and
keys, and signs tokens."""

import json
import time

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

from pallas.auth import OidcSettings, OidcVerifier

ISSUER = "https://id.example.test"


class Idp:
    def __init__(self):
        self.key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
        self.kid = "key-1"
        self.fetched: list[str] = []
        # The userinfo endpoint: who each access token is for, by the token,
        # and every token it was asked with.
        self.people: dict[str, dict] = {}
        self.asked: list[str] = []

    def jwk(self, key=None, kid=None) -> dict:
        public = (key or self.key).public_key()
        return json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(public)) | {
            "kid": kid or self.kid,
            "use": "sig",
            "alg": "RS256",
        }

    def fetch(self, url: str) -> dict:
        self.fetched.append(url)
        if url == f"{ISSUER}/.well-known/openid-configuration":
            return {
                "issuer": ISSUER,
                "jwks_uri": f"{ISSUER}/keys",
                "authorization_endpoint": f"{ISSUER}/authorize",
                "token_endpoint": f"{ISSUER}/token",
                "userinfo_endpoint": f"{ISSUER}/userinfo",
            }
        if url == f"{ISSUER}/keys":
            return {"keys": [self.jwk()]}
        raise OSError(f"unexpected fetch of {url}")

    def userinfo(self, url: str, token: str) -> dict:
        """OpenID Connect userinfo: what the provider says of the person an
        access token is for. A token it does not know is refused (401)."""
        import io
        import urllib.error

        assert url == f"{ISSUER}/userinfo"
        self.asked.append(token)
        if token not in self.people:
            raise urllib.error.HTTPError(url, 401, "Unauthorized", {}, io.BytesIO())  # type: ignore[arg-type]
        return self.people[token]

    def token(self, key=None, alg="RS256", kid="default", **claims) -> str:
        now = int(time.time())
        body = {
            "iss": ISSUER,
            "aud": "pallas",
            "iat": now,
            "exp": now + 300,
            "email": "gia",
            "email_verified": True,
        } | claims
        body = {k: v for k, v in body.items() if v is not None}
        headers = {"kid": self.kid if kid == "default" else kid}
        return jwt.encode(
            body, key or self.key, algorithm=alg, headers={k: v for k, v in headers.items() if v}
        )

    def service_token(self, client="nomos-reader", **claims) -> str:
        """What a client-credentials grant gets from Pocket ID: no person, and
        an audience of the asking client alone."""
        return self.token(
            **{
                "email": None,
                "email_verified": None,
                "aud": [client],
                "client_id": client,
                "sub": f"client-{client}",
                "scope": "",
                "scp": [],
            }
            | claims
        )


def settings(**kw) -> OidcSettings:
    return OidcSettings(
        **(
            {
                "issuer": ISSUER,
                "audience": "pallas",
                "client_id": "web",
                "client_secret": "s",
                "public_url": "http://testserver",
                "mcp_url": "http://testserver/mcp",
                "session_secret": "x" * 40,
            }
            | kw
        )
    )


def verifier(idp: Idp, **kw) -> OidcVerifier:
    return OidcVerifier(settings(**kw), fetch=idp.fetch, userinfo=idp.userinfo)
