"""Console série de la carte : lecture continue, reset, marqueurs ZCE_PROV.

Un seul propriétaire du port : la console le ferme le temps d'un flash
(``released()``) puis le rouvre, ce qu'un opérateur ne peut pas faire avec
``idf.py monitor`` ouvert. Toutes les lignes sont horodatées et archivées.

Synchronisation : on prend un repère (``mark()``) avant l'action, puis on
attend une ligne ou un marqueur après ce repère. Jamais de sleep fixe.

Le reset passe par RTS (EN) avec DTR relâché (GPIO0 haut, démarrage
normal), comme le moniteur d'ESP-IDF sur un pont USB-UART.
"""

from __future__ import annotations

import contextlib
import datetime as _dt
import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

import serial

from production_bench.domain.prov_markers import Marker, parse_line


class ConsoleTimeout(AssertionError):
    """Motif attendu absent dans le délai : le message cite la fin de console."""


@dataclass(frozen=True)
class Line:
    index: int
    t: float            # time.monotonic()
    text: str
    marker: Marker | None


class BoardConsole:
    def __init__(self, port: str, baudrate: int, log_path: Path) -> None:
        self.port = port
        self.baudrate = baudrate
        self.log_path = log_path
        self._lines: list[Line] = []
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._ser: serial.Serial | None = None
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._log = None

    # -- cycle de vie ---------------------------------------------------------

    def open(self) -> None:
        if self._ser is not None:
            return
        self.log_path.parent.mkdir(parents=True, exist_ok=True)
        if self._log is None:
            self._log = self.log_path.open("a", encoding="utf-8")
        ser = serial.Serial()
        ser.port, ser.baudrate, ser.timeout = self.port, self.baudrate, 0.2
        ser.dtr = False      # GPIO0 haut : jamais en mode téléchargement à l'ouverture
        ser.rts = False      # EN relâché
        ser.open()
        self._ser = ser
        self._stop.clear()
        self._thread = threading.Thread(target=self._reader, name="board-console", daemon=True)
        self._thread.start()

    def close(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
            self._thread = None
        if self._ser is not None:
            with contextlib.suppress(Exception):
                self._ser.close()
            self._ser = None

    def shutdown(self) -> None:
        self.close()
        if self._log is not None:
            self._log.close()
            self._log = None

    @contextlib.contextmanager
    def released(self):
        """Libère le port (flash esptool) puis le reprend."""
        self.close()
        try:
            yield
        finally:
            self.open()

    def _reader(self) -> None:
        buf = b""
        while not self._stop.is_set():
            try:
                # Ce qui est déjà reçu, sinon un octet (bloquant, timeout 0,2 s) :
                # read(512) retenait une ligne jusqu'à 200 ms, plus que la fenêtre
                # de scellement visée par la ligne 9c (~130 ms).
                chunk = self._ser.read(self._ser.in_waiting or 1)
            except serial.SerialException:
                break
            if not chunk:
                continue
            buf += chunk
            *complete, buf = buf.split(b"\n")
            for raw in complete:
                self._append(raw.decode("utf-8", errors="replace").rstrip("\r"))

    def _append(self, text: str) -> None:
        with self._cond:
            line = Line(len(self._lines), time.monotonic(), text, parse_line(text))
            self._lines.append(line)
            self._cond.notify_all()
        if self._log is not None:
            stamp = _dt.datetime.now().strftime("%H:%M:%S.%f")[:-3]
            self._log.write(f"{stamp} {text}\n")
            self._log.flush()

    # -- actions ----------------------------------------------------------------

    def note(self, text: str) -> None:
        """Ligne de commentaire du banc dans l'archive (séparateur de ligne de matrice)."""
        if self._log is not None:
            self._log.write(f"---- {text}\n")
            self._log.flush()

    def reset(self) -> int:
        """Reset matériel (EN) ; renvoie le repère du nouveau boot."""
        assert self._ser is not None, "console fermée"
        mark = self.mark()
        self._ser.dtr = False
        self._set_rts(True)
        time.sleep(0.1)
        self._set_rts(False)
        return mark

    def hold_reset(self, seconds: float) -> int:
        """Carte maintenue en reset (EN bas) pendant ``seconds``, l'équivalent
        d'une carte éteinte ; renvoie le repère du boot qui suit."""
        assert self._ser is not None, "console fermée"
        self._ser.dtr = False
        self._set_rts(True)
        time.sleep(seconds)
        mark = self.mark()
        self._set_rts(False)
        return mark

    def _set_rts(self, level: bool) -> None:
        """Change RTS (EN) et réécrit DTR : sous Windows, usbser.sys (adaptateurs
        USB CDC comme l'ESP-Prog-2) n'envoie l'état des lignes qu'à l'écriture de
        DTR. Sans cela, un changement de RTS seul ne quitte pas le PC et la
        carte reste dans son état précédent (constaté le 2026-12-07 avec
        production_bench). Sans effet sur les ponts FTDI/CP210x."""
        self._ser.rts = level
        self._ser.dtr = self._ser.dtr

    # -- lecture ----------------------------------------------------------------

    def mark(self) -> int:
        with self._lock:
            return len(self._lines)

    def lines(self, since: int = 0) -> list[Line]:
        with self._lock:
            return self._lines[since:]

    def markers(self, since: int = 0) -> list[Marker]:
        return [ln.marker for ln in self.lines(since) if ln.marker is not None]

    def tail(self, since: int = 0, n: int = 25) -> str:
        return "\n".join(ln.text for ln in self.lines(since)[-n:])

    def wait(self, predicate: Callable[[Line], bool], timeout: float, since: int,
             what: str) -> Line:
        deadline = time.monotonic() + timeout
        seen = since
        with self._cond:
            while True:
                for ln in self._lines[seen:]:
                    if predicate(ln):
                        return ln
                seen = len(self._lines)
                left = deadline - time.monotonic()
                if left <= 0:
                    break
                self._cond.wait(min(left, 0.5))
        raise ConsoleTimeout(f"{what} absent après {timeout:.0f} s. Fin de console :\n"
                             f"{self.tail(since)}")

    def wait_text(self, pattern: str, timeout: float, since: int) -> Line:
        rx = re.compile(pattern)
        return self.wait(lambda ln: rx.search(ln.text) is not None, timeout, since, f"/{pattern}/")

    def wait_marker(self, step: str, event: str | tuple[str, ...], timeout: float, since: int,
                    **detail: str) -> Marker:
        events = (event,) if isinstance(event, str) else event

        def match(ln: Line) -> bool:
            m = ln.marker
            return (m is not None and m.step == step and m.event in events
                    and all(m.detail.get(k) == v for k, v in detail.items()))

        want = f"ZCE_PROV|{step}|{'/'.join(events)}" + "".join(f";{k}={v}" for k, v in detail.items())
        return self.wait(match, timeout, since, want).marker

    def wait_outcome(self, step: str, timeout: float, since: int) -> Marker:
        """Premier OK ou FAIL de l'étape (ou un FAIL plus tôt, qui arrête tout)."""
        def match(ln: Line) -> bool:
            m = ln.marker
            return m is not None and ((m.step == step and m.event in ("OK", "FAIL"))
                                      or m.event == "FAIL")
        return self.wait(match, timeout, since, f"ZCE_PROV|{step}|OK/FAIL").marker
