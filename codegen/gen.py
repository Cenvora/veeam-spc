"""Generate every language's API surface from specs/vspc_rest_*.oas3.json.

Adding a Veeam release is: drop its OpenAPI 3 spec into specs/ as vspc_rest_X_Y[_Z].oas3.json,
add its console version to specs/versions.json, run this script, commit.

The specs are merged into one operation table instead of one client per version:
VSPC's REST API is close to additive between versions, so each operation (and each
query parameter) records the first and last API version that has it, and the core
refuses calls the negotiated server version cannot serve.

Outputs:
  crates/veeam-spc-core/src/generated.rs   operation table used by the Rust core
  python/veeam_spc/_api.pyi                typed method stubs for the Python wrapper
  python/veeam_spc/models.pyi              Pydantic model and enum stubs for every schema
  python/veeam_spc/_model_specs.py         field tables veeam_spc.models builds those classes from, lazily
  go/vspc/operations.go                    operation-id constants for the Go wrapper
  go/vspc/api_gen.go                       typed methods for the Go wrapper (run through gofmt)
  go/vspc/models/models_gen.go             Go request/response structs and enums (run through gofmt)

Standard library only, so it runs anywhere CI has a Python.
"""

from __future__ import annotations

import builtins
import json
import keyword
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SPEC_RE = re.compile(r"vspc_rest_(\d+)_(\d+)(?:_(\d+))?\.oas3\.json$")
# The core logs in itself; the token grant never goes in the operation table.
AUTH_PATHS = {"/token"}
METHODS = ("get", "post", "put", "delete", "patch")


Version = tuple[int, int, int]


def version_key(name: str) -> Version:
    m = SPEC_RE.search(name)
    if not m:
        raise SystemExit(f"spec file name not recognised: {name}")
    return (int(m.group(1)), int(m.group(2)), int(m.group(3) or 0))


def version_str(v: Version) -> str:
    """3.6 for (3, 6, 0), 3.6.1 for (3, 6, 1): the way Veeam writes them."""
    return f"{v[0]}.{v[1]}" + (f".{v[2]}" if v[2] else "")


def snake(name: str) -> str:
    """snake_case exactly as openapi-python-client (the 0.x generator) did it: digits are
    words of their own, so s3VpcEndpointId -> s_3_vpc_endpoint_id."""
    value = re.sub(r"[^\w. _-]+", "", name)
    if any(c.isupper() for c in value):
        value = " ".join(re.split("([A-Z]?[a-z]+)", value))
    return "_".join(re.findall(r"[^. _-]+", value)).lower()


@dataclass
class Param:
    name: str
    location: str  # "path" | "query"
    py_type: str
    required: bool
    since: Version
    until: Version


@dataclass
class Op:
    op_id: str
    method: str
    path: str
    tag: str
    body: str  # "none" | "json" | "form" | "binary" | "multipart"
    body_required: bool
    response: str  # "json" | "binary" | "empty"
    since: Version
    until: Version
    summary: str = ""
    params: dict[str, Param] = field(default_factory=dict)
    body_schema: dict | None = None  # JSON request body schema (newest spec)
    # Versions that take the request body. Usually the operation's own span, but
    # An operation can drop or gain a request body between versions.
    body_since: Version | None = None
    body_until: Version | None = None
    resp_schema: dict | None = None  # JSON 2xx response schema (newest spec)
    resp_code: str = "200"  # its status code, part of the 0.x response model name
    # Path per version, for the few operations VSPC moved between versions.
    paths: dict[Version, str] = field(default_factory=dict)

    def legacy_paths(self) -> list[tuple[Version, str]]:
        """(last version, path) for each older path that differs from the newest, oldest first."""
        out: list[tuple[Version, str]] = []
        for v in sorted(self.paths):
            p = self.paths[v]
            if p == self.path:
                continue
            if out and out[-1][1] == p:
                out[-1] = (v, p)
            else:
                out.append((v, p))
        return out

    @property
    def paginated(self) -> bool:
        return "offset" in self.params and "limit" in self.params


def py_type(schema: dict | None, spec: dict) -> str:
    if not schema:
        return "Any"
    if "$ref" in schema:
        target = spec["components"]["schemas"].get(schema["$ref"].rsplit("/", 1)[-1], {})
        if "enum" in target:
            return "m." + schema["$ref"].rsplit("/", 1)[-1] + " | str"  # enum class in models.pyi
        return py_type(target, spec) if target.get("type") in ("string", "integer", "number", "boolean") else "Any"
    t = schema.get("type")
    if t == "string" and schema.get("format") in ("uuid", "date-time"):
        return "_uuid.UUID | str" if schema["format"] == "uuid" else "_dt.datetime | str"
    if t == "array":
        return f"list[{py_type(schema.get('items'), spec)}]"
    return {"string": "str", "integer": "int", "number": "float", "boolean": "bool"}.get(t, "Any")


def body_kind(content: dict) -> str:
    if not content:
        return "none"
    if "application/json" in content:
        return "json"
    if "application/x-www-form-urlencoded" in content:
        return "form"
    if "multipart/form-data" in content:
        return "multipart"
    return "binary"


def json_schema(content: dict | None) -> dict | None:
    return ((content or {}).get("application/json") or {}).get("schema")


def response_schema(responses: dict) -> dict | None:
    for code, resp in responses.items():
        if code.startswith("2"):
            return json_schema(resp.get("content"))
    return None


def response_code(responses: dict) -> str:
    return next((code for code in responses if code.startswith("2")), "200")


def response_kind(responses: dict) -> str:
    for code, resp in responses.items():
        if code.startswith("2"):
            content = resp.get("content") or {}
            # File downloads list JSON too (for errors); the octet-stream is the answer.
            if "application/octet-stream" in content:
                return "binary"
            if "application/json" in content:
                return "json"
            if content:
                return "binary"
    return "empty"


def merge(spec_files: list[Path]) -> tuple[dict[str, Op], list[Version]]:
    ops: dict[str, Op] = {}
    versions = []
    for f in spec_files:
        v = version_key(f.name)
        versions.append(v)
        spec = json.loads(f.read_text(encoding="utf-8"))
        declared = spec.get("info", {}).get("version")
        if declared and declared != version_str(v):
            raise SystemExit(f"{f.name} declares version {declared}")
        # Every version shares one tree under /api/v3; the version travels in the
        # X-Client-Version header instead, so paths are taken as they are.
        for path, item in spec["paths"].items():
            if path in AUTH_PATHS:
                continue
            shared = item.get("parameters", [])
            for method in METHODS:
                o = item.get(method)
                if not o:
                    continue
                op_id = o["operationId"]
                body = o.get("requestBody") or {}
                if "$ref" in body:  # 3.7 moved shared bodies to components/requestBodies
                    body = spec["components"]["requestBodies"][body["$ref"].rsplit("/", 1)[-1]]
                cur = ops.get(op_id)
                if cur is None:
                    cur = ops[op_id] = Op(
                        op_id,
                        method.upper(),
                        path,
                        (o.get("tags") or ["Other"])[0],
                        body_kind(body.get("content", {})),
                        bool(body.get("required")),
                        response_kind(o.get("responses", {})),
                        v,
                        v,
                    )
                # Newest spec wins for the shape; the version range spans all of them.
                cur.method, cur.path = method.upper(), path
                cur.paths[v] = path
                kind = body_kind(body.get("content", {}))
                if kind != "none":
                    cur.body, cur.body_required = kind, bool(body.get("required"))
                    cur.body_since = cur.body_since or v
                    cur.body_until = v
                elif cur.body_until is None:
                    cur.body = "none"  # no version with a body yet
                cur.response = response_kind(o.get("responses", {}))
                cur.summary = (o.get("summary") or "").strip()
                if kind == "json":
                    cur.body_schema = json_schema(body.get("content"))
                cur.resp_schema = response_schema(o.get("responses", {}))
                cur.resp_code = response_code(o.get("responses", {}))
                cur.until = v
                for p in shared + o.get("parameters", []):
                    if "$ref" in p:
                        p = spec["components"]["parameters"][p["$ref"].rsplit("/", 1)[-1]]
                    if p["in"] not in ("path", "query"):
                        continue  # X-Client-Version and X-Request-id are the core's to send
                    prev = cur.params.get(p["name"])
                    cur.params[p["name"]] = Param(
                        p["name"],
                        p["in"],
                        py_type(p.get("schema"), spec),
                        bool(p.get("required")),
                        prev.since if prev else v,
                        v,
                    )
    # A parameter an operation dropped (for example a path placeholder that a newer version removed)
    # can't be required: callers on the newer versions must be able to leave it out.
    # The core still refuses a call whose path keeps an unfilled placeholder.
    for op in ops.values():
        for p in op.params.values():
            if p.until != op.until:
                p.required = False
        # Likewise a body only some versions take is optional; the core refuses it elsewhere.
        if op.body_since is None:
            op.body_since, op.body_until = op.since, op.until
        elif (op.body_since, op.body_until) != (op.since, op.until):
            op.body_required = False
    return ops, versions


# --------------------------------------------------------------------------- Rust


def rust_ver(v: Version) -> str:
    return f"ApiVersion::new({v[0]}, {v[1]}, {v[2]})"


def rust_str(s: str) -> str:
    return json.dumps(s)


def server_map(versions: list) -> list[tuple[tuple[int, int], Version]]:
    """specs/versions.json: which console release (major.minor) serves which API version."""
    rows = json.loads((ROOT / "specs/versions.json").read_text(encoding="utf-8"))
    out = []
    for row in rows:
        api = version_key("vspc_rest_" + row["api"].replace(".", "_") + ".oas3.json")
        if api not in versions:
            raise SystemExit(f"versions.json names API {row['api']}, which has no spec")
        major, minor = (int(x) for x in row["server"].split(".")[:2])
        out.append(((major, minor), api))
    missing = set(versions) - {api for _, api in out}
    if missing:
        raise SystemExit(f"versions.json has no console release for {sorted(missing)}")
    return sorted(out)


def gen_rust(ops: dict[str, Op], versions: list) -> str:
    out = [
        "// @generated by codegen/gen.py from specs/. Do not edit.",
        "use crate::operation::{BodyKind, Operation, Param, ParamLocation, ResponseKind};",
        "use crate::version::ApiVersion;",
        "",
        "/// Every API version this build was generated from, oldest first.",
        f"pub const KNOWN_VERSIONS: &[ApiVersion] = &[{', '.join(rust_ver(v) for v in versions)}];",
        "",
        "/// Console release (major, minor) -> the API version it serves, oldest first.",
        "pub const SERVER_VERSIONS: &[((u16, u16), ApiVersion)] = &["
        + ", ".join(f"(({a}, {b}), {rust_ver(v)})" for (a, b), v in server_map(versions))
        + "];",
        "",
        "/// All operations, sorted by operation id (binary-searchable).",
        "pub static OPERATIONS: &[Operation] = &[",
    ]
    for op in sorted(ops.values(), key=lambda o: o.op_id):
        params = ", ".join(
            "Param { name: %s, snake: %s, location: ParamLocation::%s, required: %s, since: %s, until: %s }"
            % (
                rust_str(p.name),
                rust_str(snake(p.name)),
                p.location.capitalize(),
                str(p.required).lower(),
                rust_ver(p.since),
                rust_ver(p.until),
            )
            for p in op.params.values()
        )
        legacy = ", ".join("(%s, %s)" % (rust_ver(v), rust_str(p)) for v, p in op.legacy_paths())
        out.append(
            "    Operation { id: %s, snake: %s, method: %s, path: %s, legacy_paths: &[%s], tag: %s, "
            "body: BodyKind::%s, body_required: %s, body_since: %s, body_until: %s, "
            "response: ResponseKind::%s, since: %s, until: %s, "
            "params: &[%s] },"
            % (
                rust_str(op.op_id),
                rust_str(snake(op.op_id)),
                rust_str(op.method),
                rust_str(op.path),
                legacy,
                rust_str(op.tag),
                op.body.capitalize(),
                str(op.body_required).lower(),
                rust_ver(op.body_since or op.since),
                rust_ver(op.body_until or op.until),
                op.response.capitalize(),
                rust_ver(op.since),
                rust_ver(op.until),
                params,
            )
        )
    out += ["];", ""]
    return "\n".join(out)


# --------------------------------------------------------------------------- Python models
#
# Responses are Pydantic models built at import from the packed specs in _model_specs.py
# (lenient: unknown enum values and unexpected nulls do not fail a call); models.pyi
# describes the same classes for type checkers and IDEs.


def _member_key(value: str) -> str:
    return re.sub(r"[^0-9A-Za-z]+", "_", value.upper()).strip("_") or value


def merge_schemas(spec_files: list[Path]) -> dict[str, dict]:
    """Every component schema of every spec. The newest definition wins, but properties
    and enum values from older revisions are kept so responses from older servers fit."""
    merged: dict[str, dict] = {}
    for f in spec_files:
        for name, schema in json.loads(f.read_text(encoding="utf-8"))["components"]["schemas"].items():
            old = merged.get(name)
            new = json.loads(json.dumps(schema))
            if old is not None:
                if "enum" in new and "enum" in old:
                    # Values renamed only in case (password -> Password in 1.3-rev1) keep the
                    # newer spelling; VeeamEnum matches the old one case-insensitively. The
                    # newest order comes first so VALUE_<n> names match 0.x.
                    # A value renamed only in punctuation (a stray trailing comma dropped in
                    # 3.8) would give a second member of the same name, so it is dropped too;
                    # VeeamEnum still accepts it as a value of its own.
                    fresh = {_member_key(v) for v in new["enum"]}
                    new["enum"] = new["enum"] + [v for v in old["enum"] if _member_key(v) not in fresh]
                if "properties" in old and "properties" in new:
                    # A key renamed only in case (RemoveData -> removeData in 1.3-rev2) keeps
                    # the newer spelling, as 0.x did; the old one lands in the extras.
                    idents = {py_ident(k) for k in new["properties"]}
                    for key, prop in old["properties"].items():
                        if key not in new["properties"] and py_ident(key) not in idents:
                            new["properties"][key] = prop
            merged[name] = new
    return merged


def ref_name(schema: dict) -> str:
    return schema["$ref"].rsplit("/", 1)[-1]


def first_sentence(text: str | None) -> str:
    text = " ".join((text or "").split())
    m = re.match(r"(.+?\.)(\s|$)", text)
    return (m.group(1) if m else text).replace("\\", "\\\\").replace('"""', "'''")


# Names Python reserves or BaseModel/VeeamModel already use. Field and parameter names get a
# trailing underscore when they collide, the rule the 0.x SDK (openapi-python-client) used, so
# 0.x code that reads ``repo.type_`` keeps working.
RESERVED = (set(dir(builtins)) | set(keyword.kwlist) | {"self", "true", "false", "datetime"}) - {"id"}
MODEL_ATTRS = {
    "to_dict", "from_dict", "additional_properties", "additional_keys",
    "copy", "dict", "json", "schema", "schema_json", "construct", "validate", "parse_obj", "parse_raw",
    "parse_file", "from_orm", "update_forward_refs", "fields",
}  # fmt: skip


def py_ident(key: str) -> str:
    """Python name of a JSON key or parameter, as the 0.x SDK named it."""
    s = snake(key) or "value"
    if s[0].isdigit():
        s = "field_" + s
    return s + "_" if s in RESERVED or s in MODEL_ATTRS else s


def enum_member(value: str, index: int) -> str:
    s = re.sub(r"[^0-9A-Za-z]+", "_", value.upper()).strip("_")
    return f"VALUE_{index}" if not s or s[0].isdigit() else s


class ModelEmitter:
    """Pydantic models and enums for every component schema.

    allOf is flattened into one class per schema (as 0.x did), every field is optional
    (servers omit and null fields the spec calls required), and inline enums become named
    enums ``<Model><Field>``.
    """

    def __init__(self, schemas: dict[str, dict]) -> None:
        self.schemas = schemas
        self.enums: dict[str, list[str]] = {n: s["enum"] for n, s in schemas.items() if "enum" in s}
        self.inline: dict[tuple[str, str], str] = {}
        for name in sorted(schemas):
            if name in self.enums:
                continue
            for key, (prop, _) in self.all_fields(name).items():
                values = prop.get("enum") or (prop.get("items") or {}).get("enum")
                if values:
                    # 0.x (openapi-python-client) named array item enums <Model><Field>Item.
                    enum = name + key[0].upper() + key[1:] + ("" if prop.get("enum") else "Item")
                    if enum in schemas or (enum in self.enums and self.enums[enum] != values):
                        raise SystemExit(f"inline enum name {enum} clashes")
                    self.enums[enum] = values
                    self.inline[(name, key)] = enum
        self.models = [n for n in sorted(schemas) if n not in self.enums]
        self.check()

    def check(self) -> None:
        """Fail on anything that would make the generated names ambiguous."""
        lowered: dict[str, str] = {}
        for name in [*self.models, *self.enums]:
            key = name.lower()
            if key in lowered:
                raise SystemExit(f"{name} and {lowered[key]} differ only in case")
            lowered[key] = name
        for name in self.models:
            seen: dict[str, str] = {}
            for key in self.all_fields(name):
                ident = py_ident(key)
                if ident in seen:
                    raise SystemExit(f"{name}: {key!r} and {seen[ident]!r} both map to {ident}")
                seen[ident] = key
        for name, values in self.enums.items():
            members = [enum_member(v, i) for i, v in enumerate(values)]
            if len(set(members)) != len(members):
                raise SystemExit(f"{name}: enum members collide: {members}")

    def ts(
        self, schema: dict | None, prefix: str = "", runtime: bool = False, ctx: tuple[str, str] | None = None
    ) -> str:
        """Type expression of a schema, without ``| None``.

        prefix qualifies model names (``m.`` in _api.pyi); runtime picks the names models.py
        defines (``_DT``, ``_UUID``) instead of the stub's (``_dt.datetime``, ``_uuid.UUID``).
        """
        if not schema:
            return "_t.Any"
        if "$ref" in schema:
            name = ref_name(schema)
            return prefix + name if name in self.schemas else "_t.Any"
        if schema.get("allOf") and len(schema["allOf"]) == 1:
            return self.ts(schema["allOf"][0], prefix, runtime)
        if schema.get("oneOf") or schema.get("anyOf"):
            alts = schema.get("oneOf") or schema["anyOf"]
            return " | ".join(dict.fromkeys(self.ts(s, prefix, runtime) for s in alts))
        if "enum" in schema:
            return prefix + self.inline[ctx] if ctx in self.inline else "str"
        typ = schema.get("type")
        if typ == "array":
            items = schema.get("items")
            inner = prefix + self.inline[ctx] if ctx in self.inline and "enum" in (items or {}) else None
            return f"list[{inner or self.ts(items, prefix, runtime)}]"
        if typ == "object" or "properties" in schema:
            extra = schema.get("additionalProperties")
            return f"dict[str, {self.ts(extra, prefix, runtime) if isinstance(extra, dict) else '_t.Any'}]"
        if typ == "string":
            fmt = schema.get("format")
            if fmt == "date-time":
                return "_DT" if runtime else "_dt.datetime"
            if fmt == "uuid":
                return "_UUID" if runtime else "_uuid.UUID"
            return "str"
        return {"integer": "int", "number": "float", "boolean": "bool"}.get(typ or "", "_t.Any")

    def all_fields(self, name: str, seen: frozenset = frozenset()) -> dict[str, tuple[dict, str]]:
        """Every field of a schema, allOf parts included: key -> (schema, schema that declares it)."""
        if name in seen:
            return {}
        s = self.schemas[name]
        out: dict[str, tuple[dict, str]] = {}
        for part in s.get("allOf") or []:
            if "$ref" in part:
                if ref_name(part) in self.schemas and "enum" not in self.schemas[ref_name(part)]:
                    out.update(self.all_fields(ref_name(part), seen | {name}))
            else:
                out.update({k: (p, name) for k, p in (part.get("properties") or {}).items()})
        out.update({k: (p, name) for k, p in (s.get("properties") or {}).items()})
        return out

    def fields(self, name: str, runtime: bool) -> list[tuple[str, str, str, dict]]:
        """(python name, json key, type, schema) of every field of a model."""
        return [
            (py_ident(key), key, self.ts(prop, "", runtime, (owner, key)), prop)
            for key, (prop, owner) in self.all_fields(name).items()
        ]

    def deps(self, name: str) -> list[str]:
        """Models and enums a model's field types name."""
        names = set()
        for _, _, t, _ in self.fields(name, True):
            names.update(n for n in re.findall(r"[A-Za-z_][A-Za-z0-9_]*", t) if n in self.schemas or n in self.enums)
        names.discard(name)
        return sorted(names)

    def stub(self, name: str) -> list[str]:
        if name in self.enums:
            out = [f"class {name}(VeeamEnum):"]
            if doc := first_sentence(self.schemas.get(name, {}).get("description")):
                out.append(f'    """{doc}"""')
            out += [f"    {enum_member(v, i)} = {json.dumps(v)}" for i, v in enumerate(self.enums[name])]
            return out
        out = [f"class {name}(VeeamModel):"]
        if doc := first_sentence(self.schemas[name].get("description")):
            out.append(f'    """{doc}"""')
        for ident, _, t, prop in self.fields(name, False):
            out.append(f"    {ident}: {t} | None = None")
            if d := first_sentence(prop.get("description")):
                out.append(f'    """{d}"""')
        if len(out) == 1:
            out.append("    ...")
        return out


def gen_models_pyi(em: ModelEmitter, versions: list) -> str:
    out = [
        "# @generated by codegen/gen.py from specs/. Do not edit.",
        '"""Request and response models of the VSPC REST API (Pydantic v2).',
        "",
        "Field names are the 0.x SDK's snake_case names; ``to_dict()`` gives the API's camelCase",
        f"JSON. Fields from every API revision ({version_str(versions[0])} to {version_str(versions[-1])}) are",
        "included and all are optional, so a field may be None on an older server.",
        '"""',
        "",
        "import datetime as _dt",
        "import typing as _t",
        "import uuid as _uuid",
        "",
        "from ._base import VeeamEnum, VeeamModel",
        "",
        "__all__ = [",
        *[f"    {json.dumps(n)}," for n in sorted([*em.models, *em.enums])],
        "]",
        "",
    ]
    for name in sorted([*em.models, *em.enums]):
        out += em.stub(name)
    out.append("")
    return "\n".join(out)


def gen_model_specs(em: ModelEmitter, ops: dict[str, Op]) -> str:
    """Data models.py builds classes from on first use, plus each operation's response type."""
    out = [
        "# @generated by codegen/gen.py from specs/. Do not edit.",
        '"""Field tables for veeam_spc.models and response types for the client (data only)."""',
        "",
        "# Packed into one string each: a table of tuples costs about 1 MB more memory and 5 ms more",
        "# import time. models.py unpacks an entry when it builds that class.",
        "# name -> 'python name:json key (empty when the same):type|...;names the types use,...'",
        "MODELS = {",
    ]

    def packed(*parts: str, banned: str = ":|;") -> str:
        for part in parts:
            if any(c in part for c in banned):
                raise ValueError(f"cannot pack {part!r}")
        return ":".join(parts)

    for name in em.models:
        fields = "|".join(packed(i, "" if k == i else k, t) for i, k, t, _ in em.fields(name, True))
        deps = ",".join(packed(d, banned=":|;,") for d in em.deps(name))
        out.append(f"    {json.dumps(name)}: {json.dumps(fields + ';' + deps)},")
    out += ["}", "", "# name -> 'member:value|...'", "ENUMS = {"]
    for name in sorted(em.enums):
        members = "|".join(packed(enum_member(v, i), v) for i, v in enumerate(em.enums[name]))
        out.append(f"    {json.dumps(name)}: {json.dumps(members)},")
    out += [
        "}",
        "",
        "# operation -> (response type, item type of *_all); None when the response is not JSON",
        "RESPONSES = {",
    ]
    for op in sorted(ops.values(), key=lambda o: snake(o.op_id)):
        ret, item = returns(op, em, runtime=True)
        if op.response == "json":
            out.append(f"    {json.dumps(snake(op.op_id))}: ({json.dumps(ret)}, {json.dumps(item)}),")
    out += ["}", ""]
    return "\n".join(out)


# --------------------------------------------------------------------------- Python


def py_arg(name: str) -> str:
    s = py_ident(name)
    return s + "_" if s == "body" else s


def returns(op: Op, em: ModelEmitter, runtime: bool = False) -> tuple[str, str]:
    """(return type, item type for *_all) of an operation; runtime gives models.py names."""
    if op.response == "empty":
        return "None", "_t.Any"
    if op.response != "json":
        return "_t.Any", "_t.Any"
    prefix = "" if runtime else "m."
    ret = em.ts(op.resp_schema, prefix, runtime)
    item = "_t.Any"
    if op.resp_schema and "$ref" in op.resp_schema:
        name = ref_name(op.resp_schema)
        data = em.all_fields(name).get("data") if name in em.schemas and name not in em.enums else None
        if data and data[0].get("type") == "array":
            item = em.ts(data[0].get("items"), prefix, runtime, (data[1], "data"))
    return ret, item


# Operations VeeamClient implements itself; the stub must not redeclare them.
CLIENT_METHODS = {"logout"}


def gen_pyi(ops: dict[str, Op], versions: list, em: ModelEmitter) -> str:
    out = [
        "# @generated by codegen/gen.py from specs/. Do not edit.",
        "import datetime as _dt",
        "import typing as _t",
        "import uuid as _uuid",
        "from typing import Any",
        "",
        "from . import models as m",
        "",
        f"KNOWN_VERSIONS: list[str]  # {', '.join(version_str(v) for v in versions)}",
        "",
        "class Api:",
    ]
    for op in sorted(ops.values(), key=lambda o: snake(o.op_id)):
        if snake(op.op_id) in CLIENT_METHODS:
            continue  # VeeamClient defines these itself
        # A parameter renamed between versions (date-time -> dateTime) is one argument.
        seen: set[str] = set()
        uniq = []
        for p in op.params.values():
            if py_arg(p.name) not in seen:
                seen.add(py_arg(p.name))
                uniq.append(p)
        req = [p for p in uniq if p.required]
        opt = [p for p in uniq if not p.required]
        body_t = em.ts(op.body_schema, "m.") if op.body == "json" else "Any"
        ret, item = returns(op, em)
        args = ["self"] + [f"{py_arg(p.name)}: {p.py_type}" for p in req]
        if op.body in ("json", "form") and op.body_required:
            args.append(f"body: {body_t}")
        args.append("*")
        args += [f"{py_arg(p.name)}: {p.py_type} | None = None" for p in opt]
        if op.body in ("json", "form") and not op.body_required:
            args.append(f"body: {body_t} | None = None")
        if args[-1] == "*":
            args.pop()
        avail = f"API {version_str(op.since)}+" + (
            "" if op.until == versions[-1] else f", removed after {version_str(op.until)}"
        )
        doc = f"{op.method} {op.path} ({avail})"
        if op.body != "none" and (op.body_since, op.body_until) != (op.since, op.until):
            span = version_str(op.body_since or op.since)
            if op.body_until != op.body_since:
                span += f"-{version_str(op.body_until or op.until)}"
            doc += f"; body: API {span} only"
        for last, old in op.legacy_paths():
            doc += f"\n        {op.method} {old} up to {version_str(last)}"
        if op.summary:
            doc = f"{op.summary}\n\n        {doc}"
        out.append(f"    async def {snake(op.op_id)}({', '.join(args)}) -> {ret}:")
        out.append(f'        """{doc}"""')
        if op.paginated:
            all_args = [a for a in args if not a.startswith(("offset:", "limit:"))]
            if all_args[-1] == "*":
                all_args.pop()
            out.append(f"    async def {snake(op.op_id)}_all({', '.join(all_args)}) -> list[{item}]:")
            out.append(f'        """Every page of {snake(op.op_id)}, concatenated."""')
    out.append("")
    return "\n".join(out)


# --------------------------------------------------------------------------- Go


def go_name(op_id: str) -> str:
    return "Op" + op_id[0].upper() + op_id[1:]


def gen_go(ops: dict[str, Op], versions: list) -> str:
    out = [
        "// Code generated by codegen/gen.py from specs/. DO NOT EDIT.",
        "",
        "package vspc",
        "",
        "// KnownVersions lists the API versions this build was generated from, oldest first.",
        "var KnownVersions = []string{%s}" % ", ".join(json.dumps(version_str(v)) for v in versions),
        "",
        "// Operation ids accepted by Client.Call.",
        "const (",
    ]
    rows = [
        (go_name(op.op_id), json.dumps(op.op_id), f"{op.method} {op.path} (API {version_str(op.since)}+)")
        for op in sorted(ops.values(), key=lambda o: o.op_id)
    ]
    # Pad the columns the way gofmt aligns them, so the file needs no formatting pass.
    name_w = max(len(n) for n, _, _ in rows)
    value_w = max(len(v) for _, v, _ in rows)
    for name, value, comment in rows:
        out.append(f"\t{name:<{name_w}} = {value:<{value_w}} // {comment}")
    out += [")", ""]
    return "\n".join(out)


GO_INITIALISMS = {
    "id": "ID", "url": "URL", "uri": "URI", "api": "API", "ip": "IP", "dns": "DNS", "ssh": "SSH",
    "tls": "TLS", "ssl": "SSL", "uuid": "UUID", "vm": "VM", "vms": "VMs", "http": "HTTP",
    "https": "HTTPS", "json": "JSON", "os": "OS", "cpu": "CPU", "ram": "RAM",
}  # fmt: skip

# Identifiers the vspc package declares itself; generated names must not reuse them.
GO_RESERVED = {
    "Call", "CallInto", "CallAll", "Logout", "Close", "APIVersion", "Client", "Config", "Error",
    "Params", "Endpoint", "ProbeOptions", "Version", "Supports", "Connect", "KnownVersions",
}  # fmt: skip
GO_KEYWORDS = {
    "break",
    "case",
    "chan",
    "const",
    "continue",
    "default",
    "defer",
    "else",
    "fallthrough",
    "for",
    "func",
    "go",
    "goto",
    "if",
    "import",
    "interface",
    "map",
    "package",
    "range",
    "return",
    "select",
    "struct",
    "switch",
    "type",
    "var",
    "any",
    "error",
    "string",
    "ctx",
    "c",
    "p",
    "body",
    "params",
    "models",
    "time",
    "json",
    "b",
    "err",
}


def go_ident(name: str) -> str:
    """Exported Go name of a JSON key, parameter or enum value (golint initialisms)."""
    words = [w for w in snake(name).split("_") if w]
    s = "".join(GO_INITIALISMS.get(w, w[:1].upper() + w[1:]) for w in words) or "Value"
    return "F" + s if s[0].isdigit() else s


def go_local(name: str) -> str:
    """Unexported Go name of a parameter, for an argument list."""
    s = go_ident(name)
    m = re.match(r"^[A-Z]+(?=[A-Z][a-z]|$)|^[A-Z]", s)
    s = s[: m.end()].lower() + s[m.end() :] if m else s
    return s + "Arg" if s in GO_KEYWORDS else s


def go_type(em: ModelEmitter, schema: dict | None, prefix: str = "", ctx: tuple[str, str] | None = None) -> str:
    """Go type of a schema (no pointer); prefix qualifies model names (``models.``)."""
    if not schema:
        return "json.RawMessage"
    if "$ref" in schema:
        name = ref_name(schema)
        return prefix + name if name in em.schemas else "json.RawMessage"
    if schema.get("allOf") and len(schema["allOf"]) == 1:
        return go_type(em, schema["allOf"][0], prefix)
    if schema.get("oneOf") or schema.get("anyOf"):
        return "json.RawMessage"
    if "enum" in schema:
        return prefix + em.inline[ctx] if ctx in em.inline else "string"
    typ = schema.get("type")
    if typ == "array":
        items = schema.get("items")
        if ctx in em.inline and "enum" in (items or {}):
            return "[]" + prefix + em.inline[ctx]
        return "[]" + go_type(em, items, prefix)
    if typ == "object" or "properties" in schema:
        extra = schema.get("additionalProperties")
        return "map[string]" + (go_type(em, extra, prefix) if isinstance(extra, dict) else "json.RawMessage")
    if typ == "string":
        return prefix + "Time" if schema.get("format") == "date-time" else "string"
    return {"integer": "int64", "number": "float64", "boolean": "bool"}.get(typ or "", "json.RawMessage")


def go_field_type(t: str) -> str:
    """Pointer for scalars and structs so absent and null stay distinguishable from zero."""
    return t if t.startswith(("[]", "map[", "json.RawMessage")) else "*" + t


def go_comment(text: str, indent: str = "") -> list[str]:
    doc = first_sentence(text).replace("\\\\", "\\")
    return [f"{indent}// {doc}"] if doc else []


def go_enum_members(name: str, values: list[str]) -> list[tuple[str, str]]:
    members = [name + go_ident(v) if go_ident(v) != "Value" else f"{name}Value{i}" for i, v in enumerate(values)]
    if len(set(members)) != len(members):  # values differing only in punctuation or case
        members = [f"{name}Value{i}" if members.count(m) > 1 else m for i, m in enumerate(members)]
    return list(zip(members, values, strict=True))


def gen_go_models(em: ModelEmitter, versions: list) -> str:
    out = [
        "// Code generated by codegen/gen.py from specs/. DO NOT EDIT.",
        "",
        "// Package models holds the request and response types of the VSPC REST API.",
        "//",
        f"// Fields from every API revision ({version_str(versions[0])} to {version_str(versions[-1])}) are included and",
        "// all are optional: a nil field was absent or null, or is newer than the server.",
        "// Enums are string types, so values the spec does not list still decode.",
        "package models",
        "",
        'import "encoding/json"',
        "",
        "var _ json.RawMessage // every file needs the import; not every build uses it",
        "",
    ]
    consts: set[str] = set()
    for name in sorted([*em.models, *em.enums]):
        if name in em.enums:
            out += go_comment(em.schemas.get(name, {}).get("description", "")) or [f"// {name} is an enum."]
            out += [f"type {name} string", "", "const ("]
            for member, value in go_enum_members(name, em.enums[name]):
                if member in consts or member in em.schemas:
                    raise SystemExit(f"Go enum constant {member} clashes")
                consts.add(member)
                out.append(f"\t{member} {name} = {json.dumps(value)}")
            out += [")", ""]
            continue
        out += go_comment(em.schemas[name].get("description", "")) or [f"// {name} is a model."]
        out.append(f"type {name} struct {{")
        seen: dict[str, str] = {}
        for key, (prop, owner) in em.all_fields(name).items():
            ident = go_ident(key)
            if ident in seen:
                raise SystemExit(f"{name}: {key!r} and {seen[ident]!r} both map to Go field {ident}")
            seen[ident] = key
            out += go_comment(prop.get("description", ""), "\t")
            t = go_field_type(go_type(em, prop, "", (owner, key)))
            out.append(f"\t{ident} {t} `json:{json.dumps(key + ',omitempty')}`")
        out += ["}", ""]
    return "\n".join(out)


def go_param_type(py: str) -> str:
    """Go type of a parameter from its Python stub type."""
    if py.startswith("list["):
        return "[]" + go_param_type(py[5:-1])
    if py.startswith("m."):
        return "models." + py[2:].split(" ")[0]
    if py.startswith("_dt."):
        return "time.Time"
    return {"_uuid.UUID | str": "string", "str": "string", "int": "int64", "float": "float64", "bool": "bool"}.get(
        py, "any"
    )


def gen_go_api(ops: dict[str, Op], versions: list, em: ModelEmitter) -> str:
    """Typed methods on *Client and their optional-parameter structs."""
    out = [
        "// Code generated by codegen/gen.py from specs/. DO NOT EDIT.",
        "",
        "package vspc",
        "",
        "import (",
        '\t"context"',
        '\t"encoding/json"',
        '\t"time"',
        "",
        '\t"github.com/Cenvora/veeam-spc/go/vspc/models"',
        ")",
        "",
        "var (",
        "\t_ json.RawMessage",
        "\t_ time.Time",
        "\t_ models.Time",
        ")",
        "",
    ]
    names: set[str] = set(GO_RESERVED)

    def claim(n: str) -> str:
        if n in names:
            raise SystemExit(f"Go name {n} clashes")
        names.add(n)
        return n

    for op in sorted(ops.values(), key=lambda o: o.op_id):
        if snake(op.op_id) in CLIENT_METHODS:
            continue
        method = claim(op.op_id[0].upper() + op.op_id[1:])
        req = [p for p in op.params.values() if p.required]
        # A parameter renamed between versions (date-time -> dateTime) is one field, sent
        # under its snake_case name so the core picks the spelling the server's version uses.
        opt, keys = [], {}
        for p in op.params.values():
            if p.required:
                continue
            f = go_ident(p.name)
            if f in keys:
                keys[f] = snake(p.name)
            else:
                keys[f] = p.name
                opt.append(p)
        params_t = claim(method + "Params") if opt else ""
        if opt:
            out.append(f"// {params_t} holds the optional parameters of {method}.")
            out.append(f"type {params_t} struct {{")
            for p in opt:
                t = go_param_type(p.py_type)
                out.append(f"\t{go_ident(p.name)} {t if t.startswith('[]') or t == 'any' else '*' + t}")
            out += ["}", ""]
        # Arguments: required parameters in spec order, then the body, then the optional ones.
        args = ["ctx context.Context"]
        locals_: dict[str, str] = {}
        for p in req:
            local = go_local(p.name)
            base, n = local, 2
            while local in locals_.values():
                local, n = f"{base}{n}", n + 1
            locals_[p.name] = local
            args.append(f"{local} {go_param_type(p.py_type)}")
        body = "nil"
        if op.body == "json":
            bt = go_type(em, op.body_schema, "models.")
            args.append(f"body {go_field_type(bt)}")
            body = "body"
        elif op.body != "none":
            args.append("body any")
            body = "body"
        if opt:
            args.append(f"params *{params_t}")
        # Return type: decoded JSON, raw bytes for binary responses, or nothing.
        if op.response == "json":
            rt = go_type(em, op.resp_schema, "models.")
            ret = go_field_type(rt) if not rt.startswith(("[]", "map[")) else rt
        elif op.response == "binary":
            ret = "json.RawMessage"
        else:
            ret = ""
        avail = f"API {version_str(op.since)}+" + (
            "" if op.until == versions[-1] else f", removed after {version_str(op.until)}"
        )
        summary = first_sentence(op.summary).replace("\\\\", "\\")
        out.append(f"// {method} calls {op.method} {op.path}" + (f": {summary.rstrip('.')}." if summary else "."))
        out.append(f"// Available in {avail}.")
        sig = f"func (c *Client) {method}({', '.join(args)})"
        out.append(f"{sig} ({ret}, error) {{" if ret else f"{sig} error {{")
        out.append(f"\tp := Params{{{', '.join(f'{json.dumps(n)}: {v}' for n, v in locals_.items())}}}")
        if opt:
            out.append("\tif params != nil {")
            for p in opt:
                f = go_ident(p.name)
                deref = "" if go_param_type(p.py_type).startswith("[]") or go_param_type(p.py_type) == "any" else "*"
                out.append(f"\t\tif params.{f} != nil {{\n\t\t\tp[{json.dumps(keys[f])}] = {deref}params.{f}\n\t\t}}")
            out.append("\t}")
        if body == "body" and op.body == "json":
            out.append("\tvar b any\n\tif body != nil {\n\t\tb = body\n\t}")
            body = "b"
        if ret:
            out.append(f"\treturn callTyped[{ret}](ctx, c, {json.dumps(op.op_id)}, p, {body})")
        else:
            out.append(f"\t_, err := c.Call(ctx, {json.dumps(op.op_id)}, p, {body})\n\treturn err")
        out += ["}", ""]
        if op.paginated and op.response == "json":
            data = None
            if op.resp_schema and "$ref" in op.resp_schema and ref_name(op.resp_schema) in em.schemas:
                data = em.all_fields(ref_name(op.resp_schema)).get("data")
            it = (
                go_type(em, data[0].get("items"), "models.", (data[1], "data"))
                if data and data[0].get("type") == "array"
                else "json.RawMessage"
            )
            all_m = claim(method + "All")
            all_args = [a for a in args if a.split(" ", 1)[0] != "body"]
            out.append(f"// {all_m} fetches every page of {method} and returns the items.")
            out.append("// Offset and Limit in params are ignored.")
            out.append(f"func (c *Client) {all_m}({', '.join(all_args)}) ([]{it}, error) {{")
            out.append(f"\tp := Params{{{', '.join(f'{json.dumps(n)}: {v}' for n, v in locals_.items())}}}")
            if opt:
                out.append("\tif params != nil {")
                for p in opt:
                    if p.name in ("Offset", "Limit"):
                        continue
                    f = go_ident(p.name)
                    deref = (
                        "" if go_param_type(p.py_type).startswith("[]") or go_param_type(p.py_type) == "any" else "*"
                    )
                    out.append(
                        f"\t\tif params.{f} != nil {{\n\t\t\tp[{json.dumps(p.name)}] = {deref}params.{f}\n\t\t}}"
                    )
                out.append("\t}")
            out.append(f"\treturn callAllTyped[{it}](ctx, c, {json.dumps(op.op_id)}, p)")
            out += ["}", ""]
    return "\n".join(out)


def hoist_responses(ops: dict[str, Op], schemas: dict) -> dict:
    """Name each inline response object like the 0.x SDK did: GetCompaniesResponse200."""
    for op in ops.values():
        schema = op.resp_schema
        if not schema or "$ref" in schema or "properties" not in schema:
            continue
        name = "".join(w.capitalize() for w in snake(op.op_id).split("_")) + "Response" + op.resp_code
        if name in schemas and schemas[name] != schema:
            raise SystemExit(f"response model {name} clashes with a component schema")
        schemas[name] = schema
        op.resp_schema = {"$ref": f"#/components/schemas/{name}"}
    return schemas


def main() -> int:
    specs = sorted((ROOT / "specs").glob("vspc_rest_*.oas3.json"), key=lambda f: version_key(f.name))
    if not specs:
        raise SystemExit("no specs found in specs/")
    ops, versions = merge(specs)
    em = ModelEmitter(hoist_responses(ops, merge_schemas(specs)))
    targets = {
        ROOT / "crates/veeam-spc-core/src/generated.rs": gen_rust(ops, versions),
        ROOT / "python/veeam_spc/_api.pyi": gen_pyi(ops, versions, em),
        ROOT / "python/veeam_spc/models.pyi": gen_models_pyi(em, versions),
        ROOT / "python/veeam_spc/_model_specs.py": gen_model_specs(em, ops),
        ROOT / "go/vspc/operations.go": gen_go(ops, versions),
        ROOT / "go/vspc/models/models_gen.go": gen_go_models(em, versions),
        ROOT / "go/vspc/api_gen.go": gen_go_api(ops, versions, em),
    }
    gofmt = shutil.which("gofmt")
    for path, text in targets.items():
        if path.suffix == ".go" and path.name != "operations.go":
            # Struct fields align in runs that comments split; gofmt does that exactly.
            if not gofmt:
                raise SystemExit("gofmt not found: install Go to regenerate the Go models")
            text = subprocess.run(
                [gofmt], input=text, capture_output=True, text=True, encoding="utf-8", check=True
            ).stdout
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")
    removed = sum(1 for o in ops.values() if o.until != versions[-1])
    print(
        f"{len(specs)} specs ({version_str(versions[0])}..{version_str(versions[-1])}): "
        f"{len(ops)} operations, {removed} removed in later versions"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
