"""The command line, where a deployment asks for a token (STACK 20)."""

import time
from argparse import Namespace

import pytest

from pallas import cli, clisignin
from pallas.auth import AuthError, OidcSettings
from tests.conftest import TEST_DSN, fresh_store
from tests.idp import ISSUER, Idp, verifier


@pytest.fixture(scope="module")
def idp():
    return Idp()


def v(idp):
    return verifier(idp, agent_clients=("claude-laptop",), cli_clients=("pallas-cli",))


def own(idp, ago=60, **claims) -> str:
    """What `pallas login` gets: the person's claims, for the sign-in client."""
    base = {"aud": ["pallas-cli"], "azp": "pallas-cli", "sub": "u-gia", "email": "gia"}
    return idp.token(**(base | {"auth_time": int(time.time() - ago)} | claims))


def laptop(idp, **claims) -> str:
    base = {"aud": ["claude-laptop"], "azp": "claude-laptop", "sub": "u-gia", "email": "gia"}
    return idp.token(**(base | claims))


def test_the_mode_comes_from_the_environment():
    assert not clisignin.required({})
    assert not clisignin.required({"PALLAS_CLI_SIGN_IN": "as"})
    assert clisignin.required({"PALLAS_CLI_SIGN_IN": " Token "})
    with pytest.raises(SystemExit):
        clisignin.required({"PALLAS_CLI_SIGN_IN": "yes"})
    env = {"PALLAS_OIDC_ISSUER": ISSUER, "PALLAS_OIDC_AUDIENCE": "pallas"}
    s = OidcSettings.from_env(env | {"PALLAS_OIDC_CLI_CLIENTS": "pallas-cli, ,x"})
    assert s.cli_clients == ("pallas-cli", "x")


def test_the_token_must_name_who_the_command_names(idp):
    signed = clisignin.check("map", ["gia"], own(idp), v(idp))
    assert signed == clisignin.SignedIn(who="gia", agent=None)
    assert clisignin.check("map", ["GIA"], own(idp), v(idp)).who == "gia"
    with pytest.raises(AuthError, match="signed in as gia, not omar"):
        clisignin.check("map", ["gia", "omar"], own(idp), v(idp))
    # A token made out to Pallas itself is the person's too.
    assert clisignin.check("map", ["gia"], own(idp, aud="pallas", azp="web"), v(idp)).who == "gia"


def test_only_a_listed_sign_in_client_may_hold_a_persons_token(idp):
    with pytest.raises(AuthError, match="not issued for this service"):
        clisignin.check("map", ["gia"], own(idp, aud=["other"], azp="other"), v(idp))
    with pytest.raises(AuthError, match="sign-in client it is for"):
        clisignin.check("map", ["gia"], own(idp, azp="other"), v(idp))
    with pytest.raises(AuthError, match="does not act for a person"):
        clisignin.check("map", ["gia"], own(idp, sub="pallas-cli", email=None), v(idp))


def test_an_agents_token_acts_as_its_agent_and_never_in_person(idp):
    signed = clisignin.check("map", ["gia"], laptop(idp), v(idp))
    assert signed == clisignin.SignedIn(who="gia", agent="claude-laptop")
    with pytest.raises(AuthError, match="only a person commits it"):
        clisignin.check("approve", ["gia"], laptop(idp, auth_time=int(time.time())), v(idp))
    args = Namespace(as_="gia", agent="claude-laptop")
    assert cli._who(args, human=True).human is False
    assert cli._person(args).agent == "claude-laptop"


def test_in_person_commands_need_a_recent_sign_in(idp):
    assert clisignin.check("grant-role", ["gia"], own(idp, ago=60), v(idp)).agent is None
    with pytest.raises(AuthError, match="last 15 minutes"):
        clisignin.check("grant-role", ["gia"], own(idp, ago=16 * 60), v(idp))
    with pytest.raises(AuthError, match="last 15 minutes"):
        clisignin.check("grant-role", ["gia"], own(idp, auth_time=None), v(idp))
    # Not kept for a person in person: an older sign-in will do.
    assert clisignin.check("map", ["gia"], own(idp, ago=3600), v(idp)).who == "gia"


def test_the_command_line_asks_for_the_token_only_where_the_deployment_does(
    idp, monkeypatch, tmp_path, capsys
):
    fresh_store()
    monkeypatch.setenv("PALLAS_DATABASE_URL", TEST_DSN)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))
    monkeypatch.delenv("PALLAS_TOKEN", raising=False)
    monkeypatch.setattr(clisignin, "verifier_from_env", lambda: v(idp))
    monkeypatch.setenv("PALLAS_CLI_SIGN_IN", "token")
    with pytest.raises(SystemExit, match="run pallas login"):
        cli.main(["bootstrap", "--as", "gia", "--governance", "gia"])
    monkeypatch.setenv("PALLAS_TOKEN", own(idp, sub="u-omar", email="omar"))
    with pytest.raises(SystemExit, match="signed in as omar, not gia"):
        cli.main(["bootstrap", "--as", "gia", "--governance", "gia"])
    monkeypatch.setenv("PALLAS_TOKEN", own(idp))
    cli.main(["bootstrap", "--as", "gia", "--governance", "gia"])
    monkeypatch.setenv("PALLAS_TOKEN", laptop(idp))
    with pytest.raises(SystemExit, match="only a person commits it"):
        cli.main(
            ["grant-role", "--as", "gia", "--to", "omar", "--role", "audit", "--rationale", "r"]
        )
    # Commands that name no one are the platform's, as before.
    cli.main(["init-db"])
    # Without the setting, --as is trusted as before.
    monkeypatch.delenv("PALLAS_CLI_SIGN_IN")
    monkeypatch.delenv("PALLAS_TOKEN")
    cli.main(["grant-role", "--as", "gia", "--to", "omar", "--role", "audit", "--rationale", "r"])
    assert "audit" in capsys.readouterr().out
