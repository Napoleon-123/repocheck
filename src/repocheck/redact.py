# -*- coding: utf-8 -*-
"""Path redaction for shareable reports.

The default report deliberately keeps absolute local paths (they are useful to
the person who ran the tool). ``redact_home`` is the single place that strips
them when a sanitized export is requested, so every string that reaches an
exported report goes through one implementation instead of per-call ad-hoc
masking.
"""
from dataclasses import fields, is_dataclass
from enum import Enum
from pathlib import Path
from typing import Optional

__all__ = ['redact_home', 'redact_tree']


def redact_home(text: str, home: Optional[str] = None) -> str:
    """Replace the current user's home directory prefix in ``text`` with ``~``.

    Both ``/Users/<name>/rest`` and the trailing-slashless form are handled so
    partial paths copied out of error messages do not leak the username.
    ``home`` overrides the detected home directory (used by tests).
    """
    if not isinstance(text, str):
        return text
    home = str(Path.home()) if home is None else home
    if not home or home in ('/', '') or home not in text:
        return text
    return text.replace(home + '/', '~/').replace(home, '~')


def redact_tree(node):
    """Recursively apply :func:`redact_home` to every string under ``node``.

    Walks dicts, lists, tuples, and dataclass instances; ``Enum`` members are
    returned untouched (they are ``str`` subclasses but must keep identity).
    Dataclasses are mutated in place, so callers deep-copy first when the
    original must survive.
    """
    if isinstance(node, Enum):
        return node
    if isinstance(node, str):
        return redact_home(node)
    if isinstance(node, dict):
        return {key: redact_tree(value) for key, value in node.items()}
    if isinstance(node, (list, tuple)):
        seq = [redact_tree(item) for item in node]
        return tuple(seq) if isinstance(node, tuple) else seq
    if is_dataclass(node) and not isinstance(node, type):
        for field in fields(node):
            setattr(node, field.name, redact_tree(getattr(node, field.name)))
        return node
    return node
