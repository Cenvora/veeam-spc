"""Base classes of the generated models: tolerant enums and Pydantic models with the 0.x API."""

from __future__ import annotations

import warnings
from enum import Enum
from typing import Any, ClassVar

from pydantic import BaseModel, ConfigDict

# A field named like a BaseModel attribute (``schema``, ``json``...) is renamed with a trailing
# underscore by the generator, but pydantic still warns about a few deprecated v1 names.
warnings.filterwarnings("ignore", message=r'Field name ".*" in ".*" shadows an attribute', category=UserWarning)


class VeeamEnum(str, Enum):
    """An enum that accepts values the spec does not list.

    Servers add values between API revisions and change their case, so an unknown value
    becomes a member of its own (``ERepositoryType("NewKind").value == "NewKind"``) instead of
    failing validation. A value that differs only in case maps to the listed member.
    """

    def __str__(self) -> str:
        return str(self.value)

    @classmethod
    def _missing_(cls, value: object) -> Any:
        if not isinstance(value, str):
            return None
        folded = value.lower()
        for member in cls:
            if member.value.lower() == folded:
                return member
        pseudo = str.__new__(cls, value)
        pseudo._name_ = value
        pseudo._value_ = value
        return cls._value2member_map_.setdefault(value, pseudo)


class VeeamModel(BaseModel):
    """Base of every generated model.

    Every field is optional and defaults to None. Keys the model does not declare are kept as
    extras, readable through ``model["key"]`` and ``additional_properties`` as in 0.x.
    """

    model_config: ClassVar[ConfigDict] = ConfigDict(
        extra="allow",
        validate_by_name=True,
        validate_by_alias=True,
        serialize_by_alias=True,
        protected_namespaces=(),
        defer_build=True,
    )

    def to_dict(self) -> dict[str, Any]:
        """The model as JSON-ready data with the API's key names; unset fields are left out."""
        return self.model_dump(mode="json", by_alias=True, exclude_unset=True)

    @classmethod
    def from_dict(cls, src_dict: Any) -> Any:
        """Build the model from API data (0.x name for ``model_validate``)."""
        return cls.model_validate(src_dict)

    @property
    def additional_properties(self) -> dict[str, Any]:
        """Keys the model does not declare."""
        extra = self.__pydantic_extra__
        if extra is None:
            extra = {}
            object.__setattr__(self, "__pydantic_extra__", extra)
        return extra

    @property
    def additional_keys(self) -> list[str]:
        return list(self.additional_properties)

    def __getitem__(self, key: str) -> Any:
        return self.additional_properties[key]

    def __setitem__(self, key: str, value: Any) -> None:
        self.additional_properties[key] = value

    def __delitem__(self, key: str) -> None:
        del self.additional_properties[key]

    def __contains__(self, key: object) -> bool:
        return key in self.additional_properties
