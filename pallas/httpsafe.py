"""Opening URLs, with redirects that cannot carry a credential elsewhere.

urllib follows a redirect with the same headers, wherever it goes: an
`Authorization` header sent to one host goes on to any host that host
redirects to, and an https request can be redirected to plain http. Every
request Pallas makes to a service outside it goes through `urlopen` here
instead, which:
- refuses a redirect from https to anything but https;
- drops `Authorization`, `Cookie` and `Proxy-Authorization` when a redirect
  leaves the scheme, host and port the request was sent to."""

from __future__ import annotations

import urllib.error
import urllib.parse
import urllib.request
from typing import Any

CREDENTIALS = frozenset({"authorization", "cookie", "proxy-authorization"})


def origin(url: str) -> tuple[str, str, int | None]:
    """Scheme, host and port, with the scheme's default port filled in."""
    u = urllib.parse.urlsplit(url)
    port = u.port or {"https": 443, "http": 80}.get(u.scheme)
    return u.scheme, (u.hostname or "").lower(), port


class SafeRedirects(urllib.request.HTTPRedirectHandler):
    def redirect_request(
        self,
        req: urllib.request.Request,
        fp: Any,
        code: int,
        msg: str,
        headers: Any,
        newurl: str,
    ) -> urllib.request.Request | None:
        before, after = origin(req.full_url), origin(urllib.parse.urljoin(req.full_url, newurl))
        if before[0] == "https" and after[0] != "https":
            raise urllib.error.URLError(
                f"refused a redirect from https to {after[0] or 'no scheme'} ({after[1]})"
            )
        new = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new is not None and after != before:
            for name in [h for h in new.headers if h.lower() in CREDENTIALS]:
                del new.headers[name]
            for name in [h for h in new.unredirected_hdrs if h.lower() in CREDENTIALS]:
                del new.unredirected_hdrs[name]
        return new


_OPENER = urllib.request.build_opener(SafeRedirects)


def urlopen(request: urllib.request.Request | str, timeout: float) -> Any:
    """`urllib.request.urlopen`, with the redirects above."""
    return _OPENER.open(request, timeout=timeout)
