"""Avoid parsing every ancestor just to read a CPython 3.13 rglob basename."""

import ast
import os
import sys
from itertools import pairwise


def literal_path(node: ast.expr, constructor: str) -> bool:
    match node:
        case ast.Call(
            func=ast.Name(id=name), args=[ast.Constant(value=str())], keywords=[]
        ):
            return name == constructor
    return False


def basename_member(test: ast.expr, entry: str, *, lower: bool) -> ast.Attribute | None:
    match test:
        case ast.Compare(
            left=left,
            ops=[ast.In()],
            comparators=[
                ast.Set(elts=values) | ast.List(elts=values) | ast.Tuple(elts=values)
            ],
        ):
            if not all(
                isinstance(v, ast.Constant) and isinstance(v.value, str) for v in values
            ):
                return None
        case _:
            return None
    if lower:
        match left:
            case ast.Call(
                func=ast.Attribute(value=left, attr="lower"), args=[], keywords=[]
            ):
                pass
            case _:
                return None
    match left:
        case ast.Attribute(value=ast.Name(id=name), attr="name") if name == entry:
            return left
    return None


def fast_basename(entry: str, original: ast.Attribute) -> ast.expr:
    # rglob caches str(Path). Its final component is nonempty and has no slash.
    expr = ast.parse(f"{entry}.__str__().rpartition('/')[2]", mode="eval").body
    for node in ast.walk(expr):
        ast.copy_location(node, original)
    return expr


def optimize_guarded_loop(loop: ast.stmt, base: str) -> None:
    parts = guarded_rglob_loop_parts(loop, base)
    if parts is None:
        return
    entry, check, excluded, wanted = parts
    if not is_entry_is_dir_call(check, entry):
        return
    excluded_name = basename_member(excluded, entry, lower=False)
    wanted_name = basename_member(wanted, entry, lower=True)
    if excluded_name is None or wanted_name is None:
        return
    excluded.left = fast_basename(entry, excluded_name)
    wanted.left.func.value = fast_basename(entry, wanted_name)


def guarded_rglob_loop_parts(
    loop: ast.stmt, base: str
) -> tuple[str, ast.expr, ast.expr, ast.expr] | None:
    """Match `for entry in base.rglob("*")` guarded by `if check and excluded: continue`
    then `if wanted:`; return (entry, check, excluded, wanted)."""
    match loop:
        case ast.For(
            target=ast.Name(id=entry),
            iter=ast.Call(
                func=ast.Attribute(value=ast.Name(id=root), attr="rglob"),
                args=[ast.Constant(value="*")],
                keywords=[],
            ),
            body=[
                ast.If(
                    test=ast.BoolOp(op=ast.And(), values=[check, excluded]),
                    body=[ast.Continue()],
                    orelse=[],
                ),
                ast.If(test=wanted),
            ],
        ) if root == base:
            return entry, check, excluded, wanted
    return None


def is_entry_is_dir_call(check: ast.expr, entry: str) -> bool:
    match check:
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id=name), attr="is_dir"),
            args=[],
            keywords=[],
        ):
            return name == entry
    return False


def accelerate_path_searches(module: ast.Module) -> None:
    if (
        os.name != "posix"
        or sys.implementation.name != "cpython"
        or sys.version_info[:2] != (3, 13)
    ):
        return
    for previous, loop in pairwise(module.body):
        match previous, loop:
            case (
                ast.ImportFrom(
                    module="pathlib",
                    level=0,
                    names=[ast.alias(name="Path", asname=alias)],
                ),
                ast.For(
                    target=ast.Name(id=base),
                    iter=ast.List(elts=roots) | ast.Tuple(elts=roots),
                    body=[inner],
                ),
            ):
                if all(literal_path(root, alias or "Path") for root in roots):
                    optimize_guarded_loop(inner, base)
