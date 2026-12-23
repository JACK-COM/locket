"""Where Locket keeps its own state.

Every file Locket owns outside a store is a field of one `Paths`; where the hosts it
serves live is `hosts.TABLE`, which a `Paths` overrides for a test. `PATHS` is this process's, read from the environment at import,
so a hook or probe spawned with a different environment builds its own. Code reads
`paths.PATHS.<field>` at call time, never a copy taken at import; a test builds a
`Paths` of its own and installs it with `use(...)` for the length of a `with`.
"""
import contextlib
import dataclasses
import os
import tempfile
from pathlib import Path
from typing import Any, Iterator, Mapping, Optional, Union

HOME = Path.home()


@dataclasses.dataclass(frozen=True)
class Paths:
    # The registry: `{"corpora": [...], "pins": {path: digest}}`. Its directory is
    # Locket's state directory, outside every corpus; `LOCKET_REGISTRY` moves both.
    registry: Path
    # Hook health: live-run markers and per-verb counters.
    health_dir: Path
    # The grep-assist diagnostic log, newest half kept past its cap.
    grepassist_log: Path
    # Refusal records for ask-once gates. Keyed by uid and created owner-only: a
    # shared temp dir lets another user make the path first, as a readable
    # directory or a symlink elsewhere.
    pending_dir: Path
    # Each host's home by store name, where a test or probe sets them; None reads
    # `hosts.TABLE` (`hosts.homes()` is the one reader).
    host_stores: Optional[dict[str, Path]] = None

    @property
    def state(self) -> Path:
        return self.registry.parent

    @property
    def cache(self) -> Path:
        return self.state / "cache"

    @property
    def usage_ledger(self) -> Path:
        return self.state / "usage.csv"

    @property
    def trigger_log(self) -> Path:
        """One JSON line per trigger row fired, newest half kept past its cap."""
        return self.state / "trigger-fires.jsonl"

    @property
    def schema_file(self) -> Path:
        return self.state / "locket.schema.json"

    @classmethod
    def under(cls, state: Union[str, "os.PathLike[str]"], host_stores: Optional[Mapping[str, Path]] = None,
              pending_dir: Optional[Path] = None) -> "Paths":
        """Every Locket file under `state`, for a test or a probe; host stores only as given."""
        state = Path(state)
        return cls(registry=state / "corpora.json", health_dir=state / "hook-health",
                   grepassist_log=state / "grepassist.csv",
                   pending_dir=Path(pending_dir) if pending_dir else state / "pending",
                   host_stores=dict(host_stores or {}))

    @classmethod
    def from_env(cls, env: Mapping[str, str] = os.environ) -> "Paths":
        registry = Path(env.get("LOCKET_REGISTRY") or HOME / ".locket" / "corpora.json")
        state = registry.parent
        uid = os.getuid() if hasattr(os, "getuid") else "u"
        return cls(
            registry=registry,
            health_dir=Path(env.get("LOCKET_HEALTH_DIR") or state / "hook-health").expanduser(),
            grepassist_log=Path(env.get("LOCKET_GREPASSIST_LOG") or state / "grepassist.csv").expanduser(),
            pending_dir=Path(tempfile.gettempdir()) / f"memscan-pending-{uid}",
        )

    def replace(self, **changes: Any) -> "Paths":
        """A copy with `changes`; the host-store table is copied too, so editing the
        copy's never reaches this one."""
        changes.setdefault("host_stores", None if self.host_stores is None else dict(self.host_stores))
        return dataclasses.replace(self, **changes)


PATHS = Paths.from_env()


@contextlib.contextmanager
def use(p: Paths) -> Iterator[Paths]:
    """Install `p` as this process's paths until the block exits."""
    global PATHS
    saved, PATHS = PATHS, p
    try:
        yield p
    finally:
        PATHS = saved
