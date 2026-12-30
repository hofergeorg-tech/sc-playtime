"""Menü- und Ladezeit nachträglich aus Sessions entfernen, die vor 1.7.0 erfasst wurden.

Star Citizen hebt das Log jedes Spielstarts in ``logbackups`` auf. Liegt eine Session ganz in
der Laufzeit eines solchen Logs, bleibt von ihr nur, was laut Log im Spiel war. Sessions ohne
passendes oder mit unlesbarem Log bleiben unverändert; ein zweiter Durchlauf ändert nichts mehr.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Optional, Sequence

from .gamelog import GAME, GameLog
from .store import SessionRow

BEFORE_S = 180.0  # so viel früher als die erste Logzeile darf der Prozess gestartet sein
AFTER_S = 60.0  # so viel später als die letzte darf die Session enden
MIN_S = 1.0

Span = tuple[float, float]


@dataclass(frozen=True)
class TrimPlan:
    changes: list[tuple[int, list[Span]]]  # Session → was von ihr bleibt (leer = nichts)
    removed: float  # Sekunden
    unknown: int  # Sessions mit Channel, zu denen es kein Log gibt


def read_log(path: Path) -> Optional[tuple[float, float, list[Span]]]:
    """(Beginn, Ende, Abschnitte im Spiel) eines Logs, ``None`` wenn es nichts verrät."""
    log = GameLog(path.parent, None, path)
    log.update()
    if not log.history:
        return None
    try:
        end = path.stat().st_mtime
    except OSError:
        return None
    history = log.history
    spans = [(p.since, history[i + 1].since if i + 1 < len(history) else end)
             for i, p in enumerate(history) if p.state == GAME]
    return history[0].since, end, spans


def plan(rows: Sequence[SessionRow], folders: Iterable[Path]) -> TrimPlan:
    changes: list[tuple[int, list[Span]]] = []
    removed, unknown = 0.0, 0
    by_channel = {Path(f).name.upper(): Path(f) for f in folders}
    for channel, folder in by_channel.items():
        left = [r for r in rows if r.channel == channel and r.id]
        try:
            files = [(f, f.stat().st_mtime) for f in (folder / "logbackups").glob("*.log")]
        except OSError:
            files = []
        for path, ended in files:
            near = [r for r in left if r.start < ended and r.end > ended - 48 * 3600]
            log = read_log(path) if near else None
            if log is None:
                continue
            begin, end, spans = log
            for r in near:
                if r.start < begin - BEFORE_S or r.end > end + AFTER_S:
                    continue
                left.remove(r)
                keep = [(max(s, r.start), min(e, r.end)) for s, e in spans]
                keep = [(s, e) for s, e in keep if e - s >= MIN_S]
                gone = (r.end - r.start) - sum(e - s for s, e in keep)
                if gone >= MIN_S:
                    changes.append((r.id, keep))
                    removed += gone
        unknown += len(left)
    return TrimPlan(changes, removed, unknown)
