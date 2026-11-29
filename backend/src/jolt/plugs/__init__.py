"""Smart plugs jolt can switch, one adapter per kind.

An adapter is a module that provides a pydantic model of its settings (the ``[devices.plug]``
table, less ``kind``) and a ``build`` function that turns them into a :class:`Plug`. It is listed
in :data:`ADAPTERS` under the ``kind`` a configuration names it by. Adapters talk to their plugs
on the local network, so jolt keeps working when the internet does not.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from pydantic import BaseModel


class Plug(Protocol):
    """A plug that can be read and switched."""

    async def state(self) -> bool | None:
        """Whether it is on; None when it cannot be reached."""

    async def switch(self, on: bool) -> bool:
        """Switch it on or off; whether the plug took the command."""


@dataclass(frozen=True)
class Adapter:
    """A kind of plug: its settings and how to build one from them."""

    params: type[BaseModel]
    build: Callable[[Any], Plug]


def _adapters() -> dict[str, Adapter]:
    from jolt.plugs import tuya

    return {"tuya": Adapter(tuya.TuyaParams, tuya.build)}


#: Every kind of plug, by the name a configuration gives as ``kind``.
ADAPTERS: dict[str, Adapter] = _adapters()
