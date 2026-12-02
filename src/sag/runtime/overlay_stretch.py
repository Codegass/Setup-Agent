"""Stretches in which one reading of the environment overlay serves many commands.

Every project command SAG runs derives its environment from
``/workspace/.setup_agent/env_overlay.json`` and so read that file from the
container first: one extra container command per command, about half of all
of SAG's own container commands. Where the harness owns a run of commands of
its own (a phase-close validation, the survey, the module-graph walk, the
report) it opens a stretch, and inside it the file is read once.

Nothing that could change the file is trusted to stay away by itself. SAG's
own overlay writes, a job starting, a look at a job's state, the model's tool
call starting or ending, and an error inside the stretch end its reading. A
process the model left running is not an event SAG sees, so every command
that reuses a reading first checks, inside the container and in the same
process, that the file still holds exactly those bytes; when it does not (or
the check cannot run) nothing of the command runs and the runner reads the
file again and runs the command as it would have without a stretch. The host
check of the bytes is never reused: it runs for every command, as before.

Only the runner's environment uses a held reading. A read whose result
decides something else (which Maven is active, whether an executable is
blocked) always reads the file itself.
"""

from __future__ import annotations

import functools
import hashlib
import shlex
import threading
from contextlib import contextmanager
from typing import Any, Callable, Iterator, Optional, Tuple, TypeVar


class HeldReading:
    """One container reading of the overlay file, kept for one stretch."""

    __slots__ = ("path", "raw", "generation")

    def __init__(self, path: str, raw: Optional[str], generation: int) -> None:
        self.path = path
        self.raw = raw
        self.generation = generation


class _Stretch:
    __slots__ = ("depth", "reading", "owner")

    def __init__(self, owner: Any) -> None:
        self.depth = 0
        self.reading: Optional[HeldReading] = None
        self.owner = owner


_LOCK = threading.RLock()
_STRETCHES: dict[int, _Stretch] = {}
_GENERATION = 0


def end_overlay_stretches() -> None:
    """End every open stretch's reading: something may have changed the overlay.

    A stretch that is still open reads the file again at its next command.
    """

    global _GENERATION
    with _LOCK:
        _GENERATION += 1
        for stretch in _STRETCHES.values():
            stretch.reading = None


@contextmanager
def overlay_stretch(orchestrator: Any) -> Iterator[None]:
    """A stretch of SAG's own commands on ``orchestrator``'s container.

    The first project command inside it reads the overlay file as always; the
    commands after it reuse that reading, each guarded by the in-container
    check described in this module. The reading ends with the stretch, on an
    error inside it and on ``end_overlay_stretches``. Stretches nest: an inner
    one joins the outer, and the reading ends when the outer one closes.
    """

    key = id(orchestrator)
    with _LOCK:
        stretch = _STRETCHES.get(key)
        if stretch is None or stretch.owner is not orchestrator:
            stretch = _Stretch(orchestrator)
            _STRETCHES[key] = stretch
        stretch.depth += 1
    try:
        yield
    except BaseException:
        with _LOCK:
            stretch.reading = None
        raise
    finally:
        with _LOCK:
            stretch.depth -= 1
            if stretch.depth <= 0:
                stretch.reading = None
                if _STRETCHES.get(key) is stretch:
                    del _STRETCHES[key]


F = TypeVar("F", bound=Callable[..., Any])


def in_overlay_stretch(attribute: str = "docker_orchestrator") -> Callable[[F], F]:
    """Run a method inside a stretch on the orchestrator ``self.<attribute>`` names."""

    def decorate(method: F) -> F:
        @functools.wraps(method)
        def wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
            orchestrator = getattr(self, attribute, None)
            if orchestrator is None:
                return method(self, *args, **kwargs)
            with overlay_stretch(orchestrator):
                return method(self, *args, **kwargs)

        return wrapper  # type: ignore[return-value]

    return decorate


def _open(orchestrator: Any) -> Optional[_Stretch]:
    stretch = _STRETCHES.get(id(orchestrator))
    if stretch is None or stretch.owner is not orchestrator or stretch.depth <= 0:
        return None
    return stretch


def held_reading(orchestrator: Any, path: str) -> Tuple[Optional[HeldReading], int]:
    """The open stretch's reading of ``path`` if it is still current, and the generation."""

    with _LOCK:
        stretch = _open(orchestrator)
        reading = stretch.reading if stretch is not None else None
        if reading is not None and (reading.generation != _GENERATION or reading.path != path):
            reading = None
        return reading, _GENERATION


def hold_reading(orchestrator: Any, path: str, raw: Optional[str], generation: int) -> None:
    """Keep a successful read as the open stretch's reading.

    Nothing is kept when no stretch is open, or when an event ended the
    stretch's reading while the read ran (the read may predate the change).
    """

    with _LOCK:
        stretch = _open(orchestrator)
        if stretch is not None and _GENERATION == generation:
            stretch.reading = HeldReading(path, raw, generation)


def overlay_unchanged_guard(path: str, raw: Optional[str], marker: str) -> str:
    """Shell that stops a command when ``path`` no longer holds the bytes ``raw``.

    It prints ``marker`` and exits 86 before anything else runs. ``raw`` None
    means the reading found no regular file there. Only the shell's own
    ``test`` and an absolute ``sha256sum`` are used, so nothing on the
    project's PATH can answer for the check.
    """

    quoted = shlex.quote(path)
    stop = f"{{ printf '%s' {shlex.quote(marker)}; exit 86; }}"
    if raw is None:
        return f"if {{ test -f {quoted}; }} 2>/dev/null; then {stop}; fi; "
    digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()
    # The whole check is silent: a file gone between `test -f` and the
    # redirect makes the shell itself complain, and that must not reach the
    # command's stderr (the stop is recognised from stdout and the status).
    return (
        f'{{ test -f {quoted} && [ "$(/usr/bin/sha256sum < {quoted})" '
        f"= {shlex.quote(digest + '  -')} ]; }} 2>/dev/null || {stop}; "
    )
