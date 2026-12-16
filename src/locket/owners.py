"""What to do about a duplicate, by whether the file that owns the fact can be edited.

A store's own file is rewritten where the fact lives. A file linked in from outside the
store, which today is only a skill Locket ships, is not the writer's to change on its own
word, so the new write gives way. Detection never asks: a linked file and a copy of it
score alike, and only the remedy differs.
"""
import os
from pathlib import Path
from typing import Iterable, Optional

import corpora
import health
import install

REPO = "https://github.com/JACK-COM/locket, src/locket/skills/"

_YIELD = ("Change this write: cut what it repeats and point to that file, or, where it means to "
          "differ, state only the difference.")
_FIXED = ("Shipped with Locket, and not editable here: {names}. " + _YIELD +
          " If the shipped file is the one that is wrong, tell the user; it is fixed in Locket's "
          "repository (" + REPO + ").")
_LINKED = ("Linked into this store from outside it: {names}. " + _YIELD +
           " Edit the linked file only where it is the one that is wrong, and after the user agrees.")


def _linked(roots: list[Path], key: str) -> Optional[str]:
    """The resolved path of the file `key` names, where it lies outside its store, else
    None. A CSV row's key (`R.csv#area`) names no file, so it reads as the store's own."""
    for i, r in enumerate(roots):
        prefix = f"{corpora.store_label(r)}/" if i else ""
        path = os.path.join(r, key[len(prefix):])
        if key.startswith(prefix) and os.path.isfile(path):
            real = os.path.realpath(path)
            return None if Path(real).is_relative_to(os.path.realpath(r)) else real
    return None


def remedy(root: Optional[Path], keys: Iterable[str], own: str) -> str:
    """What the writer should do about a duplicate of the files `keys` names: `own`, the
    caller's advice for a store's own file, then the advice for each kind of linked one."""
    keys, plain, fixed, linked = list(dict.fromkeys(keys)), False, [], []
    try:
        roots = corpora.roots_of(root) if root is not None else []
        outside = [_linked(roots, key) for key in keys]
    except Exception as e:  # noqa: BLE001  the duplicate is still reported, with the usual advice
        health.health_error("hook", "owners", e)
        return own
    for key, real in zip(keys, outside, strict=True):
        if real is None:
            plain = True
        elif install.in_install(real) or not os.access(real, os.W_OK):
            fixed.append(key)
        else:
            linked.append(key)
    return "\n".join(([own] if plain else []) +
                     [text.format(names=", ".join(names)) for text, names in ((_FIXED, fixed), (_LINKED, linked))
                      if names])
