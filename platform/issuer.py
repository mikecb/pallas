"""A throwaway OpenID Connect issuer for the four-service test (issue 55).

It publishes discovery and a signing key, and answers the client-credentials
grant for the clients named on the command line, as Pocket ID does: the token
is made out to the asking client (`aud` and `client_id` are the client, `sub`
is `client-<id>`). It also signs a person in, with no password, by the grant
`urn:e2e:person` (`email`, `audience`): a token for that verified email, made
out to that audience, signed in just now. Never run it anywhere but a test.

    python platform/issuer.py --port 9000 nomos=secret aletheia=secret
"""

from __future__ import annotations

import argparse
import base64
import json
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

LIFETIME = 3600


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("clients", nargs="+", help="client=secret")
    args = parser.parse_args()
    issuer = f"http://localhost:{args.port}"
    clients = dict(c.split("=", 1) for c in args.clients)
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    public = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
    jwks = {"keys": [public | {"kid": "k1", "alg": "RS256", "use": "sig"}]}
    discovery = {
        "issuer": issuer,
        "jwks_uri": f"{issuer}/jwks",
        "token_endpoint": f"{issuer}/token",
        "authorization_endpoint": f"{issuer}/authorize",
        "userinfo_endpoint": f"{issuer}/userinfo",
        "grant_types_supported": ["client_credentials"],
        "id_token_signing_alg_values_supported": ["RS256"],
        "token_endpoint_auth_methods_supported": ["client_secret_post", "client_secret_basic"],
    }

    class Handler(BaseHTTPRequestHandler):
        def _send(self, status: int, body: dict) -> None:
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self) -> None:  # noqa: N802
            if self.path == "/.well-known/openid-configuration":
                self._send(200, discovery)
            elif self.path == "/jwks":
                self._send(200, jwks)
            else:
                self._send(404, {"error": "not_found"})

        def do_POST(self) -> None:  # noqa: N802
            if self.path != "/token":
                self._send(404, {"error": "not_found"})
                return
            length = int(self.headers.get("Content-Length") or 0)
            form = {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode()).items()}
            client, secret = form.get("client_id"), form.get("client_secret")
            basic = self.headers.get("Authorization", "")
            if basic.lower().startswith("basic "):
                client, _, secret = base64.b64decode(basic[6:]).decode().partition(":")
            now = int(time.time())
            if form.get("grant_type") == "urn:e2e:person":
                email, audience = form.get("email"), form.get("audience")
                if not email or not audience:
                    self._send(400, {"error": "invalid_request"})
                    return
                claims = {
                    "iss": issuer,
                    "sub": f"user-{uuid.uuid5(uuid.NAMESPACE_URL, email)}",
                    "aud": audience,
                    "email": email,
                    "email_verified": True,
                    "auth_time": now,
                    "iat": now,
                    "exp": now + LIFETIME,
                }
                token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})
                self._send(200, {"access_token": token, "token_type": "Bearer"})
                return
            if form.get("grant_type") != "client_credentials":
                self._send(400, {"error": "unsupported_grant_type"})
                return
            if not client or clients.get(client) != secret:
                self._send(401, {"error": "invalid_client"})
                return
            claims = {
                "iss": issuer,
                "sub": f"client-{client}",
                "aud": client,
                "client_id": client,
                "iat": now,
                "nbf": now,
                "exp": now + LIFETIME,
                "jti": uuid.uuid4().hex,
            }
            token = jwt.encode(claims, key, algorithm="RS256", headers={"kid": "k1"})
            self._send(200, {"access_token": token, "token_type": "Bearer", "expires_in": LIFETIME})

        def log_message(self, *a) -> None:
            pass

    ThreadingHTTPServer(("127.0.0.1", args.port), Handler).serve_forever()


if __name__ == "__main__":
    main()
