"""Validation of the option dictionaries that helpers accept."""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any


def reject_unknown_options(
    helper: str, options: dict[str, Any] | None, allowed: Iterable[str]
) -> None:
    unknown = sorted(str(name) for name in set(options or {}) - set(allowed))
    if unknown:
        raise ValueError(
            f"unsupported {helper} option: {unknown[0]}"
            f" (supported: {', '.join(sorted(allowed))})"
        )
