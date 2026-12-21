"""Recognize the literal os.walk search that Pyrun can replace with one call."""

import ast
import builtins
from itertools import product


_WALK = """\
for _root, _dirs, _files in os.walk(_base):
{depth}    for _file in _files:
        if not _file.endswith(SUFFIXES):
            continue
        _path = os.path.join(_root, _file)
        try:
{size}            _text = open(_path, errors='replace').read()
        except Exception:
            continue
        for _term in _terms:
            if _term in _text:
                _hits[_term].append(os.path.relpath(_path, _base))
"""
_DEPTH = """\
    _rel = os.path.relpath(_root, _base)
    if _rel.count(os.sep) > DEPTH:
        continue
"""
_SIZE = """\
            if os.path.getsize(_path) > SIZE:
                continue
"""
_WALKS = tuple(
    ast.parse(_WALK.format(depth=depth, size=size)).body[0]
    for depth, size in product(("", _DEPTH), ("", _SIZE))
)
_IMPORTS = {"os", "re"}
_RESERVED = set(vars(builtins)) | _IMPORTS


def _match_shape(
    pattern: object, node: object, bindings: dict[str, str | ast.expr]
) -> bool:
    """Match all AST fields, binding underscore names and uppercase expressions."""
    if isinstance(pattern, ast.Name):
        if pattern.id.isupper():
            return (
                isinstance(node, ast.expr)
                and bindings.setdefault(pattern.id, node) is node
            )
        if pattern.id.startswith("_"):
            return (
                isinstance(node, ast.Name)
                and type(node.ctx) is type(pattern.ctx)
                and bindings.setdefault(pattern.id, node.id) == node.id
            )
    if type(pattern) is not type(node):
        return False
    if isinstance(pattern, ast.AST):
        return all(
            _match_shape(value, getattr(node, field), bindings)
            for field, value in ast.iter_fields(pattern)
        )
    if isinstance(pattern, list):
        return len(pattern) == len(node) and all(
            _match_shape(left, right, bindings) for left, right in zip(pattern, node)
        )
    return pattern == node


def _string_literals(node: object) -> tuple[str, ...] | None:
    match node:
        case ast.List(elts=items) | ast.Tuple(elts=items):
            if items and all(
                isinstance(item, ast.Constant)
                and isinstance(item.value, str)
                and item.value
                for item in items
            ):
                return tuple(item.value for item in items)
    return None


def _is_hits_initializer(node: ast.expr, terms: str, names: set[str]) -> bool:
    match node:
        case ast.DictComp(
            key=ast.Name(id=key),
            value=ast.List(elts=[]),
            generators=[
                ast.comprehension(
                    target=ast.Name(id=target),
                    iter=ast.Name(id=source),
                    ifs=[],
                    is_async=0,
                )
            ],
        ):
            return key == target and source == terms and target not in names | _RESERVED
    return False


def _valid_setup(stmts: list[ast.stmt], base: str, terms: str, hits: str) -> bool:
    names = {base, terms, hits}
    assigned: dict[str, ast.expr] = {}
    imports: set[str] = set()
    for stmt in stmts:
        match stmt:
            case ast.Import(names=aliases):
                for alias in aliases:
                    if alias.asname is not None or alias.name not in _IMPORTS - imports:
                        return False
                    imports.add(alias.name)
            case ast.Assign(targets=[ast.Name(id=name)], value=value):
                if (
                    name not in names
                    or name in assigned
                    or (name == hits and terms not in assigned)
                ):
                    return False
                assigned[name] = value
            case _:
                return False
    if assigned.keys() != names:
        return False
    return (
        _valid_base(assigned[base])
        and _valid_terms(assigned[terms])
        and _is_hits_initializer(assigned[hits], terms, names)
    )


def _valid_base(node: ast.expr) -> bool:
    match node:
        case ast.Constant(value=str() as value):
            return bool(value) and "\0" not in value
    return False


def _valid_terms(node: ast.expr) -> bool:
    terms = _string_literals(node)
    return (
        terms is not None
        and len(terms) == len(set(terms))
        and all(
            len(term) <= 100_000
            and term.isascii()
            and "\0" not in term
            and term.splitlines() == [term]
            for term in terms
        )
    )


def _result_expr(expr: ast.expr, names: set[str]) -> bool:
    match expr:
        case ast.Name(id=name):
            return name in names
        case ast.Constant(value=str() | int()):
            return True
        case ast.Subscript(value=value, slice=index):
            return _result_expr(value, names) and _result_expr(index, names)
        case ast.Slice(lower=lower, upper=upper, step=step):
            return all(
                part is None or _result_expr(part, names)
                for part in (lower, upper, step)
            )
        case ast.Call(func=ast.Name(id="len"), args=[value], keywords=[]):
            return _result_expr(value, names)
    return False


def _valid_tail(
    stmts: list[ast.stmt], names: set[str], final_hits: str | None = None
) -> bool:
    for index, stmt in enumerate(stmts):
        match stmt:
            case ast.Expr(value=ast.Name(id=name)) if name == final_hits:
                return index == len(stmts) - 1
            case ast.Expr(
                value=ast.Call(func=ast.Name(id="print"), args=args, keywords=[])
            ):
                if not all(_result_expr(arg, names) for arg in args):
                    return False
            case ast.For(target=ast.Name(id=name), iter=items, body=body, orelse=[]):
                if name in names | _RESERVED or not _result_expr(items, names):
                    return False
                if not _valid_tail(body, names | {name}):
                    return False
            case _:
                return False
    return True


def _suffixes(node: object) -> tuple[str, ...] | None:
    match node:
        case ast.Constant(value=str() as suffix) if suffix:
            return (suffix,)
        case ast.Tuple():
            return _string_literals(node)
    return None


def _limit(node: object) -> int | None:
    if isinstance(node, ast.Constant) and type(node.value) is int and node.value >= 0:
        return node.value
    return None


def match_search(
    module: ast.Module,
) -> tuple[int, str, str, str, tuple[str, ...], int | None, int | None] | None:
    """Return (walk index, base, terms, hits, suffixes, separator limit, byte limit).

    This checks source bindings only. The caller must supply the standard os
    module (if not imported) and standard builtins used by the matched code.
    """
    for index, stmt in enumerate(module.body):
        if isinstance(stmt, ast.For):
            break
    else:
        return None

    bindings: dict[str, str | ast.expr] = {}
    for pattern in _WALKS:
        bindings.clear()
        if _match_shape(pattern, stmt, bindings):
            break
    else:
        return None

    names = [name for name in bindings.values() if isinstance(name, str)]
    if len(names) != len(set(names)) or _RESERVED.intersection(names):
        return None
    base, terms, hits = (bindings[key] for key in ("_base", "_terms", "_hits"))
    assert isinstance(base, str) and isinstance(terms, str) and isinstance(hits, str)
    suffixes = _suffixes(bindings["SUFFIXES"])
    depth = _limit(bindings.get("DEPTH"))
    size = _limit(bindings.get("SIZE"))
    if (
        suffixes is None
        or ("DEPTH" in bindings and depth is None)
        or ("SIZE" in bindings and size is None)
    ):
        return None
    if not _valid_setup(module.body[:index], base, terms, hits):
        return None
    if not _valid_tail(module.body[index + 1 :], {hits, terms}, hits):
        return None
    return index, base, terms, hits, suffixes, depth, size
