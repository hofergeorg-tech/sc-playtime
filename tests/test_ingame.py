"""Spielzeit erst im Spiel (Game.log) und Server-Zeile (Shard, Telemetrie)."""

import os
import struct
import sys
import tempfile
import time
import unittest
from concurrent import futures
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from sc_playtime import gamelog, telemetry, trim  # noqa: E402
from sc_playtime.store import SessionRow, Store  # noqa: E402
from sc_playtime.tracker import Game, Tracker  # noqa: E402

T0 = 1_798_000_000.0
SC = "Star Citizen"


def stamp(at: float) -> str:
    return datetime.fromtimestamp(T0 + at, timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")


# Echte Zeilen aus Star-Citizen-Logs (gekürzt)
def menu(at: float) -> str:
    return f'<{stamp(at)}> [CSessionManager::RequestFrontEnd] Started - RequestFrontEndReason="OnLobbyPostGameUnload"!\r\n'


def join(at: float, shard: str = "pub_euw1b_13459838_110") -> str:
    return (f"<{stamp(at)}> [Notice] <Join PU> address[34.76.55.233] port[64301] shard[{shard}] "
            "locationId[1407379178586113] [Team_GameServices][GIM][Matchmaking]\r\n")


def ingame(at: float, rules: str = "SC_Default") -> str:
    return (f'<{stamp(at)}> [Notice] <Context Establisher Done> establisher="CReplicationModel" runningTime=77.2 '
            f'map="megamap" gamerules="{rules}" sessionId="d329ea6f" [Team_Network][Loading]\r\n')


class Rig:
    """Tracker mit Attrappe des Spiels und echtem Log auf der Platte."""

    def __init__(self, folder: Path, **kw) -> None:
        self.folder, self.pid, self.idle = folder, 1, 0.0
        self.path = folder / "Game.log"
        self.path.write_bytes(b"")
        self.db = folder / "p.db"
        self.kw = kw
        self.restart()

    def restart(self) -> None:
        self.store = Store(self.db)
        self.tracker = Tracker(
            self.store, [Game(SC, "StarCitizen.exe")], find=lambda _e: {"starcitizen.exe": self.pid} if self.pid else {},
            start_time=lambda _p: T0, image_path=lambda _p: r"C:\SC\LIVE\Bin64\StarCitizen.exe",
            version=lambda _p: "5.0", idle=lambda: self.idle, game_dir=lambda _p: self.folder,
            ending=lambda *_a: "quit", **self.kw)

    def log(self, *lines: str) -> None:
        with self.path.open("ab") as f:
            f.write("".join(lines).encode())

    def at(self, *seconds: float) -> None:
        for s in seconds:
            self.tracker.poll(T0 + s)

    def spans(self) -> list[tuple[float, float]]:
        return [(round(r.start - T0), round(r.end - T0)) for r in self.tracker.rows()]


class InGameTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.rigs: list[Rig] = []

    def tearDown(self) -> None:
        for r in self.rigs:
            r.store.close()
        self._tmp.cleanup()

    def rig(self, **kw) -> Rig:
        r = Rig(Path(self._tmp.name), **kw)
        self.rigs.append(r)
        return r

    def test_only_time_in_game_counts(self) -> None:
        r = self.rig()
        r.at(2)
        self.assertEqual((r.spans(), r.tracker.running(), r.tracker.menu_state(SC)), ([], [SC], "menu"))
        r.log(menu(30))
        r.at(40)
        r.log(join(100))
        r.at(102)
        self.assertEqual((r.spans(), r.tracker.menu_state(SC)), ([], "loading"))
        r.log(ingame(160))
        r.at(162, 1000)
        self.assertEqual((r.spans(), r.tracker.menu_state(SC)), ([(160, 1000)], ""))
        r.log(menu(1001))
        r.at(1003, 1500)
        self.assertEqual(r.spans(), [(160, 1001)])
        self.assertEqual(round(r.tracker.current_duration(SC)), 841)  # die Uhr steht
        r.log(join(1510), ingame(1600))
        r.at(1602, 1700)
        self.assertEqual(r.spans(), [(160, 1001), (1600, 1700)])
        live = r.tracker.live_span(SC)
        self.assertAlmostEqual(r.tracker.current_duration(SC), 841 + time.time() - live[0], delta=2)
        r.pid = 0
        r.at(1702)
        self.assertEqual([x.reason for x in r.tracker.rows()], ["", "quit"])
        self.assertEqual(r.tracker.running(), [])

    def test_quit_from_menu_marks_the_last_session(self) -> None:
        r = self.rig()
        r.log(menu(5), ingame(60))
        r.at(62, 500)
        r.log(menu(600))
        r.at(602, 900)
        r.pid = 0
        r.at(902)
        self.assertEqual((r.spans(), r.tracker.rows()[0].reason), ([(60, 600)], "quit"))

    def test_menu_only_leaves_no_session(self) -> None:
        r = self.rig()
        r.log(menu(5))
        r.at(6, 4000)
        r.pid = 0
        r.at(4002)
        self.assertEqual(r.spans(), [])

    def test_arena_commander_counts(self) -> None:
        r = self.rig()
        r.log(menu(5), ingame(60, "SC_Frontend"), ingame(90, "EA_FPSGunGame"))
        r.at(100)
        self.assertEqual(r.spans(), [(90, 100)])

    def test_unknown_log_counts_from_program_start(self) -> None:
        r = self.rig()
        r.log("<2030-01-01T00:00:00.000Z> ganz anderes Format\r\n")
        r.at(10)
        self.assertEqual(r.spans(), [])
        r.at(gamelog.GRACE_S + 1)
        self.assertEqual(r.spans(), [(0, gamelog.GRACE_S + 1)])

    def test_overlay_restart_continues_the_session(self) -> None:
        r = self.rig()
        r.log(menu(5), ingame(60))
        r.at(62, 500)
        r.log(menu(600))
        r.at(602)
        r.log(ingame(700))
        r.at(702, 800)
        r.tracker.flush = lambda: None
        r.store.touch(r.tracker.rows()[-1].id, T0 + 800)
        r.store.close()
        r.restart()
        r.at(850)
        self.assertEqual(r.spans(), [(60, 600), (700, 850)])

    def test_session_from_older_version_is_not_counted_twice(self) -> None:
        r = self.rig()
        r.store.open(SC, "LIVE", T0, T0 + 400, "5.0")  # 1.6 zählte ab Programmstart
        r.store.close()
        r.restart()
        r.log(menu(5), ingame(60))
        r.at(410)
        self.assertEqual(r.spans(), [(0, 410)])

    def test_option_counts_menu_too_and_can_be_switched(self) -> None:
        r = self.rig(count_menu=True)
        r.log(menu(5))
        r.at(10, 100)
        self.assertEqual(r.spans(), [(0, 100)])
        r.tracker.count_menu = False
        r.at(102)
        self.assertEqual(r.spans(), [(0, 5)])
        r.tracker.count_menu = True
        r.at(200, 300)
        self.assertEqual(r.spans(), [(0, 5), (200, 300)])

    def test_afk_in_game_and_then_menu(self) -> None:
        r = self.rig(afk_s=300)
        r.log(menu(5), ingame(60))
        r.at(62, 500)
        r.idle = 300
        r.at(800)
        self.assertEqual((r.spans(), r.tracker.is_afk(SC)), ([(60, 500)], True))
        r.log(menu(900))
        r.at(902)
        self.assertEqual((r.tracker.is_afk(SC), r.tracker.menu_state(SC)), (False, "menu"))
        r.log(ingame(1000))
        r.idle = 0
        r.at(1002, 1100)
        self.assertEqual(r.spans(), [(60, 500), (1000, 1100)])

    def test_other_games_are_untouched(self) -> None:
        store = Store(Path(self._tmp.name) / "o.db")
        t = Tracker(store, [Game("Elite", "e.exe")], find=lambda _e: {"e.exe": 1}, start_time=lambda _p: T0,
                    image_path=lambda _p: r"C:\Elite\e.exe", version=lambda _p: "")
        t.poll(T0 + 50)
        self.assertEqual([(r.start, r.end) for r in t.rows()], [(T0, T0 + 50)])
        self.assertIsNone(t.log("Elite"))
        store.close()


class GameLogTest(unittest.TestCase):
    def test_reads_only_new_and_complete_lines(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Game.log"
            log = gamelog.GameLog(Path(d), None)
            log.update()  # noch kein Log da
            line = join(10)
            path.write_bytes(line[:60].encode())
            log.update()
            self.assertIsNone(log.phase)
            path.write_bytes(line.encode())
            log.update()
            self.assertEqual((log.phase, log.shard),
                             (gamelog.Phase("loading", T0 + 10), "pub_euw1b_13459838_110"))
            path.write_bytes(menu(1).encode())  # kürzer: neues Log
            log.update()
            self.assertEqual((log.phase, log.shard), (gamelog.Phase("menu", T0 + 1), ""))

    def test_log_of_the_previous_start_is_ignored(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Game.log"
            path.write_text(ingame(0))
            os.utime(path, (T0, T0))
            log = gamelog.GameLog(Path(d), T0 + 100)
            log.update()
            self.assertEqual(log.current(T0 + 110), gamelog.Phase("menu", T0 + 100))

    def test_telemetry_address_and_chat_text(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "Game.log"
            on = f"<{stamp(1)}> [Notice] <GameTelemetry> Local services server is running on 127.0.0.1:2942 [X]\r\n"
            # dieselben Wörter mitten in einer anderen Zeile zählen nicht
            fake = f"<{stamp(2)}> [Notice] <Chat> irgendwer schrieb: Loading screen for Nyx : x closed\r\n"
            path.write_text(on + fake)
            log = gamelog.GameLog(Path(d), None)
            log.update()
            self.assertEqual((log.address, log.phase), ("127.0.0.1:2942", None))
            path.write_text(on + fake + f"<{stamp(3)}> Local services server stopped\r\n")
            log.update()
            self.assertEqual(log.address, "")
            with path.open("a") as f:
                f.write(f"<{stamp(4)}>    [sc.game.telemetry.v1.GameTelemetryService]: 127.0.0.1:2943 [Insecure]\r\n")
            log.update()
            self.assertEqual(log.address, "127.0.0.1:2943")

    def test_short_shard(self) -> None:
        for long, short in (("pub_euw1b_13459838_110", "EU 110"), ("ptu_use1b_1_020", "US 020"),
                            ("pub_apse2a_1_030", "AUS 030"), ("pub_ape1a_1_030", "ASIA 030"), ("neu", "neu")):
            self.assertEqual(gamelog.short_shard(long), short)


class TrimTest(unittest.TestCase):
    """Menüzeit nachträglich aus alten Sessions entfernen."""

    def test_old_sessions_are_cut_to_time_in_game(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            live = Path(d) / "LIVE"
            (live / "logbackups").mkdir(parents=True)

            def backup(name: str, text: str, ended: float) -> None:
                f = live / "logbackups" / name
                f.write_bytes(text.encode())
                os.utime(f, (T0 + ended,) * 2)

            backup("a.log", menu(30) + join(60) + ingame(100) + menu(1000) + ingame(1500) + menu(2000), 2100)
            backup("b.log", menu(5030), 6000)  # nur Menü
            backup("c.log", "<2030-01-01T00:00:00.000Z> unlesbar\r\n", 8000)
            store = Store(Path(d) / "p.db")
            old = [("LIVE", 0, 2100, "crash"), ("LIVE", 5000, 6000, "quit"), ("LIVE", 7000, 8000, ""),
                   ("LIVE", 90000, 91000, ""), ("PTU", 0, 2100, "")]
            store.insert([SessionRow(0, SC, c, T0 + s, T0 + e, "5.0", r) for c, s, e, r in old])
            tracker = Tracker(store, [])
            plan = trim.plan(tracker.rows(), [live])
            self.assertEqual((len(plan.changes), round(plan.removed), plan.unknown), (2, 700 + 1000, 2))
            tracker.replace_sessions(plan.changes)
            self.assertEqual([(r.channel, round(r.start - T0), round(r.end - T0), r.reason) for r in tracker.rows()],
                             [("PTU", 0, 2100, ""), ("LIVE", 100, 1000, ""), ("LIVE", 1500, 2000, "crash"),
                              ("LIVE", 7000, 8000, ""), ("LIVE", 90000, 91000, "")])
            self.assertEqual(trim.plan(tracker.rows(), [live]).changes, [])  # zweites Mal: nichts zu tun
            store.close()

    def test_menu_entry_asks_backs_up_and_applies(self) -> None:
        from PySide6 import QtWidgets

        from sc_playtime.settings import Settings
        from sc_playtime.ui import Overlay

        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        with tempfile.TemporaryDirectory() as d:
            live = Path(d) / "LIVE"
            (live / "logbackups").mkdir(parents=True)
            f = live / "logbackups" / "a.log"
            f.write_bytes((menu(30) + ingame(100)).encode())
            os.utime(f, (T0 + 500,) * 2)
            store = Store(Path(d) / "p.db")
            store.insert([SessionRow(0, SC, "LIVE", T0, T0 + 500)])
            overlay = Overlay(Tracker(store, []), Settings(), lambda: None)
            overlay.log_dirs = lambda: [live]
            backups = []
            overlay.backup_now = lambda: backups.append(1)
            box = QtWidgets.QMessageBox
            answers = [box.StandardButton.No, box.StandardButton.Yes]
            with mock.patch.object(box, "question", side_effect=answers), mock.patch.object(box, "information"):
                overlay._trim()
                self.assertEqual((store.all()[0].start, backups), (T0, []))
                overlay._trim()
            self.assertEqual((store.all()[0].start, backups), (T0 + 100, [1]))
            overlay.deleteLater()
            store.close()


def _field(number: int, data) -> bytes:
    if isinstance(data, float):
        return bytes([number << 3 | 5]) + struct.pack("<f", data)
    return bytes([number << 3 | 2, len(data)]) + data


def frame(fps: float, ping: float, loss: float = 0.0) -> bytes:
    network = _field(1, ping) + (_field(2, loss) if loss else b"")
    debug = _field(1, 33.0) + _field(7, network) + _field(8, _field(1, fps)) + _field(10, b"pub_euw1b_1_110")
    return _field(1, b"\x08\x05") + _field(9, b"\x08\x03" + _field(5, debug))


class TelemetryTest(unittest.TestCase):
    def test_frame(self) -> None:
        self.assertEqual(telemetry.parse_frame(frame(21.0, 34.0)), telemetry.Metrics(21.0, 34.0, "pub_euw1b_1_110", 0.0, 33.0))
        self.assertEqual(telemetry.parse_frame(frame(21.0, 34.0, 2.5)).loss_percent, 2.5)
        no_network = _field(9, _field(5, _field(1, 33.0)))
        self.assertEqual(telemetry.parse_frame(no_network), telemetry.Metrics(client_fps=33.0))
        for bad in (b"", b"\x4a\xff", b"\xff" * 20, _field(9, b"\x08\x03"), frame(1.0, 1.0)[:-3]):
            self.assertIsNone(telemetry.parse_frame(bad))

    def test_password_only_goes_to_this_pc(self) -> None:
        self.assertEqual(telemetry.local_target("127.0.0.1:2942"), "127.0.0.1:2942")
        self.assertEqual(telemetry.local_target("0.0.0.0:2942"), "127.0.0.1:2942")
        self.assertEqual(telemetry.local_target("[::1]:2942"), "[::1]:2942")
        for foreign in ("192.168.1.5:2942", "example.org:2942", "127.0.0.1.example.org:1", "127.0.0.1", "127.0.0.1:0"):
            self.assertEqual(telemetry.local_target(foreign), "", foreign)

    def test_passphrase_sources(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            folder = Path(d)
            self.assertEqual(telemetry.read_passphrase(folder), "")
            profile = folder / "user" / "client" / "0" / "Profiles" / "default"
            profile.mkdir(parents=True)
            (profile / "attributes.xml").write_text('<Attr name="GameTelemetryPassphrase" value="a&amp;b"/>')
            self.assertEqual(telemetry.read_passphrase(folder), "a&b")
            (folder / "user.cfg").write_text("server.game.telemetry.passphrase = eigenes\n")
            self.assertEqual(telemetry.read_passphrase(folder), "eigenes")

    def test_stream_with_password(self) -> None:
        import grpc

        seen = []

        def stream(_request, context):
            seen.append(dict(context.invocation_metadata()).get("authorization"))
            while context.is_active():
                yield frame(21.0, 34.0)
                time.sleep(0.02)

        handler = grpc.unary_stream_rpc_method_handler(stream, request_deserializer=bytes, response_serializer=bytes)
        service, method = telemetry.METHOD.strip("/").split("/")
        server = grpc.server(futures.ThreadPoolExecutor(2))
        server.add_generic_rpc_handlers((grpc.method_handlers_generic_handler(service, {method: handler}),))
        port = server.add_insecure_port("127.0.0.1:0")
        server.start()
        client = telemetry.Telemetry()
        try:
            with tempfile.TemporaryDirectory() as d:
                (Path(d) / "user.cfg").write_text("server.game.telemetry.passphrase = geheim\n")
                client.set_target(f"127.0.0.1:{port}", Path(d))
                end = time.monotonic() + 10
                while client.metrics() is None and time.monotonic() < end:
                    time.sleep(0.02)
                self.assertEqual(client.metrics(), telemetry.Metrics(21.0, 34.0, "pub_euw1b_1_110", 0.0, 33.0))
                self.assertEqual(seen, ["Bearer geheim"])
                client.set_target("", None)
                self.assertIsNone(client.metrics())
        finally:
            client.stop()
            server.stop(None)


class ServerLineTest(unittest.TestCase):
    def test_line_is_optional_and_draws_in_every_state(self) -> None:
        from PySide6 import QtGui, QtWidgets

        from sc_playtime.settings import Settings
        from sc_playtime.ui import H_COMPACT, H_SERVER, Overlay

        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        with tempfile.TemporaryDirectory() as d:
            r = Rig(Path(d))
            r.log(menu(5))
            r.at(10)
            s = Settings()
            overlay = Overlay(r.tracker, s, lambda: None)
            self.assertEqual(overlay.height(), H_COMPACT)
            s.server_hud = True
            client = telemetry.Telemetry()
            overlay.telemetry = client
            image = QtGui.QImage(400, 600, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
            for lines, values in (((), None), ((join(20),), None), ((ingame(60),), None),
                                  ((), telemetry.Metrics(21.0, 34.0)), ((), telemetry.Metrics(5.0, 300.0))):
                r.log(*lines)
                r.at(70)
                client._latest = (time.monotonic(), values) if values else None
                overlay.refresh()
                overlay.render(image)
                self.assertEqual(overlay.height(), H_COMPACT + H_SERVER)
            self.assertEqual(overlay._shard, "pub_euw1b_13459838_110")
            overlay.deleteLater()
            r.store.close()

    def test_tiles(self) -> None:
        from PySide6 import QtGui, QtWidgets

        from sc_playtime.settings import Settings
        from sc_playtime.ui import H_COMPACT, H_SERVER, H_SERVER_TILES, Overlay

        QtWidgets.QApplication.instance() or QtWidgets.QApplication([])
        line, tiles = H_COMPACT + H_SERVER, H_COMPACT + H_SERVER + H_SERVER_TILES
        with tempfile.TemporaryDirectory() as d:
            r = Rig(Path(d))
            r.log(menu(5))
            r.at(10)
            s = Settings()
            overlay = Overlay(r.tracker, s, lambda: None)
            overlay._set_server(True, True)
            client = overlay.telemetry = telemetry.Telemetry()
            client.set_target = lambda *_: None  # nichts verbinden
            image = QtGui.QImage(400, 600, QtGui.QImage.Format.Format_ARGB32_Premultiplied)
            address = f"<{stamp(65)}> [Notice] <GameTelemetry> Local services server is running on 127.0.0.1:2942 [X]\r\n"
            full = telemetry.Metrics(5.0, 300.0, "", 2.5, 33.0)
            # Menü, Laden und im Spiel ohne Telemetrie: nur die Zeile
            for lines, values, height in (((), None, line), ((join(20),), None, line), ((ingame(60),), None, line),
                                          ((address,), None, tiles), ((), full, tiles)):
                r.log(*lines)
                r.at(70)
                client._latest = (time.monotonic(), values) if values else None
                overlay.refresh()
                overlay.render(image)
                self.assertEqual(overlay.height(), height)
            self.assertEqual(overlay._shard_since, T0 + 60)
            root = QtWidgets.QMenu()
            overlay._server_menu(root)
            self.assertEqual([a.isChecked() for a in root.actions()], [False, False, True])
            root.actions()[1].trigger()
            self.assertEqual((s.server_hud, s.server_tiles, overlay.height()), (True, False, line))
            root.actions()[0].trigger()
            self.assertEqual((s.server_hud, overlay.height()), (False, H_COMPACT))
            overlay.deleteLater()
            r.store.close()


if __name__ == "__main__":
    unittest.main()
