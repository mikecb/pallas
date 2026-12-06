"""The base of the service's mixins.

`Service` is put together from mixins, one to an area, and each calls
methods the others define: `self._require` from `ControlsMixin`,
`self.create_job` from `JobsMixin`, and so on. A type checker reading one
mixin alone cannot see them. To it, `Mixin` says that `store` is the
service's store and that any other attribute of `self` is one a sibling
defines. Everything else is checked as usual."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from .store import Store


class Mixin:
    if TYPE_CHECKING:
        store: Store

        def __getattr__(self, name: str) -> Any: ...
