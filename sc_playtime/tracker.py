"""Verfolgt die konfigurierten Spiele (EXE-Namen) und schreibt daraus Sessions.

AFK-Erkennung (optional): Gibt es länger als ``afk_s`` keine Eingabe am PC,
endet die Session beim letzten Tastendruck. Sobald wieder eine Eingabe kommt
und das Spiel noch läuft, beginnt eine neue Session.

Hauptmenü (Star Citizen): Verrät das ``Game.log`` (:mod:`gamelog`), dass man im Menü
oder Ladebildschirm steckt, zählt die Zeit nicht. Jeder Aufenthalt im Spiel ist eine
Session. Ohne lesbares Log zählt wie bei anderen Spielen die ganze Programmlaufzeit.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Optional

from . import endings, gamelog, process
from .store import SessionRow, Store

# So oft wird das Session-Ende in die DB geschrieben. Stürzt das Overlay ab,
# gehen höchstens so viele Sekunden verloren.
HEARTBEAT_S = 30.0
CHANNEL_ORDER = ("LIVE", "PTU", "EPTU", "HOTFIX", "TECH-PREVIEW")


@dataclass(frozen=True)
class Game:
    name: str
    exe: str


def sort_channels(channels: Iterable[str]) -> list[str]:
    def key(c: str) -> tuple[int, str]:
        return (CHANNEL_ORDER.index(c) if c in CHANNEL_ORDER else len(CHANNEL_ORDER), c)

    return sorted(set(channels), key=key)


class Tracker:
    def __init__(
        self,
        store: Store,
        games: Iterable[Game],
        find: Callable[[Iterable[str]], dict[str, int]] = process.find_processes,
        start_time: Callable[[int], Optional[float]] = process.process_start_time,
        image_path: Callable[[int], Optional[str]] = process.process_image_path,
        version: Callable[[int], str] = process.process_version,
        idle: Callable[[], Optional[float]] = process.idle_seconds,
        afk_s: float = 0.0,
        game_dir: Callable[[Optional[str]], Optional[Path]] = endings.channel_dir,
        ending: Callable[[Path, float], str] = endings.reason_for_dir,
        on_dir: Optional[Callable[[Path], None]] = None,
        count_menu: bool = False,
        open_log: Callable[[Path, Optional[float]], gamelog.GameLog] = gamelog.GameLog,
    ) -> None:
        self._store = store
        self._find = find
        self._start_time = start_time
        self._image_path = image_path
        self._version = version
        self._idle = idle
        self._game_dir = game_dir
        self._ending = ending
        self._on_dir = on_dir  # meldet Installationsordner (für die Nachträge beim Start)
        self._dirs: dict[str, Path] = {}  # game name → Channel-Ordner des laufenden Spiels
        self.afk_s = afk_s  # 0 = AFK-Erkennung aus
        self.count_menu = count_menu  # Hauptmenü und Laden mitzählen
        self._open_log = open_log
        self._logs: dict[str, gamelog.GameLog] = {}  # game name → Log des laufenden Spiels
        self._known: dict[str, int] = {}  # game name → PID, zu der Ordner und Log gehören
        self._menu: dict[str, SessionRow] = {}  # game name → letzte Session vor dem Menü (oder Platzhalter)
        self._played: dict[str, float] = {}  # game name → Spielzeit dieses Laufs vor dem letzten Menü
        self._games: list[Game] = list(games)
        self._rows: list[SessionRow] = store.all()
        self._live: dict[str, SessionRow] = {}  # game name → laufende Session
        self._paused: dict[str, SessionRow] = {}  # game name → letzte Session vor der AFK-Pause
        self._flushed: dict[str, float] = {}
        # Steigt, sobald sich abgeschlossene Sessions ändern (nicht beim bloßen
        # Verlängern der laufenden) → die Anzeige kann ihre Auswertung zwischenspeichern.
        self.revision = 0

    def set_games(self, games: Iterable[Game]) -> None:
        self._games = list(games)
        names = {g.name for g in self._games}
        for name in list(self._live):
            if name not in names:
                self._close(name, time.time())
        for name in list(self._paused):
            if name not in names:
                del self._paused[name]
        for name in list(self._known):
            if name not in names:
                self._forget(name)

    def poll(self, now: Optional[float] = None) -> None:
        now = time.time() if now is None else now
        pids = self._find(g.exe for g in self._games)
        idle = self._idle() if self.afk_s > 0 else None
        away = idle is not None and idle >= self.afk_s
        for game in self._games:
            pid = pids.get(game.exe.lower())
            if pid is None:
                paused = self._paused.pop(game.name, None) or self._menu.get(game.name)
                last = self._live.get(game.name) or (paused if paused is not None and paused.id else None)
                if game.name in self._live:
                    self._close(game.name, now)
                if last is not None:
                    self._finish(game.name, last)
                self._forget(game.name)
                continue

            self._identify(game.name, pid)
            phase = self._phase(game.name, now)
            live = self._live.get(game.name)
            if phase is not None and phase.state != gamelog.GAME:
                self._enter_menu(game.name, pid, phase.since, now)
                continue
            menu = self._menu.pop(game.name, None)

            if away:
                if live is not None:
                    # Session endet bei der letzten Eingabe, nicht erst jetzt
                    self._close(game.name, max(live.start, now - idle), extend=False)
                    self._paused[game.name] = live
                elif game.name not in self._paused:
                    # Spiel läuft schon, aber niemand sitzt davor: noch nichts
                    # speichern, nur Channel/Patch für die spätere Session merken
                    self._paused[game.name] = SessionRow(
                        0, game.name, process.channel_from_path(self._image_path(pid)),
                        now - idle, now - idle, self._version(pid),
                    )
                    if menu is not None and menu.id:
                        self._paused[game.name] = menu
                continue

            if live is None:
                before = self._paused.pop(game.name, None)
                if before is not None:
                    # zurück vom AFK: neue Session ab der ersten Eingabe, die Uhr beginnt neu
                    self._played.pop(game.name, None)
                    start = now - idle if idle is not None else now
                    live = self._open(game.name, pid, now, start=max(start, before.end),
                                      channel=before.channel, version=before.version)
                elif phase is not None:
                    live = self._open(game.name, pid, now, start=self._game_start(game.name, min(phase.since, now)))
                elif menu is not None and self._logs[game.name].phase is not None:
                    # "Hauptmenü mitzählen" wurde gerade eingeschaltet: ab jetzt
                    live = self._open(game.name, pid, now, start=now)
                else:
                    live = self._open(game.name, pid, now)
            live.end = max(live.end, now)
            if now - self._flushed[game.name] >= HEARTBEAT_S:
                self._store.touch(live.id, live.end)
                self._flushed[game.name] = now

    def _identify(self, name: str, pid: int) -> None:
        """Einmal je Spielstart: Installationsordner merken und dessen Log öffnen."""
        if self._known.get(name) == pid:
            return
        self._forget(name)
        self._known[name] = pid
        folder = self._game_dir(self._image_path(pid))
        if folder is not None:
            self._dirs[name] = folder
            self._logs[name] = self._open_log(folder, self._start_time(pid))
            if self._on_dir is not None:
                self._on_dir(folder)

    def _forget(self, name: str) -> None:
        for known in (self._known, self._dirs, self._logs, self._menu, self._played):
            known.pop(name, None)

    def _phase(self, name: str, now: float) -> Optional[gamelog.Phase]:
        """Menü oder Spiel laut Log; ``None`` = unbekannt oder soll nicht unterschieden werden."""
        log = self._logs.get(name)
        if log is None:
            return None
        log.update()
        return None if self.count_menu else log.current(now)

    def _enter_menu(self, name: str, pid: int, since: float, now: float) -> None:
        live = self._live.get(name)
        paused = self._paused.pop(name, None)
        if live is not None:
            # endet genau beim Verlassen des Spiels, nicht erst beim nächsten Abruf
            self._close(name, min(max(live.start, since), now), extend=False)
            self._played[name] = self._played.get(name, 0.0) + live.end - live.start
            self._menu[name] = live
            if live.end - live.start < 1.0:  # nur Menü (gerade auf "nicht mitzählen" umgestellt)
                self.delete_session(live.id)
                live.id = 0
        elif name not in self._menu:
            self._menu[name] = paused or SessionRow(
                0, name, process.channel_from_path(self._image_path(pid)), now, now, self._version(pid))

    def _game_start(self, name: str, since: float) -> float:
        """Beginn der Session: ``since``, oder eine schon gespeicherte fortsetzen (Overlay neu gestartet)."""
        last = max((r for r in self._rows if r.game == name), key=lambda r: r.end, default=None)
        return min(last.start, since) if last is not None and last.end > since else since

    def _open(self, name: str, pid: int, now: float, start: Optional[float] = None,
              channel: Optional[str] = None, version: Optional[str] = None) -> SessionRow:
        if start is None:
            start = min(self._start_time(pid) or now, now)
        if channel is None:
            channel = process.channel_from_path(self._image_path(pid))
        if version is None:
            version = self._version(pid)
        row = self._store.open(name, channel, start, now, version)
        live = next((r for r in self._rows if r.id == row.id), None)
        if live is None:
            live = row
            self._rows.append(live)
        self._live[name] = live
        self._flushed[name] = now
        self.revision += 1
        return live

    def _close(self, name: str, end: float, extend: bool = True) -> None:
        live = self._live.pop(name)
        live.end = max(live.end, end) if extend else end
        self._store.touch(live.id, live.end)
        self.revision += 1

    def _finish(self, name: str, last: SessionRow) -> None:
        """Das Spiel ist beendet: wie endete es? (nur Spiele mit bekanntem Log, z. B. Star Citizen)"""
        folder = self._dirs.get(name)
        if folder is None:
            return
        reason = self._ending(folder, last.start)
        if reason:
            last.reason = reason
            self._store.set_reason(last.id, reason)
            self.revision += 1

    def set_reasons(self, updates: Iterable[tuple[int, str]]) -> None:
        """Nachträglich ermittelte Ende-Angaben übernehmen (aus den gesicherten Logs)."""
        by_id = {r.id: r for r in self._rows}
        changed = False
        for sid, reason in updates:
            row = by_id.get(sid)
            if row is not None and not row.reason:
                row.reason = reason
                self._store.set_reason(sid, reason)
                changed = True
        if changed:
            self.revision += 1

    def reload(self) -> None:
        """Nach dem Zusammenführen: Sessions neu aus der DB lesen (laufende bleiben verknüpft)."""
        live_ids = {r.id: name for name, r in self._live.items()}
        self._rows = self._store.all()
        for r in self._rows:
            if r.id in live_ids:
                self._live[live_ids[r.id]] = r
            for waiting in (self._paused, self._menu):
                for name, old in waiting.items():
                    if old.id == r.id:
                        waiting[name] = r
        self.revision += 1

    def flush(self) -> None:
        now = time.time()
        for live in self._live.values():
            live.end = max(live.end, now)
            self._store.touch(live.id, live.end)

    # --- Bearbeiten -----------------------------------------------------------

    def is_live(self, session_id: int) -> bool:
        return any(r.id == session_id for r in self._live.values())

    def update_session(self, session_id: int, start: float, end: float) -> None:
        """Start/Ende einer abgeschlossenen Session korrigieren."""
        if self.is_live(session_id) or end <= start:
            raise ValueError("laufende Session oder Ende vor Start")
        self._store.update(session_id, start, end)
        for r in self._rows:
            if r.id == session_id:
                r.start, r.end = start, end
        self._rows.sort(key=lambda r: r.start)
        self.revision += 1

    def replace_sessions(self, changes: Iterable[tuple[int, list[tuple[float, float]]]]) -> None:
        """Sessions auf Abschnitte kürzen (:mod:`trim`); ohne Abschnitte entfällt die Session."""
        by_id = {r.id: r for r in self._rows}
        for session_id, spans in changes:
            row = by_id.get(session_id)
            if row is None or self.is_live(session_id):
                continue
            if not spans:
                self._store.delete(session_id)
                continue
            # Der letzte Abschnitt bleibt die Session mit ihrer Ende-Angabe
            self._store.insert([SessionRow(0, row.game, row.channel, s, e, row.version) for s, e in spans[:-1]])
            self._store.update(session_id, *spans[-1])
        self.reload()

    def delete_session(self, session_id: int) -> None:
        if self.is_live(session_id):
            raise ValueError("laufende Session")
        self._store.delete(session_id)
        self._rows = [r for r in self._rows if r.id != session_id]
        self.revision += 1

    # --- Abfragen für die Anzeige -------------------------------------------

    def running(self) -> list[str]:
        """Laufende Spiele (auch in der AFK-Pause) in Konfigurationsreihenfolge."""
        return [g.name for g in self._games if g.name in self._live or g.name in self._paused or g.name in self._menu]

    def is_afk(self, game: str) -> bool:
        return game in self._paused

    def menu_state(self, game: str) -> str:
        """``menu`` / ``loading``, solange die Uhr deshalb steht, sonst ``""``."""
        if game not in self._menu:
            return ""
        log = self._logs.get(game)
        return gamelog.LOADING if log is not None and log.phase and log.phase.state == gamelog.LOADING else gamelog.MENU

    def log(self, game: str) -> Optional[gamelog.GameLog]:
        """Log des laufenden Spiels (Shard, Telemetrie-Adresse), ``None`` bei anderen Spielen."""
        return self._logs.get(game)

    def live_channel(self, game: str) -> Optional[str]:
        live = self._live.get(game) or self._paused.get(game) or self._menu.get(game)
        return live.channel if live else None

    def channels(self, game: str) -> list[str]:
        return sort_channels(r.channel for r in self._rows if r.game == game and r.channel)

    def rows(self, game: Optional[str] = None) -> list[SessionRow]:
        """Alle Sessions (Kopien), ältere zuerst; optional nur ein Spiel."""
        return [SessionRow(r.id, r.game, r.channel, r.start, r.end, r.version, r.reason)
                for r in self._rows if game is None or r.game == game]

    def _match(self, game: str, channel: str) -> list[SessionRow]:
        return [r for r in self._rows if r.game == game and (not channel or r.channel == channel)]

    def sessions(self, game: str, channel: str = "") -> list[tuple[float, float]]:
        return [(r.start, r.end) for r in self._match(game, channel)]

    def _live_row(self, game: str, channel: str) -> Optional[SessionRow]:
        live = self._live.get(game)
        return None if live is None or (channel and live.channel != channel) else live

    def closed_sessions(self, game: str, channel: str = "") -> list[tuple[float, float]]:
        """Alle Sessions außer der laufenden – ändern sich nur zusammen mit :attr:`revision`."""
        live = self._live_row(game, channel)
        return [(r.start, r.end) for r in self._match(game, channel) if r is not live]

    def live_span(self, game: str, channel: str = "") -> Optional[tuple[float, float]]:
        """Start und bisheriges Ende der laufenden Session (wächst jede Sekunde)."""
        live = self._live_row(game, channel)
        return (live.start, live.end) if live is not None else None

    def versioned(self, game: str, channel: str = "") -> list[tuple[str, float, float, str]]:
        """(Patch, Start, Ende, wie beendet) je Session."""
        return [(r.version, r.start, r.end, r.reason) for r in self._match(game, channel)]

    def current_duration(self, game: str, channel: str = "") -> float:
        """Laufende Session samt der vor dem letzten Menü-Besuch, sonst Dauer der letzten."""
        live = self._live.get(game)
        if live is not None and (not channel or live.channel == channel):
            return self._played.get(game, 0.0) + max(0.0, time.time() - live.start)
        menu = self._menu.get(game)
        if menu is not None and (not channel or menu.channel == channel):
            return self._played.get(game, 0.0)
        rows = self._match(game, channel)
        return rows[-1].end - rows[-1].start if rows else 0.0
