"""Company sign-in through OpenID Connect (STACK 8).

Pallas trusts one identity provider. `OidcVerifier` checks a token that
provider signed and says who it is for. The MCP server uses it for the bearer
tokens agents carry; the web view uses it for the ID token a person gets when
they sign in themselves."""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass

import jwt

from . import httpsafe

# Signed with the provider's private key. Never "none", and never a shared
# secret, which would let anyone holding the public key forge a token.
ALGORITHMS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")


class AuthError(Exception):
    """A token that cannot be trusted. The message is safe to show."""


# The most of a discovery document or key set read. Real ones are a few
# kilobytes; a provider (or anything between) sending more is not trusted.
MAX_DOCUMENT = 512 * 1024
# The least time between two reads of the provider's keys when a token
# names a key not held. A provider rotating its keys is still picked up
# within this; a caller sending tokens with made-up key ids cannot make
# Pallas fetch more often than this, however many it sends.
REFRESH_COOLDOWN = 300.0
# After a read that failed, the wait before the next: short, so that one
# network blip does not stop sign-in for long, and still a bound.
RETRY_AFTER_FAILURE = 10.0
# The most answers from the provider's userinfo endpoint kept at once, each
# until its token expires (STACK 18).
USERINFO_CACHE = 1024


def fetch_json(url: str, timeout: float = 10) -> dict:
    if not url.startswith("https://") and not url.startswith("http://localhost"):
        raise AuthError("the identity provider's address is not https")
    request = urllib.request.Request(url, headers={"Accept": "application/json"})
    with httpsafe.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_DOCUMENT + 1)
    if len(body) > MAX_DOCUMENT:
        raise AuthError("the identity provider's answer is too large")
    doc = json.loads(body)
    if not isinstance(doc, dict):
        raise AuthError("the identity provider's answer is not a JSON object")
    return doc


def fetch_userinfo(url: str, token: str, timeout: float = 10) -> dict:
    """GET the provider's userinfo endpoint (OpenID Connect Core 5.3) with an
    access token as the bearer, and read the JSON object answered."""
    if not url.startswith("https://") and not url.startswith("http://localhost"):
        raise AuthError("the identity provider's userinfo endpoint is not https")
    request = urllib.request.Request(
        url, headers={"Accept": "application/json", "Authorization": f"Bearer {token}"}
    )
    with httpsafe.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_DOCUMENT + 1)
    if len(body) > MAX_DOCUMENT:
        raise AuthError("the identity provider's answer is too large")
    doc = json.loads(body)
    if not isinstance(doc, dict):
        raise AuthError("the identity provider's answer is not a JSON object")
    return doc


@dataclass(frozen=True)
class OidcSettings:
    issuer: str
    # Who tokens for the tool interface must be issued for.
    audience: str
    # The web view's own registration with the provider.
    client_id: str = ""
    client_secret: str = ""
    # Which claim names the person. It must match the names used for owners, approvers and people.
    principal_claim: str = "email"
    public_url: str = "http://localhost:8080"
    mcp_url: str = "http://localhost:8000/mcp"
    session_secret: str = ""
    # Clients registered at the provider for agents (STACK 16). A token
    # issued to one of them, for a person, is that client acting for that
    # person: never the person's own sign-in.
    agent_clients: tuple[str, ...] = ()
    # Clients registered for a person's own sign-in on the command line
    # (`pallas login`, STACK 20). A token issued to one is that person's.
    cli_clients: tuple[str, ...] = ()

    @classmethod
    def from_env(cls, environ=os.environ) -> OidcSettings:
        def need(name: str) -> str:
            value = environ.get(name)
            if not value:
                raise SystemExit(f"{name} is not set; sign-in needs it")
            return value

        return cls(
            issuer=need("PALLAS_OIDC_ISSUER").rstrip("/"),
            audience=need("PALLAS_OIDC_AUDIENCE"),
            client_id=environ.get("PALLAS_OIDC_CLIENT_ID", ""),
            client_secret=environ.get("PALLAS_OIDC_CLIENT_SECRET", ""),
            principal_claim=environ.get("PALLAS_OIDC_PRINCIPAL_CLAIM", "email"),
            public_url=environ.get("PALLAS_PUBLIC_URL", "http://localhost:8080").rstrip("/"),
            mcp_url=environ.get("PALLAS_MCP_URL", "http://localhost:8000/mcp"),
            session_secret=environ.get("PALLAS_SESSION_SECRET", ""),
            agent_clients=tuple(
                c.strip()
                for c in environ.get("PALLAS_OIDC_AGENT_CLIENTS", "").split(",")
                if c.strip()
            ),
            cli_clients=tuple(
                c.strip()
                for c in environ.get("PALLAS_OIDC_CLI_CLIENTS", "").split(",")
                if c.strip()
            ),
        )


class OidcVerifier:
    def __init__(
        self,
        settings: OidcSettings,
        fetch: Callable[[str], dict] = fetch_json,
        leeway: float = 30,
        clock: Callable[[], float] = time.monotonic,
        cooldown: float = REFRESH_COOLDOWN,
        userinfo: Callable[[str, str], dict] = fetch_userinfo,
        wall: Callable[[], float] = time.time,
    ):
        self.settings, self._fetch, self._leeway = settings, fetch, leeway
        self._clock, self._cooldown = clock, cooldown
        self._userinfo, self._wall = userinfo, wall
        # Who an access token without the principal claim is for, as the
        # userinfo endpoint said: by a hash of the token (never the token),
        # with the token's expiry.
        self._who: dict[str, tuple[float, str]] = {}
        self._who_lock = threading.Lock()
        self._config: dict | None = None
        self._keys: dict[str, jwt.PyJWK] = {}
        # One read of the provider at a time; a caller who waited on another
        # caller's read uses what it found rather than reading again.
        self._lock = threading.RLock()
        self._next_config_try = self._next_keys_read = float("-inf")

    def _wait(self, ok: bool) -> float:
        return self._clock() + (self._cooldown if ok else min(self._cooldown, RETRY_AFTER_FAILURE))

    def config(self) -> dict:
        """The provider's published configuration. A failed read is not
        tried again until the cooldown has passed."""
        if self._config is not None:
            return self._config
        with self._lock:
            if self._config is None:
                if self._clock() < self._next_config_try:
                    raise AuthError("the identity provider could not be reached; try again later")
                self._next_config_try = self._wait(False)
                try:
                    doc = self._fetch(f"{self.settings.issuer}/.well-known/openid-configuration")
                except AuthError:
                    raise
                except Exception:
                    raise AuthError("the identity provider could not be reached") from None
                if str(doc.get("issuer", "")).rstrip("/") != self.settings.issuer:
                    raise AuthError(
                        "the identity provider's configuration names a different issuer"
                    )
                if not str(doc.get("jwks_uri", "")).startswith("https://") and not str(
                    doc.get("jwks_uri", "")
                ).startswith("http://localhost"):
                    raise AuthError("the identity provider publishes no https key set")
                self._config = doc
        return self._config

    def _load_keys(self) -> None:
        """Read the provider's keys. Called holding the lock."""
        self._next_keys_read = self._wait(False)
        try:
            keys = self._fetch(self.config()["jwks_uri"]).get("keys", [])
        except AuthError:
            raise
        except Exception:
            raise AuthError("the identity provider's keys could not be read") from None
        found = {}
        for k in keys if isinstance(keys, list) else []:
            if not isinstance(k, dict) or not k.get("kid") or k.get("use", "sig") != "sig":
                continue
            try:
                found[k["kid"]] = jwt.PyJWK.from_dict(k)
            except jwt.PyJWTError:
                continue  # a key of a kind not used here
        self._keys = found
        self._next_keys_read = self._wait(True)

    def _key(self, kid: str | None) -> jwt.PyJWK:
        if not kid or not isinstance(kid, str) or len(kid) > 256:
            raise AuthError("the token does not say which key signed it")
        self.config()  # says so plainly if the provider cannot be reached
        if kid not in self._keys:
            # The provider may have rotated its keys: read them again, but
            # at most once a cooldown, and once however many ask at once.
            with self._lock:
                if kid not in self._keys and self._clock() >= self._next_keys_read:
                    self._load_keys()
        if kid not in self._keys:
            raise AuthError(
                "the token was signed with a key the identity provider does not publish"
            )
        return self._keys[kid]

    def verify(
        self, token: str, audience: str | list[str] | None = None, nonce: str | None = None
    ) -> dict:
        """The claims of a token this provider signed for us, or AuthError."""
        try:
            header = jwt.get_unverified_header(token)
        except jwt.PyJWTError:
            raise AuthError("that is not a signed token") from None
        if header.get("alg") not in ALGORITHMS:
            raise AuthError("the token uses a signing method that is not accepted")
        key = self._key(header.get("kid"))
        try:
            claims = jwt.decode(
                token,
                key.key,
                algorithms=[header["alg"]],
                audience=audience or self.settings.audience,
                issuer=[self.settings.issuer, self.settings.issuer + "/"],
                leeway=self._leeway,
                options={"require": ["exp", "iat", "iss", "aud"]},
            )
        except jwt.ExpiredSignatureError:
            raise AuthError("the token has expired") from None
        except jwt.InvalidAudienceError:
            raise AuthError("the token was not issued for this service") from None
        except jwt.InvalidIssuerError:
            raise AuthError("the token was not issued by the company's identity provider") from None
        except jwt.PyJWTError:
            raise AuthError("the token is not valid") from None
        if nonce is not None and claims.get("nonce") != nonce:
            raise AuthError("the sign-in response does not match the request")
        return claims

    def feed_reader(self, token: str) -> str:
        """Who a bearer token on a feed endpoint is for, and on no other.

        A person's token goes the way of every other: issued for
        PALLAS_OIDC_AUDIENCE, named by the principal claim. A service's token,
        got by the client-credentials grant, has no verified email and is
        issued for the client that asked for it (Pocket ID will issue it for
        no one else): such a token, signed and in date, is accepted here when
        its audience is that same client, and names `client:<client id>`.
        Either way, what it may read is the `reader:<feed>` role granted to
        that name."""
        try:
            claims = jwt.decode(token, options={"verify_signature": False})
        except jwt.PyJWTError:
            raise AuthError("that is not a signed token") from None
        if client := self_audienced_client(claims):
            # The same checks as any token, but for the audience it names.
            if self_audienced_client(self.verify(token, audience=client)) != client:
                raise AuthError("the token was not issued for this service")
            return f"client:{client}"
        who = self.principal(self.verify(token))
        if who.startswith("client:"):
            raise AuthError("a person's token cannot name a service client")
        return who

    def agent_token(self, token: str) -> tuple[dict, str, str | None]:
        """The claims of a token on the tool interface, the person it acts
        for, and the agent carrying it (STACK 16).

        A token is accepted when it is issued for PALLAS_OIDC_AUDIENCE, as
        always, or for one of PALLAS_OIDC_AGENT_CLIENTS and to that same
        client: a provider that puts the asking client in `aud`, as Pocket ID
        does, issues an agent client's tokens for that client alone. Either
        way the token must name a person; a client's own token, got with no
        person signed in, is refused. The agent is the `act` claim's subject
        where the provider sends one (RFC 8693), and otherwise the client the
        token was issued to. A provider that leaves the principal claim out
        of its access tokens, as Pocket ID does, is asked by its userinfo
        endpoint (STACK 18). Only standard claims and endpoints are used, so
        any OpenID Connect provider will do."""
        agents = list(self.settings.agent_clients)
        claims = self.verify(token, audience=[self.settings.audience, *agents])
        client = claims.get("azp") or claims.get("client_id")
        client = client.strip() if isinstance(client, str) and client.strip() else None
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
        if self.settings.audience not in audiences:
            # Accepted only for an agent client: it must be the one asking.
            if client is None or client not in agents or client not in audiences:
                raise AuthError("the token was not issued to the agent client it is for")
        if client is not None and claims.get("sub") in (client, f"client-{client}"):
            raise AuthError("a client's own token does not act for a person")
        who = self._person(token, claims)
        if who.startswith("client:"):
            raise AuthError("a person's token cannot name a service client")
        act = claims.get("act")
        actor = act.get("sub") if isinstance(act, dict) else None
        agent = actor.strip() if isinstance(actor, str) and actor.strip() else client
        return claims, who, agent

    def cli_token(self, token: str) -> tuple[dict, str, str | None]:
        """The claims of a token given to the command line, the person it is
        for, and the agent carrying it, if one is (STACK 20).

        A token issued to an agent client, or carrying `act`, is read as on
        the tool interface: an agent acting for its person. Any other must
        be the person's own: issued for PALLAS_OIDC_AUDIENCE, or for one of
        PALLAS_OIDC_CLI_CLIENTS and to that same client, as `pallas login`
        gets one. A client's own token is refused either way."""
        agents, clis = list(self.settings.agent_clients), list(self.settings.cli_clients)
        claims = self.verify(token, audience=[self.settings.audience, *agents, *clis])
        client = claims.get("azp") or claims.get("client_id")
        client = client.strip() if isinstance(client, str) and client.strip() else None
        if claims.get("act") or client in agents:
            return self.agent_token(token)
        aud = claims.get("aud")
        audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
        if self.settings.audience not in audiences:
            if client is None or client not in clis or client not in audiences:
                raise AuthError("the token was not issued to the sign-in client it is for")
        if client is not None and claims.get("sub") in (client, f"client-{client}"):
            raise AuthError("a client's own token does not act for a person")
        who = self._person(token, claims)
        if who.startswith("client:"):
            raise AuthError("a person's token cannot name a service client")
        return claims, who, None

    def _person(self, token: str, claims: dict) -> str:
        """Who a verified access token is for: by its own principal claim
        where it carries one, else by the provider's userinfo endpoint,
        asked with the token, whose `sub` must be the token's."""
        claim = self.settings.principal_claim
        own = claims.get(claim)
        if isinstance(own, str) and own.strip():
            return self.principal(claims)
        key = hashlib.sha256(token.encode()).hexdigest()
        now = self._wall()
        with self._who_lock:
            held = self._who.get(key)
        if held is not None and held[0] > now:
            return held[1]
        sub = claims.get("sub")
        if not isinstance(sub, str) or not sub:
            raise AuthError(f"the token has no {claim} claim to say who it is for")
        endpoint = str(self.config().get("userinfo_endpoint", ""))
        if not endpoint:
            raise AuthError(f"the token has no {claim} claim to say who it is for")
        if not endpoint.startswith("https://") and not endpoint.startswith("http://localhost"):
            raise AuthError("the identity provider's userinfo endpoint is not https")
        try:
            info = self._userinfo(endpoint, token)
        except AuthError:
            raise
        except urllib.error.HTTPError as e:
            raise AuthError(
                f"the identity provider's userinfo endpoint refused the token (HTTP {e.code})"
            ) from None
        except Exception as e:
            raise AuthError(
                f"the identity provider's userinfo endpoint could not be asked ({type(e).__name__})"
            ) from None
        if info.get("sub") != sub:
            raise AuthError("the identity provider's userinfo is for someone else")
        who = self.principal({claim: info.get(claim), "email_verified": info.get("email_verified")})
        exp = claims.get("exp")
        until = float(exp) if isinstance(exp, int | float) else now
        with self._who_lock:
            for k in [k for k, (t, _) in self._who.items() if t <= now]:
                del self._who[k]
            while len(self._who) >= USERINFO_CACHE:
                del self._who[next(iter(self._who))]
            self._who[key] = (until, who)
        return who

    def principal(self, claims: dict) -> str:
        """Who the token is for, by the configured claim."""
        claim = self.settings.principal_claim
        who = claims.get(claim)
        if not isinstance(who, str) or not who.strip():
            raise AuthError(f"the token has no {claim} claim to say who it is for")
        if claim == "email" and claims.get("email_verified") is False:
            raise AuthError("the identity provider has not verified that email address")
        return who.strip()


def has_verified_email(claims: dict) -> bool:
    email = claims.get("email")
    return (
        isinstance(email, str) and bool(email.strip()) and claims.get("email_verified") is not False
    )


def self_audienced_client(claims: dict) -> str | None:
    """The client a service's own token is for: one with no verified email,
    naming a client (`client_id`, or `azp`) that is also its audience."""
    if has_verified_email(claims):
        return None
    client = claims.get("client_id") or claims.get("azp")
    if not isinstance(client, str) or not client.strip():
        return None
    aud = claims.get("aud")
    audiences = [aud] if isinstance(aud, str) else aud if isinstance(aud, list) else []
    return client if client in audiences else None


class ClientCredentials:
    """A token for Pallas itself, as a client of the identity provider, by the
    client-credentials grant (RFC 6749 4.4): the one it reads another
    service's feeds with. The token endpoint is the provider's own, from its
    published configuration; the secret is sent in the request's body
    (client_secret_post). A token is kept until a minute before it expires,
    then another is asked for. Neither the secret nor a token is ever put in
    an error."""

    def __init__(
        self,
        issuer: str,
        client_id: str,
        client_secret: str,
        fetch: Callable[[str], dict] | None = None,
        post: Callable[[str, dict], dict] | None = None,
        clock: Callable[[], float] = time.time,
        margin: float = 60.0,
    ):
        settings = OidcSettings(issuer=issuer.rstrip("/"), audience="")
        self._provider = OidcVerifier(settings, fetch or fetch_json)
        self.client_id, self._secret = client_id, client_secret
        self._post = post or post_form
        self._clock, self._margin = clock, margin
        self._token: str | None = None
        self._expires = float("-inf")
        self._lock = threading.Lock()

    def token(self) -> str:
        with self._lock:
            if self._token is None or self._clock() >= self._expires - self._margin:
                self._token, self._expires = self._mint()
            return self._token

    def _mint(self) -> tuple[str, float]:
        endpoint = str(self._provider.config().get("token_endpoint", ""))
        if not endpoint.startswith("https://") and not endpoint.startswith("http://localhost"):
            raise AuthError("the identity provider publishes no https token endpoint")
        fields = {
            "grant_type": "client_credentials",
            "client_id": self.client_id,
            "client_secret": self._secret,
        }
        now = self._clock()
        try:
            answer = self._post(endpoint, fields)
        except urllib.error.HTTPError as e:
            raise AuthError(
                f"the identity provider refused client {self.client_id} a token (HTTP {e.code})"
            ) from None
        except Exception as e:
            raise AuthError(
                f"the identity provider could not be asked for a token ({type(e).__name__})"
            ) from None
        token = answer.get("access_token") if isinstance(answer, dict) else None
        if not isinstance(token, str) or not token:
            raise AuthError("the identity provider's answer has no access token")
        try:
            exp = jwt.decode(token, options={"verify_signature": False}).get("exp")
        except jwt.PyJWTError:
            exp = None  # not a JWT: what the answer says of its life is all there is
        if not isinstance(exp, int | float):
            lifetime = answer.get("expires_in")
            exp = now + (float(lifetime) if isinstance(lifetime, int | float) else 0)
        return token, float(exp)


def post_form(url: str, fields: dict, timeout: float = 10) -> dict:
    """POST a form and read the JSON object answered."""
    data = urllib.parse.urlencode(fields).encode()
    request = urllib.request.Request(url, data=data, headers={"Accept": "application/json"})
    with httpsafe.urlopen(request, timeout=timeout) as response:
        body = response.read(MAX_DOCUMENT + 1)
    if len(body) > MAX_DOCUMENT:
        raise AuthError("the identity provider's answer is too large")
    doc = json.loads(body)
    if not isinstance(doc, dict):
        raise AuthError("the identity provider's answer is not a JSON object")
    return doc


def transport_security(settings: OidcSettings):
    """Which Host headers the tool interface answers to: the public address
    it is published at, and this machine. Anything else is turned away, which
    stops a web page from reaching it through a name of its own."""
    from urllib.parse import urlparse

    from mcp.server.transport_security import TransportSecuritySettings

    public = urlparse(settings.mcp_url)
    hosts = ["127.0.0.1:*", "localhost:*", "[::1]:*"]
    if public.hostname and public.hostname not in ("127.0.0.1", "localhost", "::1"):
        hosts += [public.netloc, f"{public.hostname}:*"]
    return TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=hosts,
        allowed_origins=[
            f"{public.scheme}://{public.netloc}",
            "http://127.0.0.1:*",
            "http://localhost:*",
            "http://[::1]:*",
        ],
    )


class McpTokenVerifier:
    """Checks the bearer token on a tool-interface request."""

    def __init__(self, verifier: OidcVerifier):
        self._verifier = verifier

    async def verify_token(self, token: str):
        from anyio import to_thread
        from mcp.server.auth.provider import AccessToken

        try:
            # Reading the provider's keys waits on the network: never on the
            # event loop that serves every other request.
            claims, subject, agent = await to_thread.run_sync(self._verifier.agent_token, token)
        except AuthError:
            return None
        scope = claims.get("scope") or claims.get("scp") or ""
        return AccessToken(
            token=token,
            # The agent carrying the token, recorded with each entry it writes.
            client_id=agent or "unknown",
            scopes=scope.split() if isinstance(scope, str) else list(scope),
            expires_at=int(claims["exp"]),
            resource=self._verifier.settings.mcp_url,
            subject=subject,
            claims=claims,
        )
