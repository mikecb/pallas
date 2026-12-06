"""The directory connector (STACK 8): who works here, in which unit, and
under whom, read from the company's identity provider.

Each directory reads every user and gives Pallas the people who are active,
as `import_people` takes them: email, name, unit and manager. Someone the
directory no longer lists as active is someone who has left, and
`import_people` ends them. Which attribute is the unit is the directory's
department, which is what each product calls it; Google Workspace falls
back to the organisational unit. Someone with none is put in `NO_UNIT`,
which no audience names, and counted so that it can be fixed at the source.

- `EntraDirectory`: Microsoft Graph, `GET /v1.0/users` with the manager
  expanded. Needs an app registration with `User.Read.All` (application).
- `GoogleDirectory`: the Admin SDK Directory API, `GET
  /admin/directory/v1/users`. Needs a service account with domain-wide
  delegation for `admin.directory.user.readonly`, acting as an admin.
- `OktaDirectory`: the Users API, `GET /api/v1/users`. Needs an API token
  (or an OAuth token with `okta.users.read`).

A directory decides nothing: it does not say who is in which audience, who
may approve what, or who holds a role. Those stay with Pallas."""

from __future__ import annotations

import hashlib
import json
import re
import urllib.parse
from collections.abc import Callable, Iterator, Mapping
from typing import Any

from ..model import PallasError, Principal
from . import (
    Http,
    Response,
    Transport,
    entra_token,
    google_token,
    load_google_key,
    next_page,
)

NO_UNIT = "(no unit)"


class Directory:
    name = "directory"

    @classmethod
    def from_env(
        cls, env: Mapping[str, str], transport: Transport | None = None
    ) -> Directory:  # pragma: no cover - each has its own
        raise NotImplementedError

    def users(self) -> Iterator[dict[str, Any]]:  # pragma: no cover - each has its own
        raise NotImplementedError

    def person(self, user: dict[str, Any], by_id: dict[str, str]) -> dict[str, Any] | str:
        """The person a user record describes, or why it is left out."""
        raise NotImplementedError  # pragma: no cover

    def read(self) -> dict[str, Any]:
        """Every active person, and a count of the users left out and why."""
        users = list(self.users())
        by_id = self._ids(users)
        people: dict[str, dict[str, Any]] = {}
        skipped: dict[str, int] = {}
        for u in users:
            p = self.person(u, by_id)
            if isinstance(p, str):
                skipped[p] = skipped.get(p, 0) + 1
                continue
            p["email"] = p["email"].strip().lower()
            if p["email"] in people:
                skipped["duplicate email"] = skipped.get("duplicate email", 0) + 1
                continue
            p["unit"] = (p.get("unit") or "").strip() or NO_UNIT
            p["manager"] = (p.get("manager") or "").strip().lower() or None
            people[p["email"]] = p
        ordered = [people[e] for e in sorted(people)]
        return {
            "directory": self.name,
            "people": ordered,
            "skipped": dict(sorted(skipped.items())),
            "no_unit": [p["email"] for p in ordered if p["unit"] == NO_UNIT],
        }

    def _ids(self, users: list[dict[str, Any]]) -> dict[str, str]:
        """The directory's own id of each user, to their email, for managers
        named by id."""
        return {}


def _next_link(r: Response) -> str | None:
    """The next page from an RFC 8288 Link header, as Okta pages."""
    for part in r.headers.get("link", "").split(","):
        m = re.match(r'\s*<([^>]+)>\s*;\s*rel="?next"?', part)
        if m:
            return m.group(1)
    return None


class EntraDirectory(Directory):
    """Microsoft Entra ID, through Microsoft Graph."""

    name = "entra"
    GRAPH = "https://graph.microsoft.com/v1.0"
    FIELDS = "id,displayName,mail,userPrincipalName,department,accountEnabled,userType"

    def __init__(self, token: Callable[[], str], transport: Transport | None = None):
        self.token, self.http = token, Http(transport)

    @classmethod
    def from_env(cls, env: Mapping[str, str], transport: Transport | None = None):
        need = ("PALLAS_ENTRA_TENANT", "PALLAS_ENTRA_CLIENT_ID", "PALLAS_ENTRA_CLIENT_SECRET")
        _need(env, need)
        token = entra_token(Http(transport), *(env[n] for n in need))
        return cls(token, transport)

    def users(self) -> Iterator[dict[str, Any]]:
        query = urllib.parse.urlencode(
            {
                "$select": self.FIELDS,
                "$expand": "manager($select=id,mail,userPrincipalName)",
                "$top": "100",
            },
            safe="$(),=",
        )
        url: str | None = f"{self.GRAPH}/users?{query}"
        while url:
            page = self.http.get_json(url, token=self.token)
            yield from page.get("value", [])
            url = next_page(url, page.get("@odata.nextLink"))

    def person(self, u: dict[str, Any], by_id: dict[str, str]) -> dict[str, Any] | str:
        if u.get("accountEnabled") is False:
            return "disabled"
        if (u.get("userType") or "Member") != "Member":
            return "guest"
        email = u.get("mail") or u.get("userPrincipalName")
        if not email or "@" not in email:
            return "no email"
        m = u.get("manager") or {}
        return {
            "email": email,
            "name": u.get("displayName") or email,
            "unit": u.get("department"),
            "manager": m.get("mail") or m.get("userPrincipalName"),
        }


class GoogleDirectory(Directory):
    """Google Workspace, through the Admin SDK Directory API."""

    name = "google"
    API = "https://admin.googleapis.com/admin/directory/v1/users"
    SCOPE = "https://www.googleapis.com/auth/admin.directory.user.readonly"

    def __init__(
        self,
        token: Callable[[], str],
        transport: Transport | None = None,
        customer: str = "my_customer",
    ):
        self.token, self.http, self.customer = token, Http(transport), customer

    @classmethod
    def from_env(cls, env: Mapping[str, str], transport: Transport | None = None):
        _need(env, ("PALLAS_GOOGLE_CREDENTIALS", "PALLAS_GOOGLE_ADMIN"))
        key = load_google_key(env["PALLAS_GOOGLE_CREDENTIALS"])
        token = google_token(Http(transport), key, [cls.SCOPE], subject=env["PALLAS_GOOGLE_ADMIN"])
        return cls(token, transport, env.get("PALLAS_GOOGLE_CUSTOMER", "my_customer"))

    def users(self) -> Iterator[dict[str, Any]]:
        params = {"customer": self.customer, "maxResults": "500", "orderBy": "email"}
        while True:
            url = f"{self.API}?{urllib.parse.urlencode(params)}"
            page = self.http.get_json(url, token=self.token)
            yield from page.get("users", [])
            if not page.get("nextPageToken"):
                return
            params["pageToken"] = page["nextPageToken"]

    def person(self, u: dict[str, Any], by_id: dict[str, str]) -> dict[str, Any] | str:
        if u.get("suspended") or u.get("archived"):
            return "suspended"
        email = u.get("primaryEmail")
        if not email:
            return "no email"
        orgs = u.get("organizations") or []
        org = next((o for o in orgs if o.get("primary")), orgs[0] if orgs else {})
        unit = org.get("department") or (u.get("orgUnitPath") or "").strip("/") or None
        manager = next(
            (r.get("value") for r in u.get("relations") or [] if r.get("type") == "manager"), None
        )
        return {
            "email": email,
            "name": (u.get("name") or {}).get("fullName") or email,
            "unit": unit,
            "manager": manager if manager and "@" in manager else None,
        }


class OktaDirectory(Directory):
    """Okta, through the Users API."""

    name = "okta"
    # STAGED users have not been activated; DEPROVISIONED and SUSPENDED have
    # been turned off. Okta does not list DEPROVISIONED users by default.
    INACTIVE = {"STAGED", "DEPROVISIONED", "SUSPENDED"}

    def __init__(
        self, base_url: str, token: str, transport: Transport | None = None, scheme: str = "SSWS"
    ):
        self.base, self.http = base_url.rstrip("/"), Http(transport)
        self.auth = f"{scheme} {token}"

    @classmethod
    def from_env(cls, env: Mapping[str, str], transport: Transport | None = None):
        _need(env, ("PALLAS_OKTA_URL", "PALLAS_OKTA_TOKEN"))
        return cls(env["PALLAS_OKTA_URL"], env["PALLAS_OKTA_TOKEN"], transport)

    def users(self) -> Iterator[dict[str, Any]]:
        url: str | None = f"{self.base}/api/v1/users?limit=200"
        while url:
            r = self.http.get_ok(url, {"Authorization": self.auth, "Accept": "application/json"})
            yield from r.json()
            url = next_page(url, _next_link(r))

    def _ids(self, users: list[dict[str, Any]]) -> dict[str, str]:
        out = {}
        for u in users:
            prof = u.get("profile") or {}
            if prof.get("email"):
                for k in (u.get("id"), (prof.get("login") or "").lower()):
                    if k:
                        out[k] = prof["email"]
        return out

    def person(self, u: dict[str, Any], by_id: dict[str, str]) -> dict[str, Any] | str:
        if u.get("status") in self.INACTIVE:
            return "inactive"
        prof = u.get("profile") or {}
        email = prof.get("email")
        if not email:
            return "no email"
        name = prof.get("displayName") or " ".join(
            x for x in (prof.get("firstName"), prof.get("lastName")) if x
        )
        # managerId is free text in Okta's profile: the manager's Okta id,
        # their login, or their email, as the company populates it.
        ref = (prof.get("managerId") or "").strip()
        manager = ref and (
            by_id.get(ref) or by_id.get(ref.lower()) or (ref if "@" in ref else None)
        )
        return {
            "email": email,
            "name": name or email,
            "unit": prof.get("department"),
            "manager": manager,
        }


DIRECTORIES: dict[str, type[Directory]] = {
    "entra": EntraDirectory,
    "google": GoogleDirectory,
    "okta": OktaDirectory,
}


def from_env(env: Mapping[str, str], transport: Transport | None = None) -> Directory:
    """The directory `PALLAS_DIRECTORY` names, configured from the rest."""
    which = env.get("PALLAS_DIRECTORY", "")
    if which not in DIRECTORIES:
        raise PallasError("invalid_input", f"PALLAS_DIRECTORY is one of {', '.join(DIRECTORIES)}")
    return DIRECTORIES[which].from_env(env, transport)


def _need(env: Mapping[str, str], names: tuple[str, ...]) -> None:
    if missing := [n for n in names if not env.get(n)]:
        raise PallasError("invalid_input", f"set {', '.join(missing)}")


def sync(service: Any, principal: Principal, directory: Directory) -> dict[str, Any]:
    """Make Pallas's people match the directory. Nothing is written when
    nothing changed."""
    read = directory.read()
    if not read["people"]:
        # An empty answer is far likelier a fault than everyone leaving.
        raise PallasError("unavailable", f"{directory.name} listed no active people")
    with service.store.reader() as r:
        have = dict(r.list("person"))
    digest = hashlib.sha256(
        json.dumps([read["people"], have], sort_keys=True, default=str).encode()
    ).hexdigest()[:16]
    result = service.import_people(
        principal,
        read["people"],
        f"Read from {directory.name}: {len(read['people'])} active people",
        f"directory:{directory.name}:{digest}",
    )
    return result | {k: read[k] for k in ("directory", "skipped", "no_unit")}
