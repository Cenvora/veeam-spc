"""Pydantic models and enums for every schema of the VSPC REST API.

Names match the 0.x SDK: ``models.Company``, ``company.status``, ``CompanyStatus.ACTIVE``.
There are about 460 classes, so each one is built the first time it is used (building them
all would add over a second to import time). ``models.pyi`` describes them for type checkers.
"""

from __future__ import annotations

import datetime as _dt
import typing as _t
import uuid as _uuid
from typing import Any

from pydantic import Field, create_model

from . import _model_specs
from ._base import VeeamEnum, VeeamModel

__all__ = ["VeeamEnum", "VeeamModel"]

# Names the field types in _model_specs use.
_DT = _dt.datetime
_UUID = _uuid.UUID

# Classes 0.x generated under other names.
_ALIASES: dict[str, str] = {}


def _build(name: str) -> Any:
    """Build a class and everything its fields name, registering each before its dependencies
    so that cycles end. Field annotations stay strings that pydantic resolves from this
    module's globals when the class is first validated."""
    g = globals()
    todo = [name]
    while todo:
        n = todo.pop()
        if n in g:
            continue
        if n in _model_specs.ENUMS:
            members = [m.split(":", 1) for m in filter(None, _model_specs.ENUMS[n].split("|"))]
            g[n] = VeeamEnum(n, members, module=__name__, qualname=n)
            continue
        fields, deps = _model_specs.MODELS[n].split(";")
        spec = {}
        for field in filter(None, fields.split("|")):
            ident, key, typ = field.split(":", 2)
            spec[ident] = (f"{typ} | None", Field(None, alias=key or None))
        g[n] = create_model(n, __base__=VeeamModel, __module__=__name__, **spec)  # ty: ignore[no-matching-overload]
        todo.extend(d for d in filter(None, deps.split(",")) if d not in g)
    return g[name]


def __getattr__(name: str) -> Any:
    if name in _ALIASES:
        cls = __getattr__(_ALIASES[name])
        globals()[name] = cls
        return cls
    if name in _model_specs.MODELS or name in _model_specs.ENUMS:
        return _build(name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted({*globals(), *_model_specs.MODELS, *_model_specs.ENUMS, *_ALIASES})


# Keep the names the annotations use referenced for linters.
_ = (_t, Any)
