"""Finishing an upgrade: ordered steps, each a no-op once done, so `locket migrate` is safe
to run any time. A release that moves something adds one step at the end of `MACHINE`
(run once per machine), or a per-store loop in `run` when it moves a file inside a store.
"""
from typing import Callable

# Steps run once per machine, in order. None is due: every machine runs a release from 0.12 on.
MACHINE: tuple[Callable[[], None], ...] = ()


def run():
    """Every step for this machine. A release that moves a file inside a store adds a
    per-store loop here, over corpora.raw_corpora() so joined stores are reached too."""
    for step in MACHINE:
        step()
    if not MACHINE:
        print("migrate: nothing pending")
    return 0
