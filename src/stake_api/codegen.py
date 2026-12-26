"""Generates routes.json and _generated.py from the JavaScript on stake.com."""

from __future__ import annotations

import argparse
import json
import keyword
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.error import URLError

HERE = Path(__file__).parent
_DOC = "{kind:`Document`"
_TOKEN = re.compile(r"`((?:\\.|[^`\\])*)`|\"((?:\\.|[^\"\\])*)\"|'((?:\\.|[^'\\])*)'|(!0|!1|void 0)|([A-Za-z_$][\w$]*)(?=\s*:)", re.S)
_CHUNK = re.compile(r"((?:chunks|entry|nodes|workers)/[\w.\-]+\.m?js)|[\"'`]\./([\w.\-]+\.mjs)[\"'`]")
_CASINO = re.compile(r"\(`([a-z][a-z0-9-]*/[a-zA-Z]+)`")
_SLUG = re.compile(r"slug:`([\w-]+)`,apiUrl")


def download() -> dict[str, str]:
    from .client import Stake
    from .transport import StakeError

    http = Stake().http
    http.timeout = 20

    def get(name: str) -> str:
        for _ in range(3):
            try:
                return http.fetch("GET", f"/_app/immutable/{name}")
            except (TimeoutError, URLError):
                continue
        raise StakeError(f"could not download {name}")

    todo = {m[0] for m in _CHUNK.findall(http.fetch("GET", "/")) if m[0]}
    out: dict[str, str] = {}
    with ThreadPoolExecutor(8) as pool:
        while todo:
            names = list(todo)
            out |= zip(names, pool.map(get, names))
            todo = set()
            for name in names:
                folder = name.split("/")[0]
                todo |= {m[0] or f"{folder}/{m[1]}" for m in _CHUNK.findall(out[name])} - out.keys()
    return out


def _literal(src: str, start: int) -> str:
    depth, quote, i = 0, None, start
    while i < len(src):
        ch = src[i]
        if quote:
            if ch == "\\":
                i += 1
            elif ch == quote:
                quote = None
        elif ch in "`\"'":
            quote = ch
        elif ch in "{[":
            depth += 1
        elif ch in "}]":
            depth -= 1
            if not depth:
                return src[start : i + 1]
        i += 1
    raise ValueError("unbalanced document")


def _to_json(m: re.Match) -> str:
    text = next((g for g in m.groups()[:3] if g is not None), None)
    if text is not None:
        return json.dumps(text.replace("\\`", "`").replace("\\n", "\n").replace('\\"', '"'))
    if m[4]:
        return {"!0": "true", "!1": "false", "void 0": "null"}[m[4]]
    return json.dumps(m[5])


def _value(v: dict) -> str:
    match v["kind"]:
        case "Variable":
            return "$" + v["name"]["value"]
        case "ListValue":
            return "[" + ", ".join(map(_value, v["values"])) + "]"
        case "ObjectValue":
            return "{" + ", ".join(f"{f['name']['value']}: {_value(f['value'])}" for f in v["fields"]) + "}"
        case "StringValue":
            return json.dumps(v["value"])
        case "BooleanValue":
            return "true" if v["value"] else "false"
        case "NullValue":
            return "null"
        case _:
            return str(v["value"])


def _type(t: dict) -> str:
    match t["kind"]:
        case "NonNullType":
            return _type(t["type"]) + "!"
        case "ListType":
            return f"[{_type(t['type'])}]"
        case _:
            return t["name"]["value"]


def _args(args: list | None) -> str:
    return "(" + ", ".join(f"{a['name']['value']}: {_value(a['value'])}" for a in args) + ")" if args else ""


def _directives(node: dict) -> str:
    return "".join(f" @{d['name']['value']}{_args(d.get('arguments'))}" for d in node.get("directives") or [])


def _select(s: dict | None) -> str:
    if not s:
        return ""
    out = []
    for n in s["selections"]:
        if n["kind"] == "Field":
            alias = f"{n['alias']['value']}: " if n.get("alias") else ""
            out.append(alias + n["name"]["value"] + _args(n.get("arguments")) + _directives(n) + _select(n.get("selectionSet")))
        elif n["kind"] == "FragmentSpread":
            out.append("..." + n["name"]["value"] + _directives(n))
        else:
            on = f" on {n['typeCondition']['name']['value']}" if n.get("typeCondition") else ""
            out.append("..." + on + _directives(n) + _select(n["selectionSet"]))
    return " { " + " ".join(out) + " }"


def _definition(d: dict) -> str:
    if d["kind"] == "FragmentDefinition":
        return f"fragment {d['name']['value']} on {d['typeCondition']['name']['value']}{_directives(d)}{_select(d['selectionSet'])}"
    decl = []
    for v in d.get("variableDefinitions") or []:
        default = f" = {_value(v['defaultValue'])}" if v.get("defaultValue") else ""
        decl.append(f"${v['variable']['name']['value']}: {_type(v['type'])}{default}")
    head = f"({', '.join(decl)})" if decl else ""
    return f"{d['operation']} {d['name']['value']}{head}{_directives(d)}{_select(d['selectionSet'])}"


def snake(name: str) -> str:
    s = re.sub(r"[^\w]+", "_", name)
    s = re.sub(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])", "_", s).lower()
    return s + "_" if keyword.iskeyword(s) else s


def extract(sources: dict[str, str]) -> dict:
    ops: dict[str, dict] = {}
    slugs, casino = set(), set()
    for name in sorted(sources):
        src = sources[name]
        slugs.update(_SLUG.findall(src))
        casino.update(_CASINO.findall(src))
        at = src.find(_DOC)
        while at >= 0:
            defs = json.loads(_TOKEN.sub(_to_json, _literal(src, at)))["definitions"]
            at = src.find(_DOC, at + 1)
            op = next((d for d in defs if d["kind"] == "OperationDefinition"), None)
            if not op:
                continue
            rest = {d["name"]["value"]: d for d in defs if d["kind"] == "FragmentDefinition"}
            entry = {
                "name": op["name"]["value"],
                "type": op["operation"],
                "variables": {
                    v["variable"]["name"]["value"]: _type(v["type"]) + ("?" if v.get("defaultValue") else "")
                    for v in op.get("variableDefinitions") or []
                },
                "document": "\n".join([_definition(op), *map(_definition, rest.values())]),
            }
            base = key = f"{op['operation']}.{snake(entry['name'])}"
            n = 2
            while key in ops and ops[key]["document"] != entry["document"]:
                key, n = f"{base}_{n}", n + 1
            ops[key] = entry
    if not ops:
        raise ValueError("no operations found")
    routes = sorted(r for r in casino if r.split("/")[0] in slugs)
    return {"casino": routes, "operations": dict(sorted(ops.items()))}


_SCALARS = {"Int": "int", "Float": "float", "String": "str", "Boolean": "bool", "ID": "str"}


def _py_type(t: str) -> str:
    t = t.rstrip("?!")
    if t.startswith("["):
        return f"list[{_py_type(t[1:-1])}]"
    return _SCALARS.get(t, "dict" if t.endswith("Input") else "Any")


def render(routes: dict) -> str:
    out = ['"""Generated by codegen.py"""', "", "from __future__ import annotations", ""]
    out += ["from collections.abc import Iterator", "from typing import Any", "", ""]
    out += ["class _Namespace:", "    def __init__(self, client):", "        self._c = client", ""]
    for kind, cls in (("query", "Query"), ("mutation", "Mutation"), ("subscription", "Subscription")):
        out += ["", f"class {cls}(_Namespace):"]
        for key, op in routes["operations"].items():
            if op["type"] != kind:
                continue
            need = {v: t for v, t in op["variables"].items() if t.endswith("!")}
            free = {v: t for v, t in op["variables"].items() if v not in need}
            arg = {v: v + "_" if keyword.iskeyword(v) else v for v in op["variables"]}
            sig = [f"{arg[v]}: {_py_type(t)}" for v, t in need.items()]
            sig += [f"{arg[v]}: {_py_type(t)} | None = None" for v, t in free.items()]
            params = f", *, {', '.join(sig)}" if sig else ""
            passed = "{" + ", ".join(f'"{v}": {arg[v]}' for v in op["variables"]) + "}"
            doc = ", ".join(f"{v}: {t.rstrip('?')}" for v, t in op["variables"].items())
            returns, call = ("Iterator[dict]", "_events") if kind == "subscription" else ("dict", "_operation")
            out += [f"    def {key.split('.')[1]}(self{params}) -> {returns}:"]
            out += [f'        """{op["name"]}({doc})"""', f'        return self._c.{call}("{key}", {passed})', ""]
    out += ["", "class Casino(_Namespace):", '    """/_api/casino routes. Keyword arguments become the JSON body."""', ""]
    out += ["    def active_bet(self, game: str) -> dict:", '        return self._c._casino(f"active-bet/{game}", {})', ""]
    for r in routes["casino"]:
        out += [f"    def {snake(r)}(self, **body) -> dict:", f'        return self._c._casino("{r}", body)', ""]
    return "\n".join(out).rstrip() + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--source", type=Path, help="folder of saved .mjs files to use instead of downloading")
    a = ap.parse_args()
    if a.source:
        sources = {p.name: p.read_text("utf8") for p in a.source.iterdir()}
    else:
        sources = download()
    routes = extract(sources)
    (HERE / "routes.json").write_text(json.dumps(routes, indent=1, ensure_ascii=False) + "\n", "utf8", newline="\n")
    (HERE / "_generated.py").write_text(render(routes), "utf8", newline="\n")
    kinds = [o["type"] for o in routes["operations"].values()]
    print(f"{kinds.count('query')} queries, {kinds.count('mutation')} mutations, "
          f"{kinds.count('subscription')} subscriptions, {len(routes['casino'])} casino routes")


if __name__ == "__main__":
    main()
