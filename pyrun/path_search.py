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
            pass
        case _:
            return
    match check:
        case ast.Call(
            func=ast.Attribute(value=ast.Name(id=name), attr="is_dir"),
            args=[],
            keywords=[],
        ) if name == entry:
            pass
        case _:
            return
    excluded_name = basename_member(excluded, entry, lower=False)
    wanted_name = basename_member(wanted, entry, lower=True)
    if excluded_name is None or wanted_name is None:
        return
    excluded.left = fast_basename(entry, excluded_name)
    wanted.left.func.value = fast_basename(entry, wanted_name)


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
