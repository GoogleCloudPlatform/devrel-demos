# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Typed Python stubs from MCP tool schemas.

Each server becomes one module of the `tools` package in the sandbox
(`from tools import fleet, gke, ...`). Each read tool becomes a function with
keyword-only parameters from its `inputSchema` and a return type from its
`outputSchema`:

- objects with properties become TypedDicts, enums become Literals, `$defs`
  become shared classes, arrays become lists;
- a tool without an output schema returns `dict[str, Any]`, and MCP Toolbox's
  SQL tools return `list[dict[str, Any]]` (the bridge parses their rows);
- fields the bridge decodes from JSON strings (see adapters.py) are typed Any;
- nesting deeper than `max_depth` becomes `dict[str, Any]`, which keeps the
  stubs of the larger Google API schemas readable.

The generated modules use Python 3.11+ syntax; the stock sandbox image runs a
newer Python.
"""

from __future__ import annotations

import dataclasses
import json
import keyword
import re
import textwrap
from typing import Any

from .. import adapters

GENERATOR_VERSION = "1"

_PRIMITIVES = {"string": "str", "integer": "int", "number": "float", "boolean": "bool", "null": "None"}
_IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def pascal(name: str) -> str:
    parts = re.split(r"[^A-Za-z0-9]+", name)
    out = "".join(p[:1].upper() + p[1:] for p in parts if p)
    if not out or out[0].isdigit():
        out = "T" + out
    return out


def singular(word: str) -> str:
    lower = word.lower()
    if lower.endswith(("series", "status", "ss")):
        return word + "Item"
    if lower.endswith("ies") and len(word) > 4:
        return word[:-3] + "y"
    if lower.endswith(("sses", "xes", "zes", "ches", "shes")):
        return word[:-2]
    if lower.endswith("s"):
        return word[:-1]
    return word + "Item"


_MARKERS = re.compile(r"^((Required|Optional|Output only|Deprecated)\.\s*)+")
_ABBREVIATIONS = ("e.g.", "i.e.", "etc.", "vs.", "approx.")


def summary(text: str | None, limit: int, sentences: int = 1) -> str:
    """The first sentences of a description, without Required./Optional. markers."""
    if not text:
        return ""
    text = _MARKERS.sub("", " ".join(str(text).split()))
    masked = text
    for abbr in _ABBREVIATIONS:
        masked = masked.replace(abbr, abbr.replace(".", "\0"))
    ends = [m.start() for m in re.finditer(r"(?<=[.!?])\s", masked)]
    if len(ends) >= sentences:
        text = text[: ends[sentences - 1]]
    if len(text) > limit:
        text = text[: limit - 3].rstrip() + "..."
    return text


def first_sentence(text: str | None, limit: int) -> str:
    return summary(text, limit, 1)


def py_name(name: str) -> str:
    """A valid parameter name for a JSON property name."""
    out = re.sub(r"[^A-Za-z0-9_]", "_", name)
    if not out or out[0].isdigit():
        out = "_" + out
    if keyword.iskeyword(out) or out in ("call", "Any"):
        out += "_"
    return out


def _canon(schema: Any) -> str:
    return json.dumps(schema, sort_keys=True, separators=(",", ":"))


@dataclasses.dataclass
class _Class:
    name: str
    source: str
    deps: set[str]


@dataclasses.dataclass
class ToolStub:
    server: str
    name: str
    source: str  # the function definition
    deps: set[str]  # classes the function needs, directly or not
    index_line: str


class ModuleBuilder:
    """Builds the stub module of one server."""

    def __init__(self, server: str, title: str = "", *, rows: bool = False, max_depth: int = 3,
                 max_classes_per_tool: int = 40) -> None:
        self.server = server
        self.title = title or server
        self.rows = rows
        self.max_depth = max_depth
        self.max_classes_per_tool = max_classes_per_tool
        self.classes: dict[str, _Class] = {}
        self._def_names: dict[tuple[str, str], str] = {}  # (def name, schema) -> class name
        self._in_progress: set[str] = set()
        self.tools: dict[str, ToolStub] = {}
        self._tool_class_count = 0

    # ---- types

    def _new_class_name(self, base: str) -> str:
        name = base
        i = 2
        while name in self.classes or name in self._in_progress:
            name = f"{base}{i}"
            i += 1
        return name

    def _resolve_ref(self, ref: str, root: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
        for prefix in ("#/$defs/", "#/definitions/"):
            if ref.startswith(prefix):
                key = ref[len(prefix):]
                defs = root.get("$defs") or root.get("definitions") or {}
                target = defs.get(key)
                if isinstance(target, dict):
                    return key, target
        return None

    def type_of(self, schema: Any, *, hint: str, depth: int, root: dict[str, Any], deps: set[str],
                comments: bool) -> str:
        if not isinstance(schema, dict) or not schema:
            return "Any"
        if "$ref" in schema:
            resolved = self._resolve_ref(schema["$ref"], root)
            if resolved is None:
                return "Any"
            def_name, target = resolved
            return self._def_class(def_name, target, depth=depth, root=root, deps=deps)
        if "const" in schema:
            return f"Literal[{json.dumps(schema['const'])}]"
        if "enum" in schema and isinstance(schema["enum"], list) and schema["enum"]:
            values = [v for v in schema["enum"] if v is not None]
            lit = f"Literal[{', '.join(json.dumps(v) for v in values)}]" if values else "None"
            return lit + (" | None" if None in schema["enum"] and values else "")
        for key in ("anyOf", "oneOf"):
            if isinstance(schema.get(key), list):
                members = []
                for i, sub in enumerate(schema[key]):
                    t = self.type_of(sub, hint=f"{hint}{i + 1}" if i else hint, depth=depth, root=root,
                                     deps=deps, comments=comments)
                    if t not in members:
                        members.append(t)
                return _union(members)
        if isinstance(schema.get("allOf"), list) and len(schema["allOf"]) == 1:
            return self.type_of(schema["allOf"][0], hint=hint, depth=depth, root=root, deps=deps,
                                comments=comments)
        types_ = schema.get("type")
        if isinstance(types_, list):
            members = []
            for t in types_:
                sub = dict(schema)
                sub["type"] = t
                mt = self.type_of(sub, hint=hint, depth=depth, root=root, deps=deps, comments=comments)
                if mt not in members:
                    members.append(mt)
            return _union(members)
        if types_ == "array":
            items = schema.get("items")
            if not items:
                return "list[Any]"
            return f"list[{self.type_of(items, hint=singular(hint), depth=depth, root=root, deps=deps, comments=comments)}]"
        if types_ == "object" or (types_ is None and "properties" in schema):
            props = schema.get("properties")
            if isinstance(props, dict) and props:
                if depth > self.max_depth or self._tool_class_count >= self.max_classes_per_tool:
                    return "dict[str, Any]"
                return self._object_class(hint, schema, depth=depth, root=root, deps=deps, comments=comments)
            extra = schema.get("additionalProperties")
            if isinstance(extra, dict) and extra:
                return f"dict[str, {self.type_of(extra, hint=hint + 'Value', depth=depth + 1, root=root, deps=deps, comments=comments)}]"
            return "dict[str, Any]"
        if isinstance(types_, str) and types_ in _PRIMITIVES:
            return _PRIMITIVES[types_]
        return "Any"

    def _def_class(self, def_name: str, schema: dict[str, Any], *, depth: int, root: dict[str, Any],
                   deps: set[str]) -> str:
        key = (def_name, _canon(schema))
        if key in self._def_names:
            name = self._def_names[key]
            deps.add(name)
            return name
        is_object = isinstance(schema.get("properties"), dict) and schema["properties"]
        if not is_object:
            # An alias-like def (enum, array, primitive): inline its type.
            return self.type_of(schema, hint=pascal(def_name), depth=depth, root=root, deps=deps, comments=False)
        if depth > self.max_depth or self._tool_class_count >= self.max_classes_per_tool:
            return "dict[str, Any]"
        name = self._new_class_name(pascal(def_name))
        self._def_names[key] = name
        self._object_class(name, schema, depth=depth, root=root, deps=deps, comments=False, exact_name=True)
        return name

    def _object_class(self, hint: str, schema: dict[str, Any], *, depth: int, root: dict[str, Any],
                      deps: set[str], comments: bool, exact_name: bool = False) -> str:
        name = hint if exact_name else self._new_class_name(hint)
        self._in_progress.add(name)
        self._tool_class_count += 1
        own_deps: set[str] = set()
        required = set(schema.get("required") or [])
        props: dict[str, Any] = schema["properties"]
        # Classes nested in a tool's result are named after the tool: GetPodStatusPod, not GetPodStatusResultPod.
        child_base = name[: -len("Result")] if depth == 0 and name.endswith("Result") else name
        fields = []
        for prop, sub in props.items():
            ftype = self.type_of(sub, hint=child_base + pascal(prop), depth=depth + 1, root=root, deps=own_deps,
                                 comments=comments)
            if required and prop not in required:
                ftype = f"NotRequired[{ftype}]"
            note = first_sentence(sub.get("description") if isinstance(sub, dict) else None, 72) if comments else ""
            fields.append((prop, ftype, note))
        total = "" if required else ", total=False"
        doc = first_sentence(schema.get("description"), 100) if comments else ""
        if all(_IDENT.match(p) and not keyword.iskeyword(p) for p, _, _ in fields):
            lines = [f"class {name}(TypedDict{total}):"]
            if doc:
                lines.append(f"    {_docstring(doc)}")
            for prop, ftype, note in fields:
                lines.append(f"    {prop}: {ftype}" + (f"  # {note}" if note else ""))
            if len(lines) == 1:
                lines.append("    pass")
        else:
            body = ", ".join(f"{json.dumps(p)}: {json.dumps(t)}" for p, t, _ in fields)
            lines = [f"{name} = TypedDict({json.dumps(name)}, {{{body}}}{total})"]
        self._in_progress.discard(name)
        self.classes[name] = _Class(name, "\n".join(lines), own_deps)
        deps.add(name)
        return name

    # ---- functions

    def add_tool(self, tool: dict[str, Any]) -> ToolStub:
        """Adds one tool (a tools/list entry as JSON) and returns its stub."""
        name = tool["name"]
        self._tool_class_count = 0
        base = pascal(name)
        deps: set[str] = set()
        input_schema = tool.get("inputSchema") or {}
        props = input_schema.get("properties") or {}
        required = set(input_schema.get("required") or [])

        params = []
        arg_items = []
        doc_args = []
        for prop in sorted(props, key=lambda p: (p not in required, 0)):
            sub = props[prop]
            pname = py_name(prop)
            ptype = self.type_of(sub, hint=base + pascal(prop), depth=1, root=input_schema, deps=deps, comments=True)
            if prop in required:
                params.append(f"{pname}: {ptype}")
            else:
                params.append(f"{pname}: {_optional(ptype)} = None")
            arg_items.append(f"{json.dumps(prop)}: {pname}")
            desc = summary(sub.get("description") if isinstance(sub, dict) else None, 200, 2)
            if desc:
                doc_args.append(f"{pname}: {desc}")

        ret = self._return_type(tool, base, deps)
        description = first_sentence(tool.get("description"), 300)
        doc_lines = [description or f"Calls {name} on {self.title}."]
        if doc_args:
            doc_lines += ["", "Args:"] + [f"  {a}" for a in doc_args]
        signature = f"def {name}(*, {', '.join(params)}) -> {ret}:" if params else f"def {name}() -> {ret}:"
        body = [signature, textwrap.indent(_docstring("\n".join(doc_lines)), "    "),
                f"    return _call({json.dumps(self.server)}, {json.dumps(name)}, {{{', '.join(arg_items)}}})"]
        source = "\n".join(body)
        stub = ToolStub(self.server, name, source, self._closure(deps), self._index_line(tool, props, required))
        self.tools[name] = stub
        return stub

    def _return_type(self, tool: dict[str, Any], base: str, deps: set[str]) -> str:
        if self.rows:
            return "list[dict[str, Any]]"
        schema = tool.get("outputSchema")
        if not isinstance(schema, dict) or not schema:
            return "dict[str, Any]"
        decoded = set(adapters.json_fields(self.server, tool["name"]))
        if decoded and isinstance(schema.get("properties"), dict):
            schema = dict(schema)
            props = {}
            for prop, sub in schema["properties"].items():
                if prop in decoded:
                    is_list = isinstance(sub, dict) and sub.get("type") == "array"
                    props[prop] = {"type": "array"} if is_list else {}
                    props[prop]["description"] = "Decoded from the JSON string the server returns."
                else:
                    props[prop] = sub
            schema["properties"] = props
        return self.type_of(schema, hint=base + "Result", depth=0, root=schema, deps=deps, comments=True)

    def _closure(self, deps: set[str]) -> set[str]:
        seen: set[str] = set()
        todo = list(deps)
        while todo:
            n = todo.pop()
            if n in seen or n not in self.classes:
                continue
            seen.add(n)
            todo.extend(self.classes[n].deps)
        return seen

    def _index_line(self, tool: dict[str, Any], props: dict[str, Any], required: set[str]) -> str:
        names = [p for p in props if p in required] + [f"{p}?" for p in props if p not in required]
        if len(names) > 6:
            names = names[:6] + ["..."]
        summary = first_sentence(tool.get("description"), 110)
        return f"{self.server}.{tool['name']}({', '.join(names)}): {summary}"

    # ---- output

    def class_sources(self, names: set[str] | None = None) -> list[str]:
        """Class definitions in a stable order (dependencies come later; annotations are lazy)."""
        chosen = sorted(self.classes) if names is None else sorted(n for n in names if n in self.classes)
        return [self.classes[n].source for n in chosen]

    def module_source(self) -> str:
        head = [
            f'"""Typed stubs for the read tools of {self.title}. Generated from the server\'s tools/list."""',
            "",
            "from __future__ import annotations",
            "",
            "from typing import Any, Literal, NotRequired, TypedDict",
            "",
            "from ._bridge import call as _call",
            "",
            "__all__ = [" + ", ".join(json.dumps(t) for t in sorted(self.tools)) + "]",
        ]
        parts = ["\n".join(head)]
        parts += self.class_sources()
        parts += [self.tools[t].source for t in sorted(self.tools)]
        return "\n\n\n".join(parts) + "\n"

    def stub_for(self, tool: str) -> str:
        """What get_tool_stubs shows the model for one tool."""
        stub = self.tools[tool]
        parts = self.class_sources(stub.deps) + [stub.source]
        return "\n\n".join(parts)


def _union(members: list[str]) -> str:
    if "Any" in members:
        return "Any"
    flat = []
    for m in members:
        if m not in flat:
            flat.append(m)
    if len(flat) == 1:
        return flat[0]
    non_none = [m for m in flat if m != "None"]
    return " | ".join(non_none + (["None"] if "None" in flat else []))


def _optional(t: str) -> str:
    if t == "Any" or t.endswith("| None") or t == "None":
        return t
    return f"{t} | None"


def _docstring(text: str) -> str:
    text = text.replace("\\", "\\\\").replace('"""', '\\"\\"\\"')
    if "\n" not in text:
        return f'"""{text}"""'
    return f'"""{text}\n"""'


@dataclasses.dataclass
class StubBundle:
    """The `tools` package for one set of tool listings."""

    modules: dict[str, ModuleBuilder]
    digest: str

    def files(self, runtime_source: str) -> dict[str, str]:
        init = (
            '"""Typed MCP read tools. Import a server module, for example: from tools import fleet"""\n\n'
            "from ._bridge import ToolError, parallel\n\n"
            '__all__ = ["ToolError", "parallel"]\n'
        )
        out = {"tools/__init__.py": init, "tools/_bridge.py": runtime_source}
        for name, mod in self.modules.items():
            out[f"tools/{name}.py"] = mod.module_source()
        return out

    def find(self, qualified: str) -> tuple[ModuleBuilder, str] | None:
        """Looks up 'server.tool' or a bare tool name."""
        if "." in qualified:
            server, _, tool = qualified.partition(".")
            mod = self.modules.get(server)
            if mod and tool in mod.tools:
                return mod, tool
            return None
        for mod in self.modules.values():
            if qualified in mod.tools:
                return mod, qualified
        return None

    def index(self) -> list[str]:
        lines = []
        for mod in self.modules.values():
            lines += [mod.tools[t].index_line for t in mod.tools]
        return lines


def build_bundle(listings: dict[str, tuple[str, bool, list[dict[str, Any]]]], digest: str) -> StubBundle:
    """listings: server -> (title, rows, tools as JSON). Tools keep their listed order."""
    modules = {}
    for server, (title, rows, tools) in listings.items():
        mod = ModuleBuilder(server, title, rows=rows)
        for tool in tools:
            mod.add_tool(tool)
        modules[server] = mod
    return StubBundle(modules, digest)
