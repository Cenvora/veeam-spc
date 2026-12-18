"""The 0.x import paths, served from the one set of models.

0.x generated a package per API version. Code that imports from one keeps working:

    from veeam_spc.v3_7.models import Company, CompanyStatus
    from veeam_spc.v3_7.models.company import Company
    from veeam_spc.v3_7.api.companies import get_companies   # .asyncio(client=vc, ...)
    from veeam_spc.v3_7.types import UNSET
    from veeam_spc.v3_7.errors import UnexpectedStatus

Every version path gives the same classes: ``veeam_spc.models`` covers all versions.
"""

from __future__ import annotations

import importlib.abc
import importlib.machinery
import re
import sys
import types
from typing import Any

from . import _model_specs

_ROOT = __name__.rsplit(".", 1)[0]


# 0.x marked absent fields and arguments with ``UNSET``; 1.x models use None for both. Making
# the 0.x names None and NoneType keeps ``x is UNSET``, ``isinstance(x, Unset)`` and ``not x``
# true for an absent field, and the client drops arguments that are None.
Unset = type(None)
UNSET = None

# models.company_input -> CompanyInput: 0.x module names are the class names in snake case.
_BY_MODULE = {n.lower(): n for n in (*_model_specs.MODELS, *_model_specs.ENUMS)}


def _models() -> Any:
    return importlib.import_module(f"{_ROOT}.models")


def _operation(snake: str) -> types.ModuleType:
    mod = types.ModuleType(snake)

    async def asyncio(*args: Any, client: Any, **kwargs: Any) -> Any:
        return await client.call(snake, *args, **kwargs)

    setattr(asyncio, "_veeam_op", snake)  # noqa: B010
    setattr(mod, "asyncio", asyncio)  # noqa: B010
    return mod


class _Package(types.ModuleType):
    """A version package or its ``api``/``api.<tag>``/``models`` subpackage."""

    def __init__(self, name: str, kind: str) -> None:
        super().__init__(name)
        self.__path__ = []  # type: ignore[assignment]  # a package, so submodules import
        self._kind = kind

    def __getattr__(self, name: str) -> Any:
        if name.startswith("__"):
            raise AttributeError(name)
        if self._kind == "models":
            return getattr(_models(), name)
        return importlib.import_module(f"{self.__name__}.{name}")


class _Finder(importlib.abc.MetaPathFinder, importlib.abc.Loader):
    def __init__(self, packages: set[str]) -> None:
        self._packages = packages

    def find_spec(self, fullname: str, path: Any = None, target: Any = None) -> importlib.machinery.ModuleSpec | None:
        parts = fullname.split(".")
        if len(parts) < 2 or parts[0] != _ROOT or parts[1] not in self._packages:
            return None
        if self._module(parts[2:], fullname, probe=True) is None:
            return None
        return importlib.machinery.ModuleSpec(fullname, self, is_package=True)

    def create_module(self, spec: importlib.machinery.ModuleSpec) -> types.ModuleType | None:
        return self._module(spec.name.split(".")[2:], spec.name, probe=False)

    def exec_module(self, module: types.ModuleType) -> None:
        pass

    def _module(self, rest: list[str], fullname: str, probe: bool) -> types.ModuleType | None:
        match rest:
            case []:
                return _Package(fullname, "version")
            case ["models"]:
                return _Package(fullname, "models")
            case ["models", mod]:
                name = _BY_MODULE.get(mod.replace("_", ""))
                if name is None:
                    return None
                if probe:
                    return types.ModuleType(fullname)
                module = types.ModuleType(fullname)
                setattr(module, name, getattr(_models(), name))
                return module
            case ["api"] | ["api", _]:
                return _Package(fullname, "api")
            case ["api", _, op]:
                from . import _OPS

                return _operation(op) if op in _OPS else None
            case ["errors"]:
                from .errors import ApiError

                module = types.ModuleType(fullname)
                module.__dict__.update(UnexpectedStatus=ApiError)  # 0.x raised it for a non-2xx answer
                return module
            case ["types"]:
                module = types.ModuleType(fullname)
                module.__dict__.update(UNSET=UNSET, Unset=Unset)
                return module
        return None


def install(versions: list[str]) -> None:
    """Serve ``veeam_spc.v2_4`` and friends for every known version."""
    packages = {"v" + re.sub(r"[.-]", "_", v) for v in versions}
    if not any(isinstance(f, _Finder) for f in sys.meta_path):
        sys.meta_path.append(_Finder(packages))
