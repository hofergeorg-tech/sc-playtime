"""Star Citizens ``Game.log`` laufend mitlesen: Menü oder im Spiel, welcher Shard, wo die Telemetrie.

Nur lesend. Das Spiel schreibt (gekürzt):

* ``[CSessionManager::RequestFrontEnd] Started`` – zurück ins Hauptmenü (auch beim Start)
* ``<Join PU> address[…] port[…] shard[pub_euw1b_13459838_110]`` – ein Server ist zugeteilt, es lädt
* ``<Context Establisher Done> establisher="CReplicationModel" … gamerules="SC_Default"`` – man ist
  im Spiel (Arena Commander hat eigene ``gamerules``, das Hauptmenü ``SC_Frontend``)
* ``Loading screen for Nyx : … closed`` – dasselbe noch einmal, falls eine der Zeilen wegfällt
* ``<GameTelemetry> Local services server is running on 127.0.0.1:2942`` oder
  ``[sc.game.telemetry.v1.GameTelemetryService]: 127.0.0.1:2942`` – Adresse der Telemetrie
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Optional

MENU, LOADING, GAME = "menu", "loading", "game"

# So lange nach dem Programmstart gilt "noch kein Eintrag im Log" als Menü. Danach nimmt der
# Tracker an, dass er das Log nicht versteht, und zählt wie früher ab Programmstart.
GRACE_S = 180.0
_CHUNK = 4 * 1024 * 1024

_EVENT = re.compile(
    rb"^<(?P<time>\d{4}-\d\d-\d\dT[\d:.]+Z)> (?:"
    rb"\[CSessionManager::RequestFrontEnd\] (?P<menu>Started)"
    rb"|.{0,20}<Join PU> .{0,120}?shard\[(?P<shard>[^\]\r\n]{1,120})\]"
    rb"|.{0,20}<Context Establisher Done> establisher=\"CReplicationModel\"[^\r\n]{0,200}?gamerules=\"(?P<rules>\w+)\""
    rb"|Loading screen for (?P<level>\w+) : [^\r\n]{0,80}closed"
    rb"|[^\r\n]{0,40}(?:Local services server is running on |\[sc\.game\.telemetry\.v1\.GameTelemetryService\]: )"
    rb"(?P<address>[^\s\[]+|\[[0-9A-Fa-f:]+\]:\d+)"
    rb"|[^\r\n]{0,40}Local services server (?P<stopped>stopped)"
    rb")", re.MULTILINE)

# Daran erkennt man die wenigen interessanten Zeilen (bytes.find ist viel schneller als der Ausdruck)
_MARKS = (b"::RequestFrontEnd] Started", b"<Join PU>", b"<Context Establisher Done> establisher=\"CReplicationModel\"",
          b"Loading screen for ", b"Local services server ",
          b"[sc.game.telemetry.v1.GameTelemetryService]: ")

_REGIONS = (("eu", "EU"), ("us", "US"), ("apse", "AUS"), ("ap", "ASIA"), ("sa", "SA"))
_SHARD = re.compile(r"^[a-z]+_(?P<region>[a-z]+)\d*[a-z]?_\d+_(?P<number>\d+)$")


@dataclass(frozen=True)
class Phase:
    state: str  # MENU, LOADING, GAME
    since: float


def short_shard(shard: str) -> str:
    """``pub_euw1b_13459838_110`` → ``EU 110``; unbekannte Formen unverändert."""
    m = _SHARD.match(shard)
    if not m:
        return shard
    region = next((name for prefix, name in _REGIONS if m["region"].startswith(prefix)), m["region"].upper())
    return f"{region} {m['number']}"


def _timestamp(raw: bytes) -> float:
    return datetime.fromisoformat(raw.decode("ascii").replace("Z", "+00:00")).timestamp()


class GameLog:
    """Das Log eines Spielstarts. :meth:`update` liest nur, was seit dem letzten Mal dazukam."""

    def __init__(self, folder: Path, started: Optional[float], path: Optional[Path] = None) -> None:
        self.folder = folder
        self._path = path or folder / "Game.log"
        self._started = started
        self._offset = 0
        self._reset()

    def _reset(self) -> None:
        self._offset = 0
        self.phase: Optional[Phase] = None
        self.history: list[Phase] = []
        self.shard = ""
        self.address = ""  # host:port der Telemetrie, "" = läuft nicht

    def update(self) -> None:
        try:
            info = self._path.stat()
            if self._started is not None and info.st_mtime < self._started:
                return  # noch das Log des vorigen Starts
            if info.st_size < self._offset:
                self._reset()
            if info.st_size == self._offset:
                return
            with self._path.open("rb") as f:
                f.seek(self._offset)
                while data := f.read(_CHUNK):
                    end = data.rfind(b"\n") + 1
                    if not end:
                        break  # halbe Zeile: beim nächsten Mal
                    self._feed(data[:end])
                    self._offset += end
                    f.seek(self._offset)
        except OSError:
            return

    def _feed(self, data: bytes) -> None:
        starts = set()
        for mark in _MARKS:
            at = data.find(mark)
            while at >= 0:
                starts.add(data.rfind(b"\n", 0, at) + 1)
                at = data.find(mark, at + 1)
        for start in sorted(starts):
            m = _EVENT.match(data, start)
            if m is None:
                continue
            if m["address"]:
                self.address = m["address"].decode("ascii", "replace")
            elif m["stopped"]:
                self.address = ""
            elif m["shard"]:
                self.shard = m["shard"].decode("ascii", "replace")
                self._enter(LOADING, m["time"])
            elif m["menu"] or m["rules"] == b"SC_Frontend" or (m["level"] or b"").startswith(b"Frontend"):
                self.shard = ""
                self._enter(MENU, m["time"])
            else:
                self._enter(GAME, m["time"])

    def _enter(self, state: str, raw: bytes) -> None:
        if self.phase is not None and self.phase.state == state:
            return
        try:
            self.phase = Phase(state, _timestamp(raw))
        except ValueError:
            return
        self.history.append(self.phase)

    def current(self, now: float) -> Optional[Phase]:
        """Phase jetzt; ``None`` = das Log verrät nichts (dann zählt die ganze Programmlaufzeit)."""
        if self.phase is not None:
            return self.phase
        if self._started is not None and now - self._started < GRACE_S:
            return Phase(MENU, self._started)
        return None
