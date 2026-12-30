"""Das Overlay: rahmenloses HUD-Panel im Star-Citizen-Stil, komplett selbst gezeichnet.

Kompakt: Spiel + Channel, laufende Session als große Uhr, Heute/Woche.
Erweitert (Klick auf den Kopf): Channel-Filter, Kacheln, Balkendiagramm
Tag/Woche/Monat/Jahr mit Hover-Werten.
"""

from __future__ import annotations

import ctypes
import math
import sqlite3
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Callable, Optional

from PySide6 import QtCore, QtGui, QtWidgets

from . import __version__, antiafk, autostart, backup, dialogs, docs, export, gamelog, i18n, merge, trim
from .docs import resource
from .i18n import tr
from .settings import Settings, data_dir
from .stats import (BUCKET_COUNT, Bucket, Summary, bucket_totals, buckets, daily_totals, fmt_clock, fmt_hm,
                    max_offset, merge_days, summarize_days)
from .telemetry import Metrics, Telemetry
from .tracker import Tracker

if TYPE_CHECKING:
    from .update_ui import UpdateManager

Qt = QtCore.Qt
QRectF = QtCore.QRectF
QPointF = QtCore.QPointF

CYAN = (95, 208, 255)
GREEN = (100, 255, 180)
AMBER = (255, 196, 90)
RED = (255, 110, 110)
TEXT = (226, 243, 255)
MUTED = (112, 150, 175)
DIM = (70, 100, 122)

# Farbe je Star-Citizen-Channel (Chip im Kopf + Filter)
CHANNEL_COLORS = {
    "LIVE": GREEN,
    "PTU": AMBER,
    "EPTU": (255, 150, 80),
    "HOTFIX": (255, 110, 110),
    "TECH-PREVIEW": (190, 140, 255),
}

# Farbvorlagen für den aktiven Channel-Chip: (Textschlüssel, Hintergrund, Schrift)
CHIP_PRESETS = (
    ("preset.chip_auto", "", ""),
    ("preset.darkgreen_white", "#0f5132", "#ffffff"),
    ("preset.black_green", "#05140c", "#64ffb4"),
    ("preset.darkblue_white", "#0b2a44", "#ffffff"),
    ("preset.white_black", "#f2f2f2", "#000000"),
)

# Farbvorlagen für die Statistik-Kacheln bei laufendem Spiel (offline immer HUD-dunkel)
TILE_PRESETS = (
    ("preset.green_dark", "#64ffb4", "#04141a"),
    ("preset.cyan_dark", "#5fd0ff", "#04141a"),
    ("preset.amber_dark", "#ffc45a", "#04141a"),
    ("preset.tile_off", "", ""),
)

W = 320
H_COMPACT = 78
H_SERVER = 25  # Zeile mit Shard, Server-FPS und Ping (Menü → Server-Anzeige)
H_SERVER_TILES = 41  # zusätzlich die Kachelreihe darunter
ANTI_AFK_RECT = QtCore.QRect(148, 37, 56, 30)  # Anti-AFK-Ringe zwischen Uhr und Heute/Woche
PAD = 12
TABS = ("day", "week", "month", "year", "total")  # Beschriftung: tr("tab.<key>")
SCROLLABLE = ("day", "week", "month")  # Reiter, deren Diagramm sich zurückblättern lässt
AFK_CHOICES = (5, 10, 15, 30)  # Minuten im Menü "AFK-Erkennung"

MENU_QSS = """
QMenu {
    background: #08111b; border: 1px solid #2a6f8f; color: #cfe6f5;
    padding: 6px; font-family: 'Bahnschrift', 'Segoe UI'; font-size: 12px;
}
QMenu::item { padding: 6px 24px 6px 24px; }
QMenu::item:selected { background: #12455f; color: #eaffff; }
QMenu::item:disabled { color: #5fd0ff; font-weight: 700; letter-spacing: 2px; }
QMenu::separator { height: 1px; background: #1f4255; margin: 5px 8px; }
QMenu QLabel { color: #6f93a8; font-size: 10px; letter-spacing: 1px; background: transparent; }
QMenu QWidget { background: transparent; }
QSlider::groove:horizontal { height: 4px; background: #16303f; border-radius: 2px; }
QSlider::sub-page:horizontal { background: #5fd0ff; border-radius: 2px; }
QSlider::handle:horizontal {
    background: #eaffff; border: 1px solid #5fd0ff; width: 10px; margin: -5px 0; border-radius: 5px;
}
QDialog { background: #08111b; color: #cfe6f5; }
/* color vererbt sich per Stylesheet nicht an die Kinder → Labels sonst dunkel auf dunkel */
QDialog QLabel, QDialog QCheckBox, QDialog QRadioButton { color: #cfe6f5; background: transparent; }
QLineEdit { background: #0a131d; border: 1px solid #1f4255; padding: 4px 7px; color: #e3f4ff; }
QPushButton {
    background: #102232; border: 1px solid #2a6f8f; padding: 5px 14px; color: #bfe9ff;
}
QPushButton:hover { background: #16384f; border-color: #45b6e0; }
QPushButton:disabled { color: #4a6577; border-color: #1f4255; }
QDialog QWidget { color: #cfe6f5; }
QTableWidget {
    background: #0a131d; border: 1px solid #1f4255; color: #cfe6f5; gridline-color: #16303f;
    selection-background-color: #12455f; selection-color: #eaffff;
}
QHeaderView::section {
    background: #102232; color: #5fd0ff; border: none; border-right: 1px solid #1f4255;
    padding: 4px 8px; font-weight: 700;
}
QTableCornerButton::section { background: #102232; border: none; }
QDateTimeEdit, QKeySequenceEdit QLineEdit {
    background: #0a131d; border: 1px solid #1f4255; padding: 3px 6px; color: #e3f4ff;
}
QCalendarWidget QWidget { background: #0a131d; color: #cfe6f5; alternate-background-color: #102232; }
QScrollBar:vertical { background: #0a131d; width: 10px; }
QScrollBar::handle:vertical { background: #1f4255; min-height: 30px; }
QScrollBar:horizontal { background: #0a131d; height: 10px; }
QScrollBar::handle:horizontal { background: #1f4255; min-width: 30px; }
QScrollBar::add-line, QScrollBar::sub-line { height: 0; width: 0; }
QScrollBar::add-page, QScrollBar::sub-page { background: none; }
QToolTip { background: #08111b; color: #eaffff; border: 1px solid #2a6f8f; padding: 4px; }
"""

HWND_TOPMOST = -1
_SWP_NOSIZE, _SWP_NOMOVE, _SWP_NOACTIVATE = 0x0001, 0x0002, 0x0010


def set_topmost(widget: QtWidgets.QWidget) -> None:
    """Fenster in die Ebene "immer oben" heben, ohne es zu aktivieren (nur Windows)."""
    if sys.platform != "win32":
        return
    ctypes.windll.user32.SetWindowPos(
        ctypes.c_void_p(int(widget.winId())), ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0, 0,
        _SWP_NOSIZE | _SWP_NOMOVE | _SWP_NOACTIVATE,
    )


class TopmostPopups(QtCore.QObject):
    """Menüs und modale Dialoge über Overlay und Spiel halten.

    Das Overlay ist "immer oben"; ein normales Menü oder ein Farbwähler landete
    dadurch oft dahinter bzw. hinter dem randlosen Spielfenster. Als App-weiter
    Ereignisfilter erwischt er auch Untermenüs und das Tray-Menü.
    """

    def eventFilter(self, obj: QtCore.QObject, event: QtCore.QEvent) -> bool:
        if (event.type() == QtCore.QEvent.Type.Show and isinstance(obj, QtWidgets.QWidget) and obj.isWindow()
                and (isinstance(obj, QtWidgets.QMenu) or obj.isModal())):
            set_topmost(obj)
        return False


def popup_open() -> bool:
    return (QtWidgets.QApplication.activePopupWidget() is not None
            or QtWidgets.QApplication.activeModalWidget() is not None)


def rgba(c: tuple[int, int, int], a: int = 255) -> QtGui.QColor:
    return QtGui.QColor(c[0], c[1], c[2], max(0, min(255, int(a))))


_FAMILY: Optional[str] = None


def font(px: int, weight: QtGui.QFont.Weight = QtGui.QFont.Weight.Normal, spacing: float = 0.0) -> QtGui.QFont:
    global _FAMILY
    if _FAMILY is None:
        fams = set(QtGui.QFontDatabase.families())
        _FAMILY = next((f for f in ("Bahnschrift", "Segoe UI") if f in fams), QtWidgets.QApplication.font().family())
    f = QtGui.QFont(_FAMILY)
    f.setPixelSize(px)
    f.setWeight(weight)
    if spacing:
        f.setLetterSpacing(QtGui.QFont.SpacingType.AbsoluteSpacing, spacing)
    return f


_qt_translator: Optional[QtCore.QTranslator] = None


def apply_qt_language() -> None:
    """Qt-eigene Texte (Ja/Nein, Abbrechen, Farbwähler …) in der gewählten Sprache."""
    global _qt_translator
    app = QtCore.QCoreApplication.instance()
    if app is None:
        return
    if _qt_translator is not None:
        app.removeTranslator(_qt_translator)
    _qt_translator = QtCore.QTranslator(app)
    folder = QtCore.QLibraryInfo.path(QtCore.QLibraryInfo.LibraryPath.TranslationsPath)
    if _qt_translator.load(f"qtbase_{i18n.language()}", folder):
        app.installTranslator(_qt_translator)


def _every(seconds: int) -> str:
    """Takt fürs Anti-AFK-Menü: "Alle 5 s" bzw. "Alle 2 min"."""
    if seconds % 60:
        return tr("anti_afk.every_s", seconds=seconds)
    return tr("anti_afk.every_min", minutes=seconds // 60)


def _open_folder(path: Path) -> None:
    QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(str(path)))


def flag_icon(code: str) -> QtGui.QIcon:
    """Flagge aus assets/flags/<code>.svg (braucht das Qt-SVG-Plugin)."""
    path = resource(f"assets/flags/{code}.svg")
    return QtGui.QIcon(str(path)) if path.exists() else QtGui.QIcon()


def _fps_color(fps: float) -> tuple[int, int, int]:
    return GREEN if fps >= 20 else AMBER if fps >= 10 else RED


def _ping_color(ms: float) -> tuple[int, int, int]:
    return GREEN if ms < 80 else AMBER if ms < 150 else RED


def chamfer(r: QRectF, c: float) -> QtGui.QPainterPath:
    """Rechteck mit abgeschrägter Ecke oben links und unten rechts (SC-HUD-Look)."""
    p = QtGui.QPainterPath()
    p.moveTo(r.left() + c, r.top())
    p.lineTo(r.right(), r.top())
    p.lineTo(r.right(), r.bottom() - c)
    p.lineTo(r.right() - c, r.bottom())
    p.lineTo(r.left(), r.bottom())
    p.lineTo(r.left(), r.top() + c)
    p.closeSubpath()
    return p


def app_icon() -> QtGui.QIcon:
    pm = QtGui.QPixmap(64, 64)
    pm.fill(Qt.GlobalColor.transparent)
    p = QtGui.QPainter(pm)
    p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing)
    path = chamfer(QRectF(4, 4, 56, 56), 14)
    p.fillPath(path, rgba((8, 20, 32)))
    p.setPen(QtGui.QPen(rgba(CYAN), 4))
    p.drawPath(path)
    hand = QtGui.QPen(rgba(TEXT), 5)
    hand.setCapStyle(Qt.PenCapStyle.RoundCap)
    p.setPen(hand)
    p.drawLine(QPointF(32, 32), QPointF(32, 17))
    p.drawLine(QPointF(32, 32), QPointF(43, 38))
    p.end()
    return QtGui.QIcon(pm)


@dataclass
class _Layout:
    height: float
    chips: list[tuple[str, QRectF]] = field(default_factory=list)
    tiles: list[QRectF] = field(default_factory=list)
    tabs: list[tuple[str, str, QRectF]] = field(default_factory=list)
    chart: QRectF = field(default_factory=QRectF)
    older: QRectF = field(default_factory=QRectF)  # Pfeil ‹ (zurückblättern)
    newer: QRectF = field(default_factory=QRectF)  # Pfeil › (vorblättern)
    footer_y: float = 0.0


class Overlay(QtWidgets.QWidget):
    games_changed = QtCore.Signal()

    def __init__(self, tracker: Tracker, settings: Settings, save: Callable[[], None]) -> None:
        super().__init__()
        self._tracker = tracker
        self._stats_cache: dict[tuple[str, str], tuple[dict, list[float], Optional[float]]] = {}
        self._stats_revision = -1
        self._first_ts: Optional[float] = None
        self._s = settings
        self._save = save
        self._user_hidden = False
        self._press: Optional[tuple[QtCore.QPoint, QtCore.QPoint]] = None
        self._moved = False
        self._hover: Optional[int] = None
        self._ticks = 0
        # Anzeige-Zustand, einmal pro Sekunde neu berechnet (paintEvent läuft
        # wegen der Puls-Animation öfter und soll nichts rechnen).
        self._game = settings.game
        self._running = False
        self._live_channel: Optional[str] = None
        self._channels: list[str] = []
        self._duration = 0.0
        self._summary: Optional[Summary] = None
        self._bars: list[tuple[Bucket, float]] = []  # Zeit im gewählten Channel
        self._totals: list[float] = []  # Zeit aller Channels je Zeitraum
        self._filter = ""  # aktiver Channel-Filter, "" = alle
        self._afk = False
        self._menu = ""  # "menu"/"loading": Spiel läuft, die Uhr steht
        self._server_line = False
        self._server_tiles = False
        self._shard_since: Optional[float] = None
        self._shard = ""
        self._metrics: Optional[Metrics] = None
        self.telemetry: Optional[Telemetry] = None  # von app.py gesetzt
        self._offset = 0  # Diagramm um so viele Zeiträume zurückgeblättert
        self._max_offset = 0
        self._hover_arrow = 0  # -1 = ‹, 1 = ›, 0 = keiner
        self._wheel = 0  # angesammelte Mausrad-Schritte (1/8 Grad)
        self.on_status: Callable[[str], None] = lambda _t: None
        self.updates: Optional["UpdateManager"] = None  # von app.py gesetzt
        # von app.py gesetzt: Sicherung jetzt anlegen (→ Pfad), Tastenkürzel neu registrieren (→ id: ok)
        self.backup_now: Optional[Callable[[], Path]] = None
        self.merge_rows: Optional[Callable[[list], None]] = None  # Sessions eines anderen PCs einfügen
        self.log_dirs: Callable[[], list[Path]] = lambda: []  # Channel-Ordner von Star Citizen
        self.apply_hotkeys: Callable[[], dict[int, bool]] = lambda: {}
        self.anti_afk: Optional[antiafk.AntiAfk] = None  # von app.py gesetzt (Ringe neben der Uhr)

        self.setWindowTitle("SC Playtime")
        self.setWindowIcon(app_icon())
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setMouseTracking(True)
        self._apply_flags()
        self.setWindowOpacity(settings.opacity / 100)

        self.setFixedSize(W, H_COMPACT)
        self._place_initial()
        self.refresh()

        self._tick = QtCore.QTimer(self, interval=1000, timeout=self._on_tick)
        self._tick.start()
        # 8 Bilder pro Sekunde reichen für das sanfte Pulsieren (früher 16 – jedes Neuzeichnen
        # lässt Windows das durchscheinende Overlay über dem Spiel neu zusammensetzen)
        self._pulse = QtCore.QTimer(self, interval=125, timeout=self._on_pulse)
        self._pulse.start()

    def _on_pulse(self) -> None:
        if self._running and self.isVisible():
            self.update(QtCore.QRect(8, 10, 24, 24))
            if self._s.anti_afk_on and self._s.anti_afk_hud:
                self.update(ANTI_AFK_RECT)

    # --- Zustand ------------------------------------------------------------

    def _pick_game(self) -> str:
        running = self._tracker.running()
        if self._s.game in running:
            return self._s.game
        if running:
            return running[0]
        names = [g.name for g in self._s.game_list()]
        return self._s.game if self._s.game in names else (names[0] if names else "—")

    def refresh(self) -> None:
        game = self._pick_game()
        self._game = game
        self._running = game in self._tracker.running()
        self._afk = self._running and self._tracker.is_afk(game)
        self._menu = self._tracker.menu_state(game) if self._running else ""
        self._live_channel = self._tracker.live_channel(game)
        self._refresh_server(game)
        self._channels = self._tracker.channels(game)
        channel = self._s.channel if self._s.channel in self._channels else ""
        self._filter = channel
        now = datetime.now()
        self._duration = self._tracker.current_duration(game, channel)
        # Abgeschlossene Sessions nur bei Änderungen auswerten, die laufende jede Sekunde
        days, durations, first_ts = self._stats(game, channel)
        all_days, _, all_first_ts = self._stats(game, "") if channel else (days, durations, first_ts)
        self._first_ts = first_ts  # erste Aufzeichnung (mit Filter: dieses Channels) für die GESAMT-Kachel
        self._summary = summarize_days(days, durations, now)
        first = datetime.fromtimestamp(all_first_ts).date() if all_first_ts is not None else now.date()
        if self._s.tab == "total":
            # alle Jahre seit der ersten Session (mindestens das laufende)
            kind, count = "year", now.year - first.year + 1
        else:
            kind = self._s.tab if self._s.tab in BUCKET_COUNT else "day"
            count = BUCKET_COUNT[kind]
        # Zurückblättern höchstens bis zur ersten Session
        self._max_offset = max_offset(kind, first, now.date(), count) if self._s.tab in SCROLLABLE else 0
        self._offset = min(self._offset, self._max_offset)
        periods = buckets(kind, now.date(), count, self._offset)
        self._bars = list(zip(periods, bucket_totals(days, periods)))
        # Mit Channel-Filter: Gesamtzeit aller Channels als Schatten-Balken und
        # gemeinsame Skala. Sonst füllt der größte PTU-Balken (z. B. 6 min) das
        # Diagramm genauso wie ohne Filter 11 h und der Filter wirkt unsichtbar.
        self._totals = bucket_totals(all_days, periods)

        lay = self._layout()
        size = QtCore.QSize(W, int(lay.height))
        if self.size() != size:
            self.setFixedSize(size)
            self._clamp_to_screen()

        state = tr("status.afk") if self._afk else tr("status.menu") if self._menu else tr("status.active") if self._running else tr("status.offline")
        self.on_status(tr("status", game=game, state=state, today=fmt_hm(self._summary.today)))
        self._sync_visibility()
        self.update()

    def _refresh_server(self, game: str) -> None:
        log = self._tracker.log(game) if self._running and self._s.server_hud else None
        self._server_line = log is not None
        tiles = log is not None and self._s.server_tiles
        in_game = log is not None and log.phase is not None and log.phase.state == gamelog.GAME
        if self.telemetry is not None:
            self.telemetry.set_target(log.address if in_game else "", log.folder if in_game else None)
        # ohne Telemetrie blieben alle Kacheln leer: dann nur die Zeile mit dem Shard
        self._server_tiles = tiles and in_game and bool(log.address)
        self._shard_since = log.phase.since if tiles and in_game else None
        self._metrics = self.telemetry.metrics() if self.telemetry is not None and in_game else None
        self._shard = (log.shard or (self._metrics.shard if self._metrics else "")) if log is not None else ""

    def _head(self) -> int:
        """Höhe des Kopfs, mit eingeblendeter Server-Zeile etwas mehr."""
        if not self._server_line:
            return H_COMPACT
        return H_COMPACT + H_SERVER + (H_SERVER_TILES if self._server_tiles else 0)

    def _stats(self, game: str, channel: str) -> tuple[dict, list[float], Optional[float]]:
        """Tagessummen, Session-Längen und Beginn der ersten Session (inkl. der laufenden).

        Die abgeschlossenen Sessions werden nur neu ausgewertet, wenn sich etwas an ihnen ändert
        (Tracker-Revision); pro Sekunde kommt nur die laufende Session dazu. Früher wurde jede
        Sekunde alles neu gerechnet – bei langer Historie kostete das Zehntelsekunden.
        """
        key = (game, channel)
        if self._stats_revision != self._tracker.revision:
            self._stats_cache.clear()
            self._stats_revision = self._tracker.revision
        cached = self._stats_cache.get(key)
        if cached is None:
            closed = self._tracker.closed_sessions(game, channel)
            cached = (daily_totals(closed), [e - s for s, e in closed], min((s for s, _ in closed), default=None))
            self._stats_cache[key] = cached
        days, durations, first = cached
        live = self._tracker.live_span(game, channel)
        if live is None:
            return days, durations, first
        return (merge_days(days, daily_totals([live])), durations + [live[1] - live[0]],
                live[0] if first is None else min(first, live[0]))

    def _on_tick(self) -> None:
        self._ticks += 1
        self.refresh()
        if self._ticks % 5 == 0:
            self._keep_on_top()

    def _sync_visibility(self) -> None:
        want = not self._user_hidden and (self._running or not self._s.hide_when_offline)
        if want != self.isVisible():
            self.setVisible(want)

    def toggle_hidden(self) -> None:
        self._user_hidden = not self._user_hidden
        self._sync_visibility()

    def _keep_on_top(self) -> None:
        # Manche Spiele im randlosen Fenstermodus schieben sich beim Fokus
        # davor; TOPMOST ohne Aktivierung erneut setzen. Unter Linux genügt
        # WindowStaysOnTopHint (X11); raise_() würde dort den Fokus stehlen.
        # Solange ein Menü oder Dialog offen ist, nicht: Das Overlay schob sich
        # sonst alle 5 s vor das gerade geöffnete Kontextmenü.
        if not self.isVisible() or popup_open():
            return
        set_topmost(self)

    # --- Fenster ------------------------------------------------------------

    def _apply_flags(self) -> None:
        flags = Qt.WindowType.FramelessWindowHint | Qt.WindowType.WindowStaysOnTopHint | Qt.WindowType.Tool
        if self._s.click_through:
            flags |= Qt.WindowType.WindowTransparentForInput
        visible = self.isVisible()
        self.setWindowFlags(flags)
        if visible:
            self.show()

    def _place_initial(self) -> None:
        s = self._s
        if s.x is not None and s.y is not None and QtGui.QGuiApplication.screenAt(QtCore.QPoint(s.x + 20, s.y + 20)):
            self.move(s.x, s.y)
        else:
            area = QtGui.QGuiApplication.primaryScreen().availableGeometry()
            self.move(area.right() - W - 24, area.top() + 24)

    def _clamp_to_screen(self) -> None:
        screen = self.screen() or QtGui.QGuiApplication.primaryScreen()
        area = screen.availableGeometry()
        x = min(max(self.x(), area.left()), area.right() - self.width() + 1)
        y = min(max(self.y(), area.top()), area.bottom() - self.height() + 1)
        if (x, y) != (self.x(), self.y()):
            self.move(x, y)

    # --- Geometrie ----------------------------------------------------------

    def _layout(self) -> _Layout:
        if not self._s.expanded:
            return _Layout(height=self._head())
        lay = _Layout(height=0)
        top = self._head() + 12.0
        if self._channels:
            fm = QtGui.QFontMetricsF(font(9, QtGui.QFont.Weight.DemiBold, 1.5))
            x = float(PAD)
            for ch in ["", *self._channels]:
                w = fm.horizontalAdvance(ch or tr("hud.all")) + 16
                lay.chips.append((ch, QRectF(x, top, w, 18)))
                x += w + 5
            top += 28
        tw = (W - 2 * PAD - 2 * 6) / 3
        for row in range(2):
            for col in range(3):
                lay.tiles.append(QRectF(PAD + col * (tw + 6), top + row * 50, tw, 44))
        top += 94 + 12
        sw = (W - 2 * PAD) / len(TABS)
        for i, key in enumerate(TABS):
            lay.tabs.append((key, tr(f"tab.{key}"), QRectF(PAD + i * sw, top, sw, 22)))
        top += 32
        lay.chart = QRectF(PAD, top, W - 2 * PAD, 112)
        if self._s.tab in SCROLLABLE:
            lay.newer = QRectF(lay.chart.right() - 20, top - 4, 20, 16)
            lay.older = QRectF(lay.newer.left() - 22, top - 4, 20, 16)
        top += 112 + 16
        lay.footer_y = top + 14
        lay.height = top + 26
        return lay

    def _bar_index_at(self, pos: QPointF) -> Optional[int]:
        chart = self._layout().chart
        if not self._bars or not chart.adjusted(0, 0, 0, 16).contains(pos):
            return None
        slot = chart.width() / len(self._bars)
        return min(len(self._bars) - 1, int((pos.x() - chart.left()) / slot))

    # --- Malen --------------------------------------------------------------

    def paintEvent(self, _e: QtGui.QPaintEvent) -> None:
        p = QtGui.QPainter(self)
        p.setRenderHint(QtGui.QPainter.RenderHint.Antialiasing, True)
        p.setRenderHint(QtGui.QPainter.RenderHint.TextAntialiasing, True)
        lay = self._layout()
        self._paint_frame(p, QRectF(0.5, 0.5, W - 1, lay.height - 1))
        self._paint_header(p)
        if self._s.expanded and self._summary is not None:
            self._paint_chips(p, lay)
            self._paint_tiles(p, lay)
            self._paint_tabs(p, lay)
            self._paint_chart(p, lay)
            self._paint_footer(p, lay)
        p.end()

    def _paint_frame(self, p: QtGui.QPainter, r: QRectF) -> None:
        a = self._s.bg_alpha / 100 * 255
        path = chamfer(r, 14)
        grad = QtGui.QLinearGradient(0, r.top(), 0, r.bottom())
        grad.setColorAt(0, rgba((10, 22, 36), a))
        grad.setColorAt(1, rgba((3, 8, 14), a))
        p.fillPath(path, grad)

        # dezenter Lichtschein oben links + Scanlines
        p.save()
        p.setClipPath(path)
        glow = QtGui.QRadialGradient(QPointF(40, 10), 180)
        glow.setColorAt(0, rgba(CYAN, 0.14 * a))
        glow.setColorAt(1, rgba(CYAN, 0))
        p.fillRect(r, glow)
        p.setPen(QtGui.QPen(rgba(CYAN, 9), 1))
        y = r.top() + 2
        while y < r.bottom():
            p.drawLine(QPointF(r.left(), y), QPointF(r.right(), y))
            y += 3
        p.restore()

        p.setPen(QtGui.QPen(rgba(CYAN, 70), 1))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawPath(path)

        # Akzente: helle Schrägkanten, Leiste oben, Klammern an den eckigen Ecken
        bright = QtGui.QPen(rgba(CYAN, 230), 2)
        p.setPen(bright)
        p.drawLine(QPointF(r.left(), r.top() + 14), QPointF(r.left() + 14, r.top()))
        p.drawLine(QPointF(r.right(), r.bottom() - 14), QPointF(r.right() - 14, r.bottom()))
        p.drawLine(QPointF(r.left() + 14, r.top()), QPointF(r.left() + 70, r.top()))
        p.drawLine(QPointF(r.right() - 70, r.bottom()), QPointF(r.right() - 14, r.bottom()))
        p.setPen(QtGui.QPen(rgba(CYAN, 160), 1.5))
        k = 8
        p.drawLine(QPointF(r.right() - k, r.top()), QPointF(r.right(), r.top()))
        p.drawLine(QPointF(r.right(), r.top()), QPointF(r.right(), r.top() + k))
        p.drawLine(QPointF(r.left(), r.bottom() - k), QPointF(r.left(), r.bottom()))
        p.drawLine(QPointF(r.left(), r.bottom()), QPointF(r.left() + k, r.bottom()))

    def _paint_header(self, p: QtGui.QPainter) -> None:
        s = self._summary
        active = self._running and not self._afk and not self._menu
        # Status-Punkt (pulsiert, solange das Spiel läuft; AFK: ruhig gelb)
        c = QPointF(20, 21)
        if self._afk or self._menu:
            p.setPen(QtGui.QPen(rgba(AMBER), 1))
            p.setBrush(rgba(AMBER, 160))
        elif active:
            pulse = 0.5 + 0.5 * math.sin(time.monotonic() * 3.2)
            halo = QtGui.QRadialGradient(c, 5 + 6 * pulse)
            halo.setColorAt(0, rgba(GREEN, 150 * pulse))
            halo.setColorAt(1, rgba(GREEN, 0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(halo)
            p.drawEllipse(c, 11, 11)
            p.setBrush(rgba(GREEN))
        else:
            p.setPen(QtGui.QPen(rgba(DIM), 1))
            p.setBrush(rgba((25, 40, 52)))
        p.drawEllipse(c, 3.5, 3.5)
        # Pinsel zurücksetzen, sonst füllt jedes spätere drawPath (Kacheln,
        # Chips) die Fläche mit dem Grün des Status-Punkts.
        p.setBrush(Qt.BrushStyle.NoBrush)

        # Spielname + Channel-Chip
        f = font(11, QtGui.QFont.Weight.DemiBold, 2.2)
        p.setFont(f)
        p.setPen(rgba(CYAN if self._running else MUTED))
        name = self._game.upper()
        name = QtGui.QFontMetricsF(f).elidedText(name, Qt.TextElideMode.ElideRight, 130)
        p.drawText(QPointF(32, 25), name)
        x = 32 + QtGui.QFontMetricsF(f).horizontalAdvance(name) + 8
        channel = self._live_channel if self._running else (self._s.channel if self._s.channel in self._channels else "")
        if channel:
            self._chip(p, QRectF(x, 13, 0, 15), channel, active=self._running, size=8)

        # Status oben rechts
        p.setFont(font(9, QtGui.QFont.Weight.DemiBold, 2))
        p.setPen(rgba(AMBER if self._afk or self._menu else GREEN if active else DIM))
        p.drawText(QRectF(0, 12, W - 16, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter,
                   tr("hud.afk") if self._afk else tr(f"hud.{self._menu}") if self._menu else tr("hud.in_game") if active else tr("hud.offline"))

        # große Session-Uhr
        self._paint_clock(p, fmt_clock(self._duration), QPointF(15, 64), active)
        if self._ring_rects():
            self._paint_anti_afk(p)

        # Heute / Woche rechts
        if s is not None:
            for baseline, label, value in ((46, tr("hud.today"), s.today), (64, tr("hud.week"), s.week)):
                vf = font(14, QtGui.QFont.Weight.DemiBold)
                p.setFont(vf)
                txt = fmt_hm(value)
                vw = QtGui.QFontMetricsF(vf).horizontalAdvance(txt)
                p.setPen(rgba(TEXT))
                p.drawText(QPointF(W - 16 - vw, baseline), txt)
                lf = font(8, QtGui.QFont.Weight.DemiBold, 1.8)
                p.setFont(lf)
                p.setPen(rgba(MUTED))
                lw = QtGui.QFontMetricsF(lf).horizontalAdvance(label)
                p.drawText(QPointF(W - 16 - vw - 7 - lw, baseline), label)

        if self._server_line:
            self._paint_server(p)

        # Aufklapp-Pfeil
        cx, cy = W / 2, self._head() - (5 if self._server_line else 7)
        d = -1 if self._s.expanded else 1
        p.setPen(QtGui.QPen(rgba(CYAN, 110), 1.3))
        p.drawPolyline(QtGui.QPolygonF([QPointF(cx - 5, cy - 2 * d), QPointF(cx, cy + 2 * d), QPointF(cx + 5, cy - 2 * d)]))

        if self._s.expanded:
            y = self._head() + 2
            g = QtGui.QLinearGradient(PAD, 0, W - PAD, 0)
            g.setColorAt(0, rgba(CYAN, 0))
            g.setColorAt(0.5, rgba(CYAN, 120))
            g.setColorAt(1, rgba(CYAN, 0))
            p.setPen(QtGui.QPen(QtGui.QBrush(g), 1))
            p.drawLine(QPointF(PAD, y), QPointF(W - PAD, y))

    def _paint_server(self, p: QtGui.QPainter) -> None:
        """Shard links, Server-FPS in der Mitte, Ping rechts; ohne Telemetrie nur der Shard.

        Mit Kacheln: Shard links, Zeit darauf rechts, die Werte in der Reihe darunter."""
        p.setPen(QtGui.QPen(rgba(CYAN, 40), 1))
        p.drawLine(QPointF(PAD, H_COMPACT - 5), QPointF(W - PAD, H_COMPACT - 5))
        lf, vf = font(8, QtGui.QFont.Weight.DemiBold, 1.4), font(12, QtGui.QFont.Weight.DemiBold)
        lm, vm = QtGui.QFontMetricsF(lf), QtGui.QFontMetricsF(vf)
        y = H_COMPACT + 11.0

        def width(label: str, value: str) -> float:
            return lm.horizontalAdvance(label) + 4 + vm.horizontalAdvance(value)

        def draw(x: float, label: str, value: str, color: tuple[int, int, int]) -> None:
            p.setFont(lf)
            p.setPen(rgba(MUTED))
            p.drawText(QPointF(x, y), label)
            p.setFont(vf)
            p.setPen(rgba(color))
            p.drawText(QPointF(x + lm.horizontalAdvance(label) + 4, y), value)

        if self._menu == gamelog.MENU or not (self._shard or self._metrics):
            text = tr("hud.no_server") if self._menu == gamelog.MENU else "–"
            return draw(15, tr("hud.server"), text, MUTED)
        if self._s.server_tiles:
            right = W - 16.0
            if self._shard_since is not None:
                value = fmt_hm(max(0.0, time.time() - self._shard_since))
                right -= width(tr("hud.shard_for"), value)
                draw(right, tr("hud.shard_for"), value, TEXT)
            room = right - 15 - width(tr("hud.shard"), "") - 10
            draw(15, tr("hud.shard"), vm.elidedText(gamelog.short_shard(self._shard) or "–",
                                                    Qt.TextElideMode.ElideMiddle, int(room)), TEXT)
            if self._server_tiles:
                self._paint_server_tiles(p, y + 8)
            return
        m = self._metrics
        fps = m.server_fps if m else None
        ping = m.ping_ms if m else None
        right = W - 16.0
        if ping is not None:
            value = f"{ping:.0f} ms"
            right -= width(tr("hud.ping"), value)
            draw(right, tr("hud.ping"), value, _ping_color(ping))
        shard = gamelog.short_shard(self._shard) or "–"
        shard = vm.elidedText(shard, Qt.TextElideMode.ElideMiddle, 200 if m is None else 62)
        left = 15 + width(tr("hud.shard"), shard)
        draw(15, tr("hud.shard"), shard, TEXT)
        if fps is not None:
            value = f"{fps:.0f} FPS"
            draw((left + right - width(tr("hud.server"), value)) / 2, tr("hud.server"), value, _fps_color(fps))

    def _paint_server_tiles(self, p: QtGui.QPainter, top: float) -> None:
        m = self._metrics or Metrics()
        fps, ping, loss, own = m.server_fps, m.ping_ms, m.loss_percent, m.client_fps
        items = (
            (tr("hud.server"), fps, "FPS", _fps_color),
            (tr("hud.ping"), ping, "ms", _ping_color),
            (tr("hud.loss"), loss, "%", lambda v: GREEN if v < 1 else AMBER if v < 5 else RED),
            (tr("hud.own_fps"), own, "FPS", lambda v: TEXT))
        gap = 6.0
        w = (W - 2 * PAD - gap * (len(items) - 1)) / len(items)
        for i, (label, value, unit, color_of) in enumerate(items):
            r = QRectF(PAD + i * (w + gap), top, w, 34)
            color = MUTED if value is None else color_of(value)
            path = chamfer(r, 5)
            p.fillPath(path, rgba(CYAN, 18))
            p.setPen(QtGui.QPen(rgba(color, 110), 1))
            p.drawPath(path)
            p.setFont(font(8, QtGui.QFont.Weight.DemiBold, 1.0))
            p.setPen(rgba(MUTED))
            p.drawText(QPointF(r.left() + 7, r.top() + 13), label)
            p.setFont(font(13, QtGui.QFont.Weight.DemiBold))
            p.setPen(rgba(color))
            # kleiner Verlust soll nicht als 0 % erscheinen
            text = "–" if value is None else f"{value:.1f} {unit}" if unit == "%" and 0.05 <= value < 9.95 else f"{value:.0f} {unit}"
            p.drawText(QPointF(r.left() + 7, r.top() + 28), text)

    def _paint_anti_afk(self, p: QtGui.QPainter) -> None:
        """Je Anti-AFK-Aktion ein Ring, der sich bis zum nächsten Senden füllt.

        Grau, wenn die Aktion aus ist oder das Spiel nicht im Vordergrund (dann wird nichts gesendet).
        """
        progress = dict(self.anti_afk.progress())
        for action, box in self._ring_rects():
            on = action in progress
            done = progress.get(action, 0.0)
            color = CYAN if on and not self.anti_afk.waiting else DIM
            c = box.center()
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.setPen(QtGui.QPen(rgba(color, 45), 2.4))
            p.drawEllipse(box)
            pen = QtGui.QPen(rgba(color), 2.4)
            pen.setCapStyle(Qt.PenCapStyle.FlatCap)
            p.setPen(pen)
            p.drawArc(box, 90 * 16, -round(done * 360 * 16))  # von 12 Uhr im Uhrzeigersinn
            p.setPen(QtGui.QPen(rgba(color, 220 if on else 140), 1.2))
            if action == "key":
                p.setFont(font(8, QtGui.QFont.Weight.Bold))
                p.drawText(box, Qt.AlignmentFlag.AlignCenter, antiafk.key_name())
            else:  # kleine Maus
                p.drawRoundedRect(QRectF(c.x() - 2.6, c.y() - 4, 5.2, 8), 2.6, 2.6)
                p.drawLine(QPointF(c.x(), c.y() - 4), QPointF(c.x(), c.y() - 1.5))

    def _ring_rects(self) -> list[tuple[str, QRectF]]:
        """Anti-AFK-Ringe (Taste, Maus) neben der Uhr; anklickbar, solange das Spiel läuft."""
        if not (self._running and self.anti_afk is not None and self._s.anti_afk_hud and antiafk.SUPPORTED):
            return []
        r, y = 9.0, ANTI_AFK_RECT.center().y() + 1
        return [(a, QRectF(ANTI_AFK_RECT.left() + 13 + i * 26 - r, y - r, 2 * r, 2 * r))
                for i, a in enumerate(("key", "mouse"))]

    def toggle_anti_afk_action(self, action: str) -> None:
        """Klick auf einen Ring: diese Aktion ein/aus. Ist Anti-AFK ganz aus, startet es nur mit ihr."""
        s = self._s
        name = "anti_afk_key" if action == "key" else "anti_afk_mouse"
        other = "anti_afk_mouse" if action == "key" else "anti_afk_key"
        if not s.anti_afk_on:
            s.anti_afk_on = True
            setattr(s, name, True)
            setattr(s, other, False)
        elif not getattr(s, name):
            setattr(s, name, True)
        elif getattr(s, other):
            setattr(s, name, False)
        else:
            s.anti_afk_on = False  # letzte Aktion: ganz aus, Auswahl bleibt fürs Tastenkürzel
        self._changed()

    def _paint_clock(self, p: QtGui.QPainter, text: str, origin: QPointF, active: bool) -> None:
        """Ziffern in fester Breite, damit die Uhr beim Zählen nicht wackelt."""
        f = font(32, QtGui.QFont.Weight.DemiBold)
        fm = QtGui.QFontMetricsF(f)
        cell = max(fm.horizontalAdvance(d) for d in "0123456789")
        colon = fm.horizontalAdvance(":") + 2
        p.setFont(f)
        passes = [((-1, 0), rgba(CYAN, 45)), ((1, 0), rgba(CYAN, 45)), ((0, -1), rgba(CYAN, 35)),
                  ((0, 1), rgba(CYAN, 35)), ((0, 0), rgba(TEXT))] if active else [((0, 0), rgba(DIM))]
        for (dx, dy), color in passes:
            p.setPen(color)
            x = origin.x()
            for ch in text:
                w = colon if ch == ":" else cell
                p.drawText(QPointF(x + (w - fm.horizontalAdvance(ch)) / 2 + dx, origin.y() + dy), ch)
                x += w

    def _chip(self, p: QtGui.QPainter, r: QRectF, text: str, active: bool, size: int = 9) -> QRectF:
        color = CHANNEL_COLORS.get(text, CYAN)
        f = font(size, QtGui.QFont.Weight.DemiBold, 1.5)
        if r.width() == 0:
            r = QRectF(r.left(), r.top(), QtGui.QFontMetricsF(f).horizontalAdvance(text) + 12, r.height())
        path = chamfer(r, 4)
        # Aktiv: volle Farbfläche mit dunkler Schrift — helle Schrift auf
        # halbtransparentem Grün/Gelb war kaum lesbar. Beide Farben sind im
        # Menü unter "Farben" frei wählbar.
        if active:
            bg = QtGui.QColor(self._s.chip_bg) if self._s.chip_bg else rgba(color, 235)
            fg = QtGui.QColor(self._s.chip_fg) if self._s.chip_fg else rgba((4, 14, 22))
            p.fillPath(path, bg)
            p.setPen(QtGui.QPen(QtGui.QColor(self._s.chip_bg) if self._s.chip_bg else rgba(color), 1))
        else:
            fg = rgba(MUTED)
            p.fillPath(path, rgba(color, 16))
            p.setPen(QtGui.QPen(rgba(color, 90), 1))
        p.drawPath(path)
        p.setFont(f)
        p.setPen(fg)
        p.drawText(r, Qt.AlignmentFlag.AlignCenter, text)
        return r

    def _paint_chips(self, p: QtGui.QPainter, lay: _Layout) -> None:
        current = self._s.channel if self._s.channel in self._channels else ""
        for ch, r in lay.chips:
            self._chip(p, r, ch or tr("hud.all"), active=ch == current)

    def _paint_tiles(self, p: QtGui.QPainter, lay: _Layout) -> None:
        s = self._summary
        streak = f"{s.streak} {tr('hud.day') if s.streak == 1 else tr('hud.days')}"
        items = ((tr("hud.today"), fmt_hm(s.today)), (tr("hud.week"), fmt_hm(s.week)),
                 (tr("hud.month"), fmt_hm(s.month)), (tr("hud.year"), fmt_hm(s.year)),
                 (tr("hud.total"), fmt_hm(s.total)), (tr("hud.streak"), streak))
        # Eingefärbt nur, solange das Spiel läuft; offline die dunkle HUD-Optik.
        colored = self._running
        bg = QtGui.QColor(self._s.tile_bg) if colored and self._s.tile_bg else None
        fg = QtGui.QColor(self._s.tile_fg) if colored and self._s.tile_fg else rgba(TEXT)
        label_color = QtGui.QColor(fg)
        label_color.setAlpha(170)
        if not (colored and self._s.tile_fg):
            label_color = rgba(MUTED)
        for r, (label, value) in zip(lay.tiles, items):
            path = chamfer(r, 6)
            if bg is not None:
                p.fillPath(path, bg)
                p.setPen(QtGui.QPen(bg, 1))
                p.drawPath(path)
            else:
                g = QtGui.QLinearGradient(0, r.top(), 0, r.bottom())
                g.setColorAt(0, rgba(CYAN, 26))
                g.setColorAt(1, rgba(CYAN, 6))
                p.fillPath(path, g)
                p.setPen(QtGui.QPen(rgba(CYAN, 45), 1))
                p.drawPath(path)
                p.setPen(QtGui.QPen(rgba(CYAN, 200), 2))
                p.drawLine(QPointF(r.left() + 1, r.top() + 12), QPointF(r.left() + 1, r.bottom() - 10))
            label_font = font(8, QtGui.QFont.Weight.DemiBold, 1.8)
            p.setFont(label_font)
            p.setPen(label_color)
            p.drawText(QPointF(r.left() + 9, r.top() + 16), label)
            if label == tr("hud.total") and self._first_ts is not None:
                self._paint_since(p, r, QtGui.QFontMetricsF(label_font).horizontalAdvance(label), label_color)
            p.setFont(font(15, QtGui.QFont.Weight.DemiBold))
            p.setPen(fg)
            p.drawText(QPointF(r.left() + 9, r.top() + 36), value)

    def _paint_since(self, p: QtGui.QPainter, r: QRectF, label_width: float, color: QtGui.QColor) -> None:
        """Datum der ersten Aufzeichnung klein rechts in der Kopfzeile der GESAMT-Kachel – seit wann gezählt wird.
        Passt das volle Datum nicht neben das Wort, das kürzere (ohne Jahr) bzw. gar keins."""
        first = datetime.fromtimestamp(self._first_ts)
        f = font(8, QtGui.QFont.Weight.Normal)
        fm = QtGui.QFontMetricsF(f)
        room = r.width() - 9 - label_width - 6 - 7
        text = next((t for t in (first.strftime(tr("fmt.date_compact")), first.strftime(tr("fmt.date_short")))
                     if fm.horizontalAdvance(t) <= room), None)
        if text is None:
            return
        p.setFont(f)
        p.setPen(color)
        p.drawText(QRectF(r.left(), r.top() + 6, r.width() - 7, 12),
                   Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, text)

    def _paint_tabs(self, p: QtGui.QPainter, lay: _Layout) -> None:
        wide = font(9, QtGui.QFont.Weight.DemiBold, 2)
        narrow = font(8, QtGui.QFont.Weight.DemiBold, 0.5)
        for key, label, r in lay.tabs:
            # lange Wörter (z. B. "TYDZIEŃ") enger setzen statt abzuschneiden
            fits = QtGui.QFontMetricsF(wide).horizontalAdvance(label) <= r.width() - 4
            p.setFont(wide if fits else narrow)
            active = key == self._s.tab
            if active:
                g = QtGui.QLinearGradient(0, r.top(), 0, r.bottom())
                g.setColorAt(0, rgba(CYAN, 10))
                g.setColorAt(1, rgba(CYAN, 45))
                p.fillRect(r, g)
                p.setPen(QtGui.QPen(rgba(CYAN, 240), 2))
                p.drawLine(QPointF(r.left() + 4, r.bottom()), QPointF(r.right() - 4, r.bottom()))
            else:
                p.setPen(QtGui.QPen(rgba(CYAN, 30), 1))
                p.drawLine(QPointF(r.left() + 4, r.bottom()), QPointF(r.right() - 4, r.bottom()))
            p.setPen(rgba(CYAN if active else MUTED))
            p.drawText(r, Qt.AlignmentFlag.AlignCenter, label)

    def _paint_chart(self, p: QtGui.QPainter, lay: _Layout) -> None:
        chart = lay.chart
        vmax = max(self._totals, default=0.0)  # Skala immer nach allen Channels
        filtered = bool(self._filter)
        top = chart.top() + 14
        base = chart.bottom()
        span = base - top

        p.setPen(QtGui.QPen(rgba(CYAN, 22), 1, Qt.PenStyle.DashLine))
        for k in (1 / 3, 2 / 3, 1.0):
            y = base - span * k
            p.drawLine(QPointF(chart.left(), y), QPointF(chart.right(), y))
        p.setPen(QtGui.QPen(rgba(CYAN, 90), 1))
        p.drawLine(QPointF(chart.left(), base), QPointF(chart.right(), base))
        p.setFont(font(8, QtGui.QFont.Weight.DemiBold, 1))
        p.setPen(rgba(DIM))
        p.drawText(QPointF(chart.left(), chart.top() + 8), tr("hud.max", value=fmt_hm(vmax)) if vmax else tr("hud.no_data"))
        self._paint_arrows(p, lay)

        n = len(self._bars)
        slot = chart.width() / n
        bw = min(34.0, max(4.0, slot * 0.6))  # bei nur 1–2 Jahren keine Riesenbalken
        label_font = font(8, QtGui.QFont.Weight.DemiBold)
        fm = QtGui.QFontMetricsF(label_font)
        widest = max(fm.horizontalAdvance(b.short) for b, _ in self._bars)
        label_every = 1 if widest + 4 <= slot else 2
        for i, (bucket, v) in enumerate(self._bars):
            x = chart.left() + i * slot + (slot - bw) / 2
            last = i == n - 1 and self._offset == 0  # laufender Zeitraum (nur ohne Zurückblättern sichtbar)
            hover = i == self._hover
            if filtered:
                color = CHANNEL_COLORS.get(self._filter, CYAN)
                total = self._totals[i]
                if total > v and vmax > 0:
                    # Schatten: Anteil der übrigen Channels
                    th = max(2.0, total / vmax * span)
                    ghost = QRectF(x, base - th, bw, th)
                    p.fillRect(ghost, rgba(MUTED, 45 if hover else 28))
                    p.fillRect(QRectF(ghost.left(), ghost.top(), ghost.width(), 1), rgba(MUTED, 110))
            else:
                color = GREEN if last else CYAN
            if v > 0 and vmax > 0:
                h = max(2.0, v / vmax * span)
                r = QRectF(x, base - h, bw, h)
                if hover or last:
                    p.fillRect(r.adjusted(-3, -3, 3, 0), rgba(color, 40 if hover else 22))
                g = QtGui.QLinearGradient(0, r.top(), 0, r.bottom())
                g.setColorAt(0, rgba(color, 255 if hover else 220))
                g.setColorAt(1, rgba(color, 40))
                p.fillRect(r, g)
                p.fillRect(QRectF(r.left(), r.top(), r.width(), 2), rgba((240, 252, 255) if hover else color))
            else:
                p.fillRect(QRectF(x, base - 1, bw, 1), rgba(color, 70))
            if last or hover or (n - 1 - i) % label_every == 0:
                p.setFont(label_font)
                p.setPen(rgba(TEXT if (hover or last) else DIM))
                p.drawText(QRectF(x - 10, base + 3, bw + 20, 12), Qt.AlignmentFlag.AlignCenter, bucket.short)

    def _paint_arrows(self, p: QtGui.QPainter, lay: _Layout) -> None:
        """‹ › oben rechts am Diagramm; ausgegraut, wenn es in die Richtung nicht weitergeht."""
        if lay.older.isNull():
            return
        for r, enabled, d in ((lay.older, self._offset < self._max_offset, -1), (lay.newer, self._offset > 0, 1)):
            c = r.center()
            if enabled and self._hover_arrow == d:
                p.fillPath(chamfer(r, 3), rgba(CYAN, 40))
            p.setPen(QtGui.QPen(rgba(CYAN, 230 if enabled else 45), 1.6))
            p.drawPolyline(QtGui.QPolygonF([QPointF(c.x() - 2 * d, c.y() - 4), QPointF(c.x() + 2 * d, c.y()),
                                            QPointF(c.x() - 2 * d, c.y() + 4)]))

    def _paint_footer(self, p: QtGui.QPainter, lay: _Layout) -> None:
        s = self._summary
        if self._hover is not None and self._hover < len(self._bars):
            bucket, v = self._bars[self._hover]
            if self._filter:
                total = self._totals[self._hover]
                text = f"{bucket.long}  ·  {self._filter} {fmt_hm(v)} / {fmt_hm(total)}"
            else:
                text = f"{bucket.long}   ·   {fmt_hm(v)}"
            color = TEXT
        else:
            text = tr("hud.footer", count=s.sessions, average=fmt_hm(s.average), longest=fmt_hm(s.longest))
            color = MUTED
        p.setFont(font(9, QtGui.QFont.Weight.DemiBold, 1.2))
        p.setPen(rgba(color))
        p.drawText(QRectF(0, lay.footer_y - 11, W, 16), Qt.AlignmentFlag.AlignCenter, text)

    # --- Maus ---------------------------------------------------------------

    def mousePressEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() == Qt.MouseButton.LeftButton:
            self._press = (e.globalPosition().toPoint(), self.pos())
            self._moved = False

    def mouseMoveEvent(self, e: QtGui.QMouseEvent) -> None:
        if self._press is not None and not self._s.locked:
            start, origin = self._press
            delta = e.globalPosition().toPoint() - start
            if self._moved or delta.manhattanLength() > 4:
                self._moved = True
                self.move(origin + delta)
                return
        over_server = self._server_line and H_COMPACT - 4 <= e.position().y() < self._head()
        self.setToolTip(self._shard if over_server else "")  # vollständige Shard-Kennung
        arrow = self._arrow_at(e.position()) if self._s.expanded else 0
        hover = self._bar_index_at(e.position()) if self._s.expanded and not arrow else None
        if hover != self._hover or arrow != self._hover_arrow:
            self._hover = hover
            self._hover_arrow = arrow
            self.update()

    def _arrow_at(self, pos: QPointF) -> int:
        lay = self._layout()
        if lay.older.adjusted(-3, -3, 1, 3).contains(pos):
            return -1
        if lay.newer.adjusted(-1, -3, 3, 3).contains(pos):
            return 1
        return 0

    def scroll_chart(self, steps: int) -> None:
        """Positiv = in die Vergangenheit, negativ = Richtung heute."""
        offset = max(0, min(self._max_offset, self._offset + steps))
        if offset != self._offset:
            self._offset = offset
            self.refresh()

    def wheelEvent(self, e: QtGui.QWheelEvent) -> None:
        lay = self._layout()
        if not self._s.expanded or lay.older.isNull() or not lay.chart.adjusted(0, -8, 0, 16).contains(e.position()):
            return
        delta = e.angleDelta()
        # Rad nach oben bzw. nach links = ältere Zeiträume; Touchpads liefern
        # kleine Schritte, die erst gesammelt werden
        self._wheel += delta.y() or -delta.x()
        steps = int(self._wheel / 120)
        if steps:
            self._wheel -= steps * 120
            self.scroll_chart(steps)

    def mouseReleaseEvent(self, e: QtGui.QMouseEvent) -> None:
        if e.button() != Qt.MouseButton.LeftButton or self._press is None:
            return
        self._press = None
        if self._moved:
            self._s.x, self._s.y = self.x(), self.y()
            self._save()
            return
        pos = e.position()
        lay = self._layout()
        arrow = self._arrow_at(pos) if self._s.expanded else 0
        if arrow:
            page = max(1, len(self._bars) // 2)
            return self.scroll_chart(-arrow * page)
        for action, r in self._ring_rects():
            if r.adjusted(-3, -3, 3, 3).contains(pos):
                return self.toggle_anti_afk_action(action)
        for ch, r in lay.chips:
            if r.contains(pos):
                self._s.channel = ch
                self._offset = 0
                return self._changed()
        for key, _label, r in lay.tabs:
            if r.contains(pos):
                self._s.tab = key
                self._offset = 0
                return self._changed()
        if pos.y() < self._head():
            self.set_expanded(not self._s.expanded)

    def leaveEvent(self, _e: QtCore.QEvent) -> None:
        if self._hover is not None or self._hover_arrow:
            self._hover = None
            self._hover_arrow = 0
            self.update()

    def contextMenuEvent(self, e: QtGui.QContextMenuEvent) -> None:
        menu = QtWidgets.QMenu(self)
        self.populate_menu(menu)
        menu.exec(e.globalPos())

    # --- Aktionen / Menü ----------------------------------------------------

    def _changed(self) -> None:
        self._save()
        self.refresh()

    def set_expanded(self, on: bool) -> None:
        self._s.expanded = on
        self._hover = None
        self._changed()

    def populate_menu(self, menu: QtWidgets.QMenu, tray: bool = False) -> None:
        s = self._s
        title = menu.addAction(f"SC PLAYTIME  {__version__}")
        title.setEnabled(False)
        if self.updates is not None:
            self.updates.add_install_action(menu)
        if tray:
            menu.addAction(tr("menu.show") if self._user_hidden else tr("menu.hide"), self.toggle_hidden)
        self._check(menu, tr("menu.expanded"), s.expanded, self.set_expanded)

        games = menu.addMenu(tr("menu.game"))
        group = QtGui.QActionGroup(games)
        for g in s.game_list():
            act = games.addAction(f"{g.name}   ({g.exe})")
            act.setCheckable(True)
            act.setChecked(g.name == self._game)
            act.setActionGroup(group)
            act.triggered.connect(lambda _c=False, n=g.name: self._select_game(n))
        games.addSeparator()
        games.addAction(tr("menu.add_game"), self._add_game)
        if len(s.game_list()) > 1:
            remove = games.addMenu(tr("menu.remove_game"))
            for g in s.game_list():
                act = remove.addAction(g.name)
                act.triggered.connect(lambda _c=False, n=g.name: self._remove_game(n))
        menu.addAction(tr("menu.stats"), self.show_stats)
        menu.addAction(tr("menu.sessions"), self.show_sessions)

        menu.addSeparator()
        menu.addAction(self._slider(menu, tr("menu.background"), 0, 100, s.bg_alpha, self._set_bg_alpha))
        menu.addAction(self._slider(menu, tr("menu.opacity"), 20, 100, s.opacity, self._set_opacity))
        colors = menu.addMenu(tr("menu.colors"))
        self._color_menu(colors.addMenu(tr("menu.colors_tiles")), "tile", TILE_PRESETS)
        self._color_menu(colors.addMenu(tr("menu.colors_chip")), "chip", CHIP_PRESETS)
        self._language_menu(menu.addMenu(flag_icon(i18n.language()), tr("menu.language")))
        menu.addSeparator()
        self._check(menu, tr("menu.lock"), s.locked, lambda on: self._set("locked", on))
        self._check(menu, tr("menu.click_through"), s.click_through, self._set_click_through)
        self._check(menu, tr("menu.hide_offline"), s.hide_when_offline,
                    lambda on: self._set("hide_when_offline", on))
        self._check(menu, tr("menu.count_menu"), s.count_menu, self._set_count_menu)
        self._server_menu(menu.addMenu(tr("menu.server_hud")))
        self._afk_menu(menu.addMenu(tr("menu.afk")))
        if antiafk.SUPPORTED:
            self._anti_afk_menu(menu.addMenu(tr("menu.anti_afk")))
        menu.addAction(tr("menu.hotkeys"), self._edit_hotkeys)
        self._check(menu, tr("menu.autostart_win" if sys.platform == "win32" else "menu.autostart_other"),
                    autostart.is_enabled(), autostart.set_enabled)
        menu.addSeparator()
        menu.addAction(tr("menu.help"), docs.show_help)
        menu.addAction(tr("menu.changelog"), docs.show_changelog)
        menu.addAction(tr("menu.about"), lambda: dialogs.show_about(app_icon()))
        if self.updates is not None:
            self.updates.populate_menu(menu)
        menu.addSeparator()
        self._data_menu(menu.addMenu(tr("menu.data")))
        menu.addAction(tr("menu.quit"), QtWidgets.QApplication.quit)

    def _afk_menu(self, menu: QtWidgets.QMenu) -> None:
        group = QtGui.QActionGroup(menu)
        for minutes in (0, *AFK_CHOICES):
            act = menu.addAction(tr("afk.minutes", minutes=minutes) if minutes else tr("afk.off"))
            act.setCheckable(True)
            act.setChecked(self._s.afk_minutes == minutes)
            act.setActionGroup(group)
            act.triggered.connect(lambda _c=False, m=minutes: self._set_afk(m))

    def _set_afk(self, minutes: int) -> None:
        self._s.afk_minutes = minutes
        self._tracker.afk_s = minutes * 60.0
        self._changed()

    def _server_menu(self, menu: QtWidgets.QMenu) -> None:
        s = self._s
        group = QtGui.QActionGroup(menu)
        for text, on, tiles in (("server.off", False, s.server_tiles), ("server.line", True, False),
                                ("server.tiles", True, True)):
            act = menu.addAction(tr(text))
            act.setCheckable(True)
            act.setChecked(s.server_hud == on and (not on or s.server_tiles == tiles))
            act.setActionGroup(group)
            act.triggered.connect(lambda _c=False, o=on, k=tiles: self._set_server(o, k))

    def _set_server(self, on: bool, tiles: bool) -> None:
        self._s.server_tiles = tiles
        self._set("server_hud", on)

    def _set_count_menu(self, on: bool) -> None:
        self._tracker.count_menu = on
        self._set("count_menu", on)

    def _anti_afk_menu(self, menu: QtWidgets.QMenu) -> None:
        s = self._s
        self._check(menu, tr("anti_afk.on"), s.anti_afk_on, lambda on: self._set("anti_afk_on", on))
        self._check(menu, tr("anti_afk.hud"), s.anti_afk_hud, lambda on: self._set("anti_afk_hud", on))
        menu.addSeparator()
        self._check(menu, tr("anti_afk.mouse"), s.anti_afk_mouse, lambda on: self._set("anti_afk_mouse", on))
        self._choice_menu(menu.addMenu(tr("anti_afk.pattern")), "anti_afk_pattern",
                          [(p, tr(f"pattern.{p}")) for p in antiafk.PATTERNS])
        menu.addAction(self._slider(menu, tr("anti_afk.pixels"), 1, antiafk.MAX_PIXELS, s.anti_afk_pixels,
                                    self._set_pixels, unit="px"))
        self._choice_menu(menu.addMenu(tr("anti_afk.speed")), "anti_afk_speed",
                          [(k, tr(f"speed.{k}")) for k in antiafk.SPEEDS])
        self._choice_menu(menu.addMenu(tr("anti_afk.mouse_every")), "anti_afk_mouse_s",
                          [(sec, _every(sec)) for sec in antiafk.MOUSE_INTERVALS])
        menu.addSeparator()
        key = antiafk.key_name()
        self._check(menu, tr("anti_afk.key", name=key), s.anti_afk_key, lambda on: self._set("anti_afk_key", on))
        self._choice_menu(menu.addMenu(tr("anti_afk.key_every", name=key)), "anti_afk_key_s",
                          [(sec, _every(sec)) for sec in antiafk.KEY_INTERVALS])
        menu.addSeparator()
        hint = menu.addAction(tr("anti_afk.hint"))
        hint.setEnabled(False)

    def _choice_menu(self, menu: QtWidgets.QMenu, name: str, choices: list[tuple[object, str]]) -> None:
        group = QtGui.QActionGroup(menu)
        for value, text in choices:
            act = menu.addAction(text)
            act.setCheckable(True)
            act.setChecked(getattr(self._s, name) == value)
            act.setActionGroup(group)
            act.triggered.connect(lambda _c=False, v=value: self._set(name, v))

    def _set_pixels(self, v: int) -> None:
        self._s.anti_afk_pixels = v
        self._save()

    def _data_menu(self, menu: QtWidgets.QMenu) -> None:
        menu.addAction(tr("menu.export_csv"), lambda: self._export("csv"))
        menu.addAction(tr("menu.export_json"), lambda: self._export("json"))
        menu.addSeparator()
        if self.backup_now is not None:
            menu.addAction(tr("menu.backup_now"), self._backup_now)
        self._check(menu, tr("menu.auto_backup"), self._s.auto_backup, lambda on: self._set("auto_backup", on))
        menu.addAction(tr("menu.backup_folder"), lambda: _open_folder(backup.backup_dir(data_dir())))
        menu.addSeparator()
        if self.merge_rows is not None:
            menu.addAction(tr("menu.merge"), self._merge)
        if self.log_dirs():
            menu.addAction(tr("menu.trim"), self._trim)
        menu.addAction(tr("menu.data_folder"), lambda: _open_folder(data_dir()))

    # --- Auswertung, Sessions, Daten -----------------------------------------

    def show_stats(self) -> None:
        rows = [r for r in self._tracker.rows(self._game) if not self._filter or r.channel == self._filter]
        dialogs.show_stats(self._game, self._filter, self._tracker.sessions(self._game, self._filter),
                           self._tracker.versioned(self._game, self._filter), app_icon(), rows)

    def show_sessions(self) -> None:
        dialogs.show_sessions(self._tracker, self._game, self.refresh, app_icon())

    def _export(self, kind: str) -> None:
        rows = self._tracker.rows()
        name = f"sc-playtime-{datetime.now():%Y-%m-%d}.{kind}"
        start = str(Path(QtCore.QStandardPaths.writableLocation(
            QtCore.QStandardPaths.StandardLocation.DocumentsLocation)) / name)
        # Overlay als Besitzer: der Dateidialog erscheint sonst hinter dem Spiel
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, tr("export.title"), start, tr(f"export.filter_{kind}"))
        if not path:
            return
        text = export.to_csv(rows, tr("csv.delimiter")) if kind == "csv" else export.to_json(rows)
        try:
            # BOM, damit Excel Umlaute im CSV richtig erkennt
            Path(path).write_text(text, encoding="utf-8-sig" if kind == "csv" else "utf-8", newline="")
        except OSError as exc:
            QtWidgets.QMessageBox.warning(None, tr("export.title"), tr("export.failed", error=exc))
            return
        QtWidgets.QMessageBox.information(None, tr("export.title"), tr("export.done", count=len(rows), path=path))

    def _merge(self) -> None:
        """Sessions eines anderen PCs (dessen playtime.db oder eine Sicherung) übernehmen."""
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("merge.title"), "", tr("merge.filter"))
        if not path or self.merge_rows is None:
            return
        if Path(path).resolve() == (data_dir() / "playtime.db").resolve():
            QtWidgets.QMessageBox.warning(None, tr("merge.title"), tr("merge.same"))
            return
        try:
            plan = merge.plan(self._tracker.rows(), merge.read_sessions(Path(path)))
        except (OSError, sqlite3.Error) as exc:
            QtWidgets.QMessageBox.warning(None, tr("merge.title"), tr("merge.failed", error=exc))
            return
        if not plan.new:
            QtWidgets.QMessageBox.information(None, tr("merge.title"), tr("merge.nothing", duplicates=plan.duplicates))
            return
        text = tr("merge.confirm", count=len(plan.new), duplicates=plan.duplicates)
        known = {g.name for g in self._s.game_list()}
        missing = [g for g in plan.games() if g not in known]
        if missing:
            text += "\n\n" + tr("merge.missing_games", games=", ".join(missing))
        answer = QtWidgets.QMessageBox.question(None, tr("merge.title"), text)
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            if self.backup_now is not None:
                self.backup_now()  # Stand vorher sichern, falls man es sich anders überlegt
            self.merge_rows(plan.new)
        except (OSError, sqlite3.Error) as exc:
            QtWidgets.QMessageBox.warning(None, tr("merge.title"), tr("merge.failed", error=exc))
            return
        self.refresh()
        QtWidgets.QMessageBox.information(None, tr("merge.title"), tr("merge.done", count=len(plan.new)))

    def _trim(self) -> None:
        """Menü- und Ladezeit nachträglich aus alten Sessions nehmen, soweit es dazu noch Logs gibt."""
        rows = [r for r in self._tracker.rows() if not self._tracker.is_live(r.id)]
        dirs = self.log_dirs()
        result: list[trim.TrimPlan] = []
        progress = QtWidgets.QProgressDialog(tr("trim.reading"), "", 0, 0)
        progress.setWindowTitle(tr("trim.title"))
        progress.setCancelButton(None)
        progress.setWindowModality(Qt.WindowModality.ApplicationModal)
        progress.setMinimumDuration(0)
        progress.show()
        worker = threading.Thread(target=lambda: result.append(trim.plan(rows, dirs)), daemon=True)
        worker.start()
        loop = QtCore.QEventLoop()
        timer = QtCore.QTimer(interval=100, timeout=lambda: worker.is_alive() or loop.quit())
        timer.start()
        loop.exec()
        timer.stop()
        progress.close()
        if not result:
            return
        found = result[0]
        if not found.changes:
            QtWidgets.QMessageBox.information(None, tr("trim.title"), tr("trim.nothing"))
            return
        answer = QtWidgets.QMessageBox.question(None, tr("trim.title"), tr(
            "trim.confirm", count=len(found.changes), removed=fmt_hm(found.removed), unknown=found.unknown))
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        try:
            if self.backup_now is not None:
                self.backup_now()
            self._tracker.replace_sessions(found.changes)
        except (OSError, sqlite3.Error) as exc:
            QtWidgets.QMessageBox.warning(None, tr("trim.title"), tr("merge.failed", error=exc))
            return
        self.refresh()
        QtWidgets.QMessageBox.information(None, tr("trim.title"), tr("trim.done", removed=fmt_hm(found.removed)))

    def _backup_now(self) -> None:
        try:
            path = self.backup_now()
        except Exception as exc:  # OSError, sqlite3.Error …
            QtWidgets.QMessageBox.warning(None, tr("backup.title"), tr("backup.failed", error=exc))
            return
        QtWidgets.QMessageBox.information(None, tr("backup.title"), tr("backup.done", path=path))

    def _edit_hotkeys(self) -> None:
        dlg = dialogs.HotkeyDialog(self._s)
        if dlg.exec() != QtWidgets.QDialog.DialogCode.Accepted:
            return
        self._s.hotkey_toggle, self._s.hotkey_click, self._s.hotkey_anti_afk = dlg.values()
        self._save()
        result = self.apply_hotkeys()
        texts = {1: self._s.hotkey_toggle, 2: self._s.hotkey_click, 3: self._s.hotkey_anti_afk}
        failed = [texts[i] for i, ok in result.items() if not ok and texts.get(i)]
        if failed and sys.platform == "win32":
            QtWidgets.QMessageBox.warning(None, tr("hk.title"), tr("hk.failed", keys=", ".join(failed)))

    def toggle_click_through(self) -> None:
        self._set_click_through(not self._s.click_through)

    def toggle_anti_afk(self) -> None:
        self._set("anti_afk_on", not self._s.anti_afk_on)

    def _language_menu(self, menu: QtWidgets.QMenu) -> None:
        group = QtGui.QActionGroup(menu)
        entries = [("", tr("lang.auto"))] + list(i18n.LANGUAGES.items())
        for code, name in entries:
            act = menu.addAction(flag_icon(code) if code else QtGui.QIcon(), name)
            act.setCheckable(True)
            act.setChecked(self._s.language == code)
            act.setActionGroup(group)
            act.triggered.connect(lambda _c=False, c=code: self._set_language(c))

    def _set_language(self, code: str) -> None:
        self._s.language = code
        i18n.set_language(code)
        apply_qt_language()
        dialogs.close_all()
        self._changed()

    @staticmethod
    def _check(menu: QtWidgets.QMenu, text: str, checked: bool, slot: Callable[[bool], None]) -> None:
        act = menu.addAction(text)
        act.setCheckable(True)
        act.setChecked(checked)
        act.toggled.connect(slot)

    @staticmethod
    def _slider(menu: QtWidgets.QMenu, title: str, lo: int, hi: int, value: int,
                on_change: Callable[[int], None], unit: str = "%") -> QtWidgets.QWidgetAction:
        w = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(w)
        lay.setContentsMargins(24, 4, 18, 6)
        lay.setSpacing(4)
        label = QtWidgets.QLabel(f"{title}  {value} {unit}")
        slider = QtWidgets.QSlider(Qt.Orientation.Horizontal)
        slider.setRange(lo, hi)
        slider.setValue(value)
        slider.setFixedWidth(190)

        def changed(v: int) -> None:
            label.setText(f"{title}  {v} {unit}")
            on_change(v)

        slider.valueChanged.connect(changed)
        lay.addWidget(label)
        lay.addWidget(slider)
        act = QtWidgets.QWidgetAction(menu)
        act.setDefaultWidget(w)
        return act

    def _set(self, name: str, value: object) -> None:
        setattr(self._s, name, value)
        self._changed()

    def _set_bg_alpha(self, v: int) -> None:
        self._s.bg_alpha = v
        self._save()
        self.update()

    def _set_opacity(self, v: int) -> None:
        self._s.opacity = v
        self.setWindowOpacity(v / 100)
        self._save()

    def _color_menu(self, menu: QtWidgets.QMenu, prefix: str,
                    presets: tuple[tuple[str, str, str], ...]) -> None:
        """Vorlagen + freie Farbwahl für Hintergrund/Schrift (Settings <prefix>_bg / <prefix>_fg)."""
        bg_name, fg_name = f"{prefix}_bg", f"{prefix}_fg"
        current = (getattr(self._s, bg_name), getattr(self._s, fg_name))
        group = QtGui.QActionGroup(menu)
        for key, bg, fg in presets:
            act = menu.addAction(tr(key))
            act.setCheckable(True)
            act.setChecked(current == (bg, fg))
            act.setActionGroup(group)
            act.triggered.connect(lambda _c=False, b=bg, f=fg: self._set_colors(bg_name, b, fg_name, f))
        menu.addSeparator()
        menu.addAction(tr("menu.pick_bg"), lambda: self._pick_color(bg_name, tr("color.bg")))
        menu.addAction(tr("menu.pick_fg"), lambda: self._pick_color(fg_name, tr("color.fg")))

    def _set_colors(self, bg_name: str, bg: str, fg_name: str, fg: str) -> None:
        setattr(self._s, bg_name, bg)
        self._set(fg_name, fg)

    def _pick_color(self, name: str, title: str) -> None:
        current = getattr(self._s, name)
        start = QtGui.QColor(current) if current else QtGui.QColor("#ffffff" if name.endswith("_fg") else "#0f5132")
        color = QtWidgets.QColorDialog.getColor(start, None, title)
        if color.isValid():
            self._set(name, color.name())

    def _set_click_through(self, on: bool) -> None:
        self._s.click_through = on
        self._apply_flags()
        self._save()

    # --- Spiele verwalten ---------------------------------------------------

    def _select_game(self, name: str) -> None:
        self._s.game = name
        self._s.channel = ""
        self._offset = 0
        self._changed()

    def _add_game(self) -> None:
        # Unter Linux laufen Spiele als native Programme oder als .exe über Wine/Proton
        filters = f"{tr('game.filter_exe')};;{tr('game.filter_all')}"
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, tr("game.pick_exe"), "", filters)
        if not path:
            return
        exe = Path(path).name
        name, ok = QtWidgets.QInputDialog.getText(None, tr("game.add_title"), tr("game.display_name"),
                                                  text=Path(path).stem)
        name = name.strip()
        if not ok or not name:
            return
        self._s.games = [g for g in self._s.games if g.get("name") != name] + [{"name": name, "exe": exe}]
        self._s.game = name
        self._s.channel = ""
        self.games_changed.emit()
        self._changed()

    def _remove_game(self, name: str) -> None:
        answer = QtWidgets.QMessageBox.question(
            None, tr("game.remove_title"), tr("game.remove_text", name=name),
        )
        if answer != QtWidgets.QMessageBox.StandardButton.Yes:
            return
        self._s.games = [g for g in self._s.games if g.get("name") != name]
        if self._s.game == name:
            self._s.game = self._s.games[0]["name"]
            self._s.channel = ""
        self.games_changed.emit()
        self._changed()
