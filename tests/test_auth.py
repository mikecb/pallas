"""Sign-in through the company identity provider, and the tools over HTTP."""

import asyncio
import time

import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from mcp.server.auth.middleware.auth_context import auth_context_var
from mcp.server.auth.middleware.bearer_auth import AuthenticatedUser
from mcp.server.auth.settings import AuthSettings
from starlette.testclient import TestClient

from pallas.auth import (
    REFRESH_COOLDOWN,
    AuthError,
    ClientCredentials,
    McpTokenVerifier,
    OidcSettings,
    OidcVerifier,
    transport_security,
)
from pallas.tools import JOB_TOOLS, ROLE_TOOLS, TIERS, build_server
from tests.idp import ISSUER, Idp, settings, verifier


@pytest.fixture(scope="module")
def idp():
    return Idp()


def refused(v, token, **kw) -> str:
    with pytest.raises(AuthError) as e:
        v.verify(token, **kw)
    return str(e.value)


def test_a_token_the_provider_signed_for_us_is_accepted(idp):
    v = verifier(idp)
    claims = v.verify(idp.token())
    assert v.principal(claims) == "gia" and claims["aud"] == "pallas"
    assert v.verify(idp.token(aud=["other", "pallas"]))["email"] == "gia"
    assert v.verify(idp.token(aud="web", nonce="n1"), audience="web", nonce="n1")["nonce"] == "n1"
    # The configuration and the keys are fetched once, not per token.
    assert len(idp.fetched) == 2


def test_tokens_that_cannot_be_trusted_are_refused(idp):
    v = verifier(idp)
    now = int(time.time())
    assert "not issued for this service" in refused(v, idp.token(aud="someone-else"))
    assert "expired" in refused(v, idp.token(exp=now - 3600))
    assert "identity provider" in refused(v, idp.token(iss="https://evil.example"))
    assert "does not match the request" in refused(v, idp.token(nonce="a"), nonce="b")
    assert "not a signed token" in refused(v, "not.a.token")
    # Signed by somebody else's key under our key's name.
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert "not valid" in refused(v, idp.token(key=stranger))
    assert "does not publish" in refused(v, idp.token(key=stranger, kid="unknown"))
    assert "which key" in refused(v, idp.token(kid=None))


def test_a_token_cannot_choose_a_weaker_signing_method(idp):
    v = verifier(idp)
    body = {"iss": ISSUER, "aud": "pallas", "email": "gia", "iat": int(time.time())}
    unsigned = jwt.encode(
        body | {"exp": int(time.time()) + 300}, None, algorithm="none", headers={"kid": idp.kid}
    )
    assert "signing method" in refused(v, unsigned)
    # The classic confusion: a shared-secret token "signed" with our public key.
    import hashlib
    import hmac

    public = idp.key.public_key().public_bytes(
        serialization.Encoding.PEM, serialization.PublicFormat.SubjectPublicKeyInfo
    )
    header = jwt.utils.base64url_encode(b'{"alg":"HS256","typ":"JWT","kid":"key-1"}').decode()
    claims = jwt.utils.base64url_encode(
        f'{{"iss":"{ISSUER}","aud":"pallas","email":"gia","iat":1,"exp":9999999999}}'.encode()
    ).decode()
    mac = jwt.utils.base64url_encode(
        hmac.new(public, f"{header}.{claims}".encode(), hashlib.sha256).digest()
    ).decode()
    assert "signing method" in refused(v, f"{header}.{claims}.{mac}")


def test_who_a_token_is_for(idp):
    v = verifier(idp)
    with pytest.raises(AuthError, match="no email claim"):
        v.principal({"sub": "123"})
    with pytest.raises(AuthError, match="not verified"):
        v.principal({"email": "gia", "email_verified": False})
    by_subject = verifier(idp, principal_claim="sub")
    assert by_subject.principal({"sub": "u-123", "email_verified": False}) == "u-123"


def test_key_rotation_is_picked_up_and_a_wrong_issuer_document_is_refused(idp):
    now = [0.0]
    v = OidcVerifier(settings(), fetch=idp.fetch, clock=lambda: now[0])
    v.verify(idp.token())
    rotated = Idp()
    rotated.kid = "key-2"
    v._fetch = rotated.fetch  # the provider now publishes a new key
    with pytest.raises(AuthError, match="does not publish"):  # not read again so soon
        v.verify(rotated.token())
    now[0] += REFRESH_COOLDOWN
    assert v.verify(rotated.token())["email"] == "gia"

    class Imposter(Idp):
        def fetch(self, url):
            return super().fetch(url) | {"issuer": "https://evil.example"}

    with pytest.raises(AuthError, match="different issuer"):
        verifier(Imposter()).verify(idp.token())


def test_settings_come_from_the_environment():
    env = {"PALLAS_OIDC_ISSUER": "https://id.example.test/", "PALLAS_OIDC_AUDIENCE": "pallas"}
    s = OidcSettings.from_env(env)
    assert s.issuer == "https://id.example.test" and s.principal_claim == "email"
    with pytest.raises(SystemExit, match="PALLAS_OIDC_AUDIENCE"):
        OidcSettings.from_env({"PALLAS_OIDC_ISSUER": "x"})


# --- the tool interface over HTTP ------------------------------------------------------


def http_server(service, idp):
    return build_server(
        service,
        token_verifier=McpTokenVerifier(verifier(idp)),
        auth=AuthSettings(
            issuer_url=ISSUER, resource_server_url=settings().mcp_url, validate_token_resource=True
        ),
    )


def test_the_bearer_token_decides_who_a_tool_call_is_made_as(idp, service):
    check = McpTokenVerifier(verifier(idp))
    token = asyncio.run(check.verify_token(idp.token(email="dana", scope="openid email")))
    assert token.subject == "dana" and token.scopes == ["openid", "email"]
    assert asyncio.run(check.verify_token(idp.token(aud="someone-else"))) is None
    assert asyncio.run(check.verify_token("garbage")) is None
    server = http_server(service, idp)

    async def call_as(access, name="whoami"):
        reset = auth_context_var.set(AuthenticatedUser(access) if access else None)
        try:
            result = await server.call_tool(name, {})
        finally:
            auth_context_var.reset(reset)
        content = result[0] if isinstance(result, tuple) else result
        return getattr(content, "content", content)[0].text

    # An agent's token names its person, and is never that person's own sign-in.
    assert '"id": "dana"' in asyncio.run(call_as(token)) and '"human": false' in asyncio.run(
        call_as(token)
    )
    gia = asyncio.run(check.verify_token(idp.token()))
    assert '"governance"' in asyncio.run(call_as(gia))
    with pytest.raises(Exception, match="not_signed_in"):
        asyncio.run(call_as(None))
    with pytest.raises(Exception, match="not_signed_in"):
        asyncio.run(call_as(None, "list_sources"))  # reading needs a sign-in too
    names = {t.name for t in asyncio.run(server.list_tools())}
    assert names == set(TIERS) - JOB_TOOLS - ROLE_TOOLS


def test_the_http_endpoint_turns_away_requests_without_a_valid_token(idp, service):
    server = http_server(service, idp)
    hello = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "initialize",
        "params": {
            "protocolVersion": "2025-06-18",
            "capabilities": {},
            "clientInfo": {"name": "test", "version": "0"},
        },
    }
    headers = {"Accept": "application/json, text/event-stream"}
    public = settings(mcp_url="https://governance.example.com/mcp")
    app = server.streamable_http_app(transport_security=transport_security(public))
    with TestClient(app, base_url="https://governance.example.com") as client:
        # A request that reached us under some other name is turned away.
        wrong_name = {"Host": "evil.example.net", "Authorization": f"Bearer {idp.token()}"}
        assert client.post("/mcp", json=hello, headers=headers | wrong_name).status_code == 421
        assert client.post("/mcp", json=hello, headers=headers).status_code == 401
        bad = client.post(
            "/mcp", json=hello, headers=headers | {"Authorization": f"Bearer {idp.token(aud='x')}"}
        )
        assert bad.status_code == 401 and "Bearer" in bad.headers.get("www-authenticate", "")
        good = client.post(
            "/mcp", json=hello, headers=headers | {"Authorization": f"Bearer {idp.token()}"}
        )
        assert good.status_code == 200


def test_made_up_key_ids_cannot_make_pallas_fetch_keys_again_and_again(idp):
    """Issue #29: each token naming an unknown key used to fetch the keys."""
    now = [0.0]
    v = OidcVerifier(settings(), fetch=idp.fetch, clock=lambda: now[0])
    v.verify(idp.token())
    before = len(idp.fetched)
    for n in range(200):
        with pytest.raises(AuthError):
            v.verify(idp.token(kid=f"made-up-{n}"))
    assert len(idp.fetched) == before  # within the cooldown: no fetch at all
    now[0] += REFRESH_COOLDOWN
    for n in range(200):
        with pytest.raises(AuthError):
            v.verify(idp.token(kid=f"later-{n}"))
    assert len(idp.fetched) == before + 1  # one read after it, however many ask
    assert v.verify(idp.token())["email"] == "gia"  # a real token still works
    with pytest.raises(AuthError, match="which key"):
        v.verify(idp.token(kid="k" * 300))


def test_concurrent_requests_for_an_unknown_key_share_one_fetch(idp):
    import threading

    gate = threading.Event()
    calls = []

    def slow(url):
        calls.append(url)
        if url.endswith("/keys"):
            gate.wait(2)
        return idp.fetch(url)

    v = OidcVerifier(settings(), fetch=slow)
    v.config()
    errors = []

    def attempt(n):
        try:
            v.verify(idp.token(kid=f"x{n}"))
        except AuthError as e:
            errors.append(e)

    threads = [threading.Thread(target=attempt, args=(n,)) for n in range(20)]
    for t in threads:
        t.start()
    gate.set()
    for t in threads:
        t.join()
    assert len(errors) == 20
    assert sum(1 for u in calls if u.endswith("/keys")) == 1


def test_a_provider_that_cannot_be_reached_is_retried_only_after_a_wait(idp):
    now = [0.0]
    down = []

    def failing(url):
        down.append(url)
        raise OSError("connection refused")

    v = OidcVerifier(settings(), fetch=failing, clock=lambda: now[0])
    for _ in range(50):
        with pytest.raises(AuthError, match="could not be reached"):
            v.verify(idp.token())
    assert len(down) == 1
    now[0] += 10
    v._fetch = idp.fetch
    assert v.verify(idp.token())["email"] == "gia"


def test_an_oversized_or_plain_http_answer_is_refused(monkeypatch):
    import io

    from pallas import auth

    class Body(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    monkeypatch.setattr(
        auth.httpsafe, "urlopen", lambda *a, **k: Body(b"{" + b" " * auth.MAX_DOCUMENT + b"}")
    )
    with pytest.raises(AuthError, match="too large"):
        auth.fetch_json("https://id.example.test/keys")
    monkeypatch.setattr(auth.httpsafe, "urlopen", lambda *a, **k: Body(b'{"keys": []}'))
    assert auth.fetch_json("https://id.example.test/keys") == {"keys": []}
    with pytest.raises(AuthError, match="not https"):
        auth.fetch_json("http://id.example.test/keys")


def test_userinfo_is_asked_with_the_token_as_bearer_and_its_answer_is_bounded(monkeypatch):
    import io

    from pallas import auth

    class Body(io.BytesIO):
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    sent = []

    def urlopen(request, timeout):
        sent.append(request)
        return Body(b'{"sub": "u-1", "email": "gia"}')

    monkeypatch.setattr(auth.httpsafe, "urlopen", urlopen)
    url = "https://id.example.test/userinfo"
    assert auth.fetch_userinfo(url, "tok") == {"sub": "u-1", "email": "gia"}
    assert sent[0].full_url == url and sent[0].get_method() == "GET"
    assert sent[0].get_header("Authorization") == "Bearer tok"
    monkeypatch.setattr(
        auth.httpsafe, "urlopen", lambda *a, **k: Body(b"{" + b" " * auth.MAX_DOCUMENT + b"}")
    )
    with pytest.raises(AuthError, match="too large"):
        auth.fetch_userinfo(url, "tok")
    with pytest.raises(AuthError, match="not https"):
        auth.fetch_userinfo("http://id.example.test/userinfo", "tok")


# --- services reading feeds, and Pallas reading Nomos ------------------------------------


def feed_refused(v, token) -> str:
    with pytest.raises(AuthError) as e:
        v.feed_reader(token)
    return str(e.value)


def test_a_service_token_issued_for_itself_names_its_client_on_a_feed_only(idp):
    v = verifier(idp)
    assert v.feed_reader(idp.service_token()) == "client:nomos-reader"
    assert v.feed_reader(idp.service_token(client_id=None, azp="nomos-reader")) == (
        "client:nomos-reader"
    )
    # It is not issued for PALLAS_OIDC_AUDIENCE, so nothing else takes it.
    assert "not issued for this service" in refused(v, idp.service_token())
    assert asyncio.run(McpTokenVerifier(v).verify_token(idp.service_token())) is None
    # Issued for some other client than the one it names: not a service's own.
    assert "not issued for this service" in feed_refused(v, idp.service_token(aud=["other"]))
    # Naming no client, it is read as a person's, and is not issued for us.
    assert "not issued for this service" in feed_refused(v, idp.service_token(client_id=None))
    assert "no email" in feed_refused(v, idp.service_token(client_id=None, aud="pallas"))
    now = int(time.time())
    assert "expired" in feed_refused(v, idp.service_token(exp=now - 3600))
    assert "identity provider" in feed_refused(v, idp.service_token(iss="https://evil.example"))
    stranger = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    assert "not valid" in feed_refused(v, idp.service_token(key=stranger))
    assert "not a signed token" in feed_refused(v, "garbage")


def test_a_person_token_on_a_feed_is_read_as_it_always_was(idp):
    v = verifier(idp)
    assert v.feed_reader(idp.token(email="svc-nomos")) == "svc-nomos"
    # A verified email makes it a person's, whatever client it names.
    person = idp.token(aud=["web"], client_id="web")
    assert "not issued for this service" in feed_refused(v, person)
    assert v.feed_reader(idp.token(aud=["pallas", "web"], client_id="web")) == "gia"
    # No person's name can pass for a service client's.
    assert "cannot name a service client" in feed_refused(v, idp.token(email="client:nomos"))


class TokenEndpoint:
    """The provider's token endpoint, issuing a token an hour long."""

    def __init__(self, idp, status=200):
        self.idp, self.status, self.asked = idp, status, []

    def __call__(self, url, fields):
        self.asked.append((url, fields))
        if self.status != 200:
            import io
            import urllib.error

            raise urllib.error.HTTPError(url, self.status, "no", {}, io.BytesIO())
        n = len(self.asked)
        exp = int(self.now) + 3600
        token = self.idp.service_token(client=fields["client_id"], iat=int(self.now), exp=exp)
        return {"access_token": token, "token_type": "Bearer", "expires_in": 3600, "n": n}


def test_pallas_gets_its_own_token_by_client_credentials_and_keeps_it(idp):
    endpoint = TokenEndpoint(idp)
    endpoint.now = now = 1_800_000_000.0
    clock = [now]
    cc = ClientCredentials(
        ISSUER,
        "pallas-reads-nomos",
        "s3cret",
        fetch=idp.fetch,
        post=endpoint,
        clock=lambda: clock[0],
    )
    first = cc.token()
    url, fields = endpoint.asked[0]
    assert url == f"{ISSUER}/token"
    assert fields == {
        "grant_type": "client_credentials",
        "client_id": "pallas-reads-nomos",
        "client_secret": "s3cret",
    }
    assert jwt.decode(first, options={"verify_signature": False})["client_id"] == (
        "pallas-reads-nomos"
    )
    # Kept until a minute before it expires.
    clock[0] = now + 3600 - 61
    assert cc.token() == first and len(endpoint.asked) == 1
    clock[0] = endpoint.now = now + 3600 - 60
    second = cc.token()
    assert second != first and len(endpoint.asked) == 2
    clock[0] = now + 3600 + 10
    assert cc.token() == second and len(endpoint.asked) == 2


def test_a_refused_client_says_so_without_its_secret(idp):
    cc = ClientCredentials(
        ISSUER, "pallas", "s3cret", fetch=idp.fetch, post=TokenEndpoint(idp, 401)
    )
    with pytest.raises(AuthError, match="refused client pallas a token \\(HTTP 401\\)") as e:
        cc.token()
    assert "s3cret" not in str(e.value)
    no_token = ClientCredentials(ISSUER, "pallas", "s", fetch=idp.fetch, post=lambda u, f: {})
    with pytest.raises(AuthError, match="no access token"):
        no_token.token()


def test_nomos_is_read_with_a_client_token_when_one_is_configured_else_the_static_one(
    idp, monkeypatch
):
    from pallas import auth, catalogfeed
    from pallas.model import PallasError

    endpoint = TokenEndpoint(idp)
    endpoint.now = time.time()
    monkeypatch.setattr(auth, "fetch_json", idp.fetch)
    monkeypatch.setattr(auth, "post_form", endpoint)
    monkeypatch.setattr(catalogfeed, "_CLIENTS", {})
    sent = []

    class Answer:
        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def read(self):
            return b'{"type": "end"}\n'

    def urlopen(request, timeout):
        sent.append(request.get_header("Authorization"))
        return Answer()

    monkeypatch.setattr(catalogfeed.httpsafe, "urlopen", urlopen)
    base = {"PALLAS_NOMOS_URL": "https://nomos.example.test", "PALLAS_NOMOS_TOKEN": "static"}
    assert catalogfeed.HttpFeed.from_env(base).snapshot() == [{"type": "end"}]
    assert sent == ["Bearer static"]

    client = base | {
        "PALLAS_OIDC_ISSUER": ISSUER,
        "PALLAS_NOMOS_CLIENT_ID": "pallas-reads-nomos",
        "PALLAS_NOMOS_CLIENT_SECRET": "s3cret",
    }
    catalogfeed.HttpFeed.from_env(client).snapshot()
    catalogfeed.HttpFeed.from_env(client, "control-results").changes("c1")
    minted = sent[1].removeprefix("Bearer ")
    assert jwt.decode(minted, options={"verify_signature": False})["sub"] == (
        "client-pallas-reads-nomos"
    )
    # One token for both feeds and every tick, not one a request.
    assert sent[2] == sent[1] and len(endpoint.asked) == 1
    with pytest.raises(PallasError, match="or neither"):
        catalogfeed.nomos_token(base | {"PALLAS_NOMOS_CLIENT_ID": "x"})
    with pytest.raises(PallasError, match="PALLAS_OIDC_ISSUER"):
        catalogfeed.nomos_token({k: v for k, v in client.items() if k != "PALLAS_OIDC_ISSUER"})
    assert catalogfeed.nomos_token({}) is None
