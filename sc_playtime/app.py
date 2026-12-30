"""Einstiegspunkt: Tracker, Overlay und Tray-Icon verdrahten."""

from __future__ import annotations

import os
import sqlite3
import sys
from datetime import date
from pathlib import Path

from PySide6 import QtCore, QtGui, QtWidgets

from . import __version__, antiafk, backup, docs, endings, i18n
from .antiafk import AntiAfk
from .hotkeys import Hotkeys
from .settings import Settings, data_dir
from .store import Store
from .telemetry import Telemetry
from .tracker import Tracker
from .ui import MENU_QSS, Overlay, TopmostPopups, app_icon, apply_qt_language
from .update_ui import UpdateManager
from .updater import is_newer

POLL_MS = 2000
BACKUP_CHECK_MS = 3600 * 1000  # stündlich prüfen, ob für heute schon gesichert wurde
HOTKEY_TOGGLE, HOTKEY_CLICK, HOTKEY_ANTI_AFK = 1, 2, 3


class _HotkeyBridge(QtCore.QObject):
    """Bringt Tastenkürzel aus dem Hotkey-Thread in den GUI-Thread."""

    fired = QtCore.Signal(int)


def main() -> int:
    if sys.platform.startswith("linux"):
        # Unter Wayland darf ein Fenster weder seine Position bestimmen noch
        # "immer oben" bleiben → über XWayland (xcb) laufen, sonst Wayland.
        os.environ.setdefault("QT_QPA_PLATFORM", "xcb;wayland")
    QtGui.QGuiApplication.setHighDpiScaleFactorRoundingPolicy(
        QtCore.Qt.HighDpiScaleFactorRoundingPolicy.PassThrough
    )
    app = QtWidgets.QApplication(sys.argv)
    app.setQuitOnLastWindowClosed(False)
    app.setApplicationName("SC Playtime")
    app.setStyleSheet(MENU_QSS)
    topmost = TopmostPopups(app)
    app.installEventFilter(topmost)

    folder = data_dir()
    # Autostart + manueller Start dürfen nicht doppelt zählen
    lock = QtCore.QLockFile(str(folder / "instance.lock"))
    if not lock.tryLock(100):
        return 0

    settings_path = folder / "settings.json"
    settings = Settings.load(settings_path)
    i18n.set_language(settings.language)
    apply_qt_language()
    store = Store(folder / "playtime.db")

    def remember_dir(path: Path) -> None:
        if str(path) not in settings.game_dirs:
            settings.game_dirs.append(str(path))
            settings.save(settings_path)

    anti_afk = AntiAfk(settings, lambda: [g.exe for g in settings.game_list()])
    # eigene Anti-AFK-Eingaben zählen nicht als Aktivität
    tracker = Tracker(store, settings.game_list(), idle=anti_afk.idle_seconds,
                      afk_s=settings.afk_minutes * 60.0, on_dir=remember_dir, count_menu=settings.count_menu)
    def log_dirs() -> list[Path]:
        return list({d.resolve() for d in [Path(d) for d in settings.game_dirs] + endings.default_dirs()})

    # Ältere Sessions ohne Ende-Angabe (Absturz/Server/beendet) aus Star Citizens gesicherten Logs nachtragen
    try:
        tracker.set_reasons(endings.backfill(tracker.rows(), log_dirs()))
    except (OSError, sqlite3.Error):
        pass
    tracker.poll()

    overlay = Overlay(tracker, settings, lambda: settings.save(settings_path))
    overlay.anti_afk = anti_afk
    telemetry = Telemetry()
    overlay.telemetry = telemetry
    overlay.log_dirs = log_dirs
    overlay.games_changed.connect(lambda: tracker.set_games(settings.game_list()))

    backups = backup.backup_dir(folder)
    overlay.backup_now = lambda: backup.run(store, backups, date.today(), force=True)

    def merge_rows(rows: list) -> None:
        store.insert(rows)
        tracker.reload()

    overlay.merge_rows = merge_rows

    def daily_backup() -> None:
        if settings.auto_backup:
            try:
                backup.run(store, backups, date.today())
            except (OSError, sqlite3.Error):
                pass  # nächster Versuch in einer Stunde

    daily_backup()
    backup_timer = QtCore.QTimer(interval=BACKUP_CHECK_MS, timeout=daily_backup)
    backup_timer.start()

    bridge = _HotkeyBridge()
    actions = {HOTKEY_TOGGLE: overlay.toggle_hidden, HOTKEY_CLICK: overlay.toggle_click_through,
               HOTKEY_ANTI_AFK: overlay.toggle_anti_afk}
    bridge.fired.connect(lambda hid: actions[hid]() if hid in actions else None)
    hotkeys = Hotkeys(bridge.fired.emit)
    overlay.apply_hotkeys = lambda: hotkeys.set({HOTKEY_TOGGLE: settings.hotkey_toggle,
                                                 HOTKEY_CLICK: settings.hotkey_click,
                                                 HOTKEY_ANTI_AFK: settings.hotkey_anti_afk})
    overlay.apply_hotkeys()

    tray = QtWidgets.QSystemTrayIcon(app_icon(), app)
    tray_menu = QtWidgets.QMenu()

    def rebuild_tray_menu() -> None:
        tray_menu.clear()
        overlay.populate_menu(tray_menu, tray=True)

    tray_menu.aboutToShow.connect(rebuild_tray_menu)
    rebuild_tray_menu()
    tray.setContextMenu(tray_menu)
    tray.activated.connect(
        lambda reason: overlay.toggle_hidden()
        if reason == QtWidgets.QSystemTrayIcon.ActivationReason.Trigger
        else None
    )
    overlay.on_status = tray.setToolTip
    tray.show()

    updates = UpdateManager(
        settings, lambda: settings.save(settings_path),
        lambda title, text: tray.showMessage(title, text, app_icon(), 15000), app,
    )
    overlay.updates = updates
    tray.messageClicked.connect(updates.install)

    # nach einem Update einmal zeigen, was neu ist (nicht beim allerersten Start)
    if settings.seen_version != __version__:
        if settings.seen_version and is_newer(__version__, settings.seen_version):
            QtCore.QTimer.singleShot(1500, docs.show_changelog)
        settings.seen_version = __version__
        settings.save(settings_path)

    def poll() -> None:
        tracker.poll()

    timer = QtCore.QTimer(interval=POLL_MS, timeout=poll)
    timer.start()

    def anti_afk_poll() -> None:
        if anti_afk.active and tracker.running():
            anti_afk.poll()

    # eigener, schnellerer Takt: die Taste soll auch alle 5 s gedrückt werden können
    anti_afk_timer = QtCore.QTimer(interval=antiafk.POLL_MS, timeout=anti_afk_poll)
    anti_afk_timer.start()

    def shutdown() -> None:
        hotkeys.stop()
        telemetry.stop()
        tracker.flush()
        store.close()
        lock.unlock()

    app.aboutToQuit.connect(shutdown)
    overlay.refresh()
    return app.exec()
