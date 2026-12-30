"""Leistungswerte (Server-FPS, Ping, Paketverlust, eigene FPS) aus Star Citizens lokaler Game-Telemetrie (gRPC, ab 5.0) – nur lesend.

Das Spiel bietet auf diesem PC einen Dienst an, wenn die Game-Telemetrie eingeschaltet ist. Die
Leistungswerte schickt es nur mit ``server.game.telemetry.debug.displayinfo``. Gelesen wird
ausschließlich ``TelemetryStream``; Aktionen löst SC Playtime nie aus.

Das Passwort erzeugt das Spiel und legt es im Spielerprofil ab. Es geht nur an Adressen auf
diesem PC (siehe :func:`local_target`) und wird nirgends gespeichert oder protokolliert.

Die wenigen Felder werden direkt aus dem Protobuf-Format gelesen (Antwort → game 9 → debug 5),
dafür braucht es weder Schema noch protobuf-Bibliothek.
"""

from __future__ import annotations

import re
import struct
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterator, Optional
from xml.sax.saxutils import unescape

METHOD = "/sc.game.telemetry.v1.GameTelemetryService/TelemetryStream"
RETRY_S = 5.0
STALE_S = 5.0

_CFG = re.compile(r"^\s*server\.game\.telemetry\.passphrase\s*=\s*\"?(.*?)\"?\s*$", re.IGNORECASE | re.MULTILINE)
_ATTR = re.compile(r"<Attr\b[^>]*\bname=\"GameTelemetryPassphrase\"[^>]*\bvalue=\"([^\"]*)\"")


@dataclass(frozen=True)
class Metrics:
    server_fps: Optional[float] = None
    ping_ms: Optional[float] = None
    shard: str = ""
    loss_percent: Optional[float] = None
    client_fps: Optional[float] = None


def local_target(address: str) -> str:
    """``host:port``, wenn die Adresse auf diesem PC liegt, sonst ``""``."""
    host, _, port = address.rpartition(":")
    if not port.isdigit() or not 0 < int(port) < 65536:
        return ""
    if host in ("127.0.0.1", "0.0.0.0", "localhost"):
        return f"127.0.0.1:{port}"
    return f"[::1]:{port}" if host in ("[::1]", "[::]") else ""


def read_passphrase(folder: Path) -> str:
    """Passwort des Channels: ``user.cfg`` vor dem Spielerprofil, ``""`` = keins gefunden."""
    try:
        m = _CFG.search((folder / "user.cfg").read_text(encoding="utf-8", errors="replace"))
        if m and m[1]:
            return m[1]
    except OSError:
        pass
    try:
        files = sorted((folder / "user" / "client").glob("*/Profiles/*/attributes.xml"),
                       key=lambda f: f.stat().st_mtime, reverse=True)
        for f in files:
            m = _ATTR.search(f.read_text(encoding="utf-8", errors="replace"))
            if m and m[1]:
                return unescape(m[1], {"&quot;": '"', "&apos;": "'"})
    except OSError:
        pass
    return ""


def _varint(data: bytes, i: int) -> tuple[int, int]:
    value = shift = 0
    while True:
        b = data[i]
        i += 1
        value |= (b & 0x7F) << shift
        if b < 0x80:
            return value, i
        shift += 7
        if shift > 63:
            raise ValueError("varint")


def _fields(data: bytes) -> Iterator[tuple[int, object]]:
    """(Feldnummer, Wert) einer Protobuf-Nachricht: bytes, float (32 Bit) oder int."""
    i = 0
    while i < len(data):
        tag, i = _varint(data, i)
        kind = tag & 7
        if kind == 0:
            value, i = _varint(data, i)
        elif kind == 2:
            size, i = _varint(data, i)
            value, i = data[i:i + size], i + size
        elif kind == 5:
            value, i = struct.unpack_from("<f", data, i)[0], i + 4
        elif kind == 1:
            value, i = data[i:i + 8], i + 8
        else:
            raise ValueError("wire type")
        if i > len(data):
            raise ValueError("gekürzt")
        yield tag >> 3, value


def _message(data: bytes, number: int) -> Optional[bytes]:
    return next((v for n, v in _fields(data) if n == number and isinstance(v, bytes)), None)


def parse_frame(data: bytes) -> Optional[Metrics]:
    """Leistungswerte eines Bilds; ``None``, wenn keine dabei sind oder es unlesbar ist."""
    try:
        game = _message(data, 9)
        debug = _message(game, 5) if game else None
        if debug is None:
            return None
        network, server, shard = _message(debug, 7), _message(debug, 8), _message(debug, 10)

        def number(block: Optional[bytes], field: int = 1) -> Optional[float]:
            return next((v for n, v in _fields(block or b"") if n == field and isinstance(v, float)), None)

        # 0 schickt Protobuf nicht mit: Netzwerkwerte ohne Verlust heißen 0 %
        loss = None if network is None else number(network, 2) or 0.0
        return Metrics(number(server), number(network), (shard or b"").decode("utf-8", "replace")[:120],
                       loss, number(debug))
    except (ValueError, IndexError, struct.error):
        return None


class Telemetry:
    """Hält im Hintergrund die Verbindung, solange ein Ziel gesetzt ist, und verbindet selbst neu."""

    def __init__(self) -> None:
        self._target: Optional[tuple[str, Path]] = None
        self._stop: Optional[threading.Event] = None
        self._call = None
        self._lock = threading.Lock()
        self._latest: Optional[tuple[float, Metrics]] = None

    def set_target(self, address: str, folder: Optional[Path]) -> None:
        """Adresse aus dem Game.log; leer oder nicht auf diesem PC = trennen."""
        target = local_target(address) if address else ""
        new = (target, folder) if target and folder is not None else None
        if new == self._target:
            return
        self.stop()
        self._target = new
        if new is not None:
            self._stop = threading.Event()
            threading.Thread(target=self._run, args=(*new, self._stop), name="sc-telemetry", daemon=True).start()

    def stop(self) -> None:
        with self._lock:
            if self._stop is not None:
                self._stop.set()
            if self._call is not None:
                self._call.cancel()
            self._stop = self._call = self._target = self._latest = None

    def metrics(self) -> Optional[Metrics]:
        latest = self._latest
        return latest[1] if latest is not None and time.monotonic() - latest[0] < STALE_S else None

    def _run(self, target: str, folder: Path, stop: threading.Event) -> None:
        try:
            import grpc
        except ImportError:  # ohne grpcio bleibt es bei Shard und Region aus dem Log
            return
        while not stop.is_set():
            passphrase = read_passphrase(folder)
            metadata = (("authorization", f"Bearer {passphrase}"),) if passphrase else None
            # kein Proxy: das Passwort verlässt den PC nicht
            channel = grpc.insecure_channel(target, options=(("grpc.enable_http_proxy", 0),))
            try:
                call = channel.unary_stream(METHOD, request_serializer=bytes, response_deserializer=bytes)(
                    b"", metadata=metadata)
                with self._lock:
                    if stop.is_set():
                        call.cancel()
                        return
                    self._call = call
                for frame in call:
                    m = parse_frame(frame)
                    with self._lock:
                        if stop.is_set():
                            return
                        if m is not None:
                            self._latest = (time.monotonic(), m)
            except (grpc.RpcError, ValueError):
                pass  # Spiel beendet, Passwort neu erzeugt …: gleich noch einmal
            finally:
                channel.close()
            stop.wait(RETRY_S)
