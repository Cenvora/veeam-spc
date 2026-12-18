"""0.x import path: the API versions this build speaks, mapped to their (compat) package names."""

from . import KNOWN_VERSIONS

VERSION_TO_PACKAGE = {v: "veeam_spc.v" + v.replace(".", "_").replace("-", "_") for v in KNOWN_VERSIONS}

__all__ = ["VERSION_TO_PACKAGE"]
