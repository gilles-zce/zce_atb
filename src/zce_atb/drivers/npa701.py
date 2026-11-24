"""Analyseur de puissance Rohde & Schwarz NPA701 — pilote SCPI (phase 2).

Rôle sur le banc (WATTELGO-ATB-SPEC-1.1 §2.2) : référence métrologique
indépendante, câblée entre la prise et la charge (tension aux bornes de
sortie de la prise, courant en série avec la charge). Les tests comparent la
télémétrie du DUT à ses lectures dans les tolérances de la configuration.

Liaison validée le 2026-11-19 : USB en mode VCP (CDC), vu par pyvisa-py
comme ``ASRLn::INSTR`` ; pas besoin de VISA éditeur. Syntaxe d'après le
manuel utilisateur NPA (dépôt de la spec, doc/instruments/, chap. 13) et
confrontée à l'instrument (firmware 01.002) :
``CHANnel:MEASurement:FUNCtions <f>{,<f>}`` fixe la liste lue d'un coup par
``CHANnel:MEASurement:DATA?`` ; une cellule sans signal vaut ``NAN``.
"""

from __future__ import annotations

import math
import time
from dataclasses import dataclass

_REOPEN_DELAY_S = 1.0
_OPEN_ATTEMPTS = 3
_OPEN_RETRY_DELAY_S = 2.0


def _is_link_error(exc: Exception) -> bool:
    """Erreur de transport (port disparu, écriture refusée, timeout VISA) —
    par opposition à une erreur de protocole, que l'on ne masque pas."""
    name = type(exc).__name__
    return name in ("SerialException", "VisaIOError", "PortNotOpenError") or isinstance(exc, OSError)


class NpaError(RuntimeError):
    """Commande refusée par l'instrument (file SYSTem:ERRor non vide)."""


# Fonctions lues par le banc, dans cet ordre (DATA? rend les valeurs dans
# l'ordre de la liste). Unités SI attendues sur SCPI : V, A, W, VA, var, Hz.
FUNCTIONS = ("URMS", "IRMS", "P", "S", "Q", "LAMB", "FU", "UTHD", "ITHD")


@dataclass(frozen=True)
class NpaMeasurement:
    voltage_v: float
    current_a: float
    power_w: float
    apparent_va: float
    reactive_var: float
    power_factor: float
    frequency_hz: float
    voltage_thd_pct: float
    current_thd_pct: float

    @property
    def has_signal(self) -> bool:
        return not math.isnan(self.voltage_v)


def _parse(value: str) -> float:
    """'NAN' (cellule vide ou hors gamme) devient float('nan')."""
    try:
        return float(value)
    except ValueError:
        return float("nan")


class Npa701:
    def __init__(self, resource: str, *, baud_rate: int = 115200, timeout_ms: int = 3000,
                 current_invert: bool = False) -> None:
        self._resource = resource
        self._current_invert = current_invert
        self._baud_rate = baud_rate
        self._timeout_ms = timeout_ms
        self._inst = None
        self._reopening = False

    # -- cycle de vie ----------------------------------------------------------

    def open(self) -> str:
        import pyvisa

        rm = pyvisa.ResourceManager("@py")
        kwargs = {"read_termination": "\n", "write_termination": "\n", "timeout": self._timeout_ms}
        if self._resource.upper().startswith("ASRL"):
            kwargs["baud_rate"] = self._baud_rate
        last_error: Exception | None = None
        for attempt in range(_OPEN_ATTEMPTS):
            try:
                self._inst = rm.open_resource(self._resource, **kwargs)
                break
            except Exception as exc:  # noqa: BLE001 — VCP en vrac (erreur 31), on réessaie
                last_error = exc
                self._inst = None
                time.sleep(_OPEN_RETRY_DELAY_S * (attempt + 1))
        if self._inst is None:
            raise NpaError(
                f"{self._resource} ne s'ouvre pas après {_OPEN_ATTEMPTS} essais : {last_error} — "
                f"le port COM virtuel du NPA est resté dans un état mort (débrancher/rebrancher "
                f"son USB, ou passer par son interface LAN : TCPIP::<ip>::5025::SOCKET)")
        idn = self._inst.query("*IDN?").strip()
        if "NPA" not in idn:
            raise NpaError(f"{self._resource} n'est pas un NPA : {idn!r}")
        self.drain_errors()
        self.write("CHANnel:MEASurement:FORMat ASCii")
        # Convention de signe du circuit de mesure (manuel §4.1). Constaté le
        # 2026-11-24 (fw 01.002) : n'inverse PAS le signe de P dans DATA? ;
        # les tests comparent |P|. Option conservée pour l'affichage/les
        # formes d'onde, sans effet sur l'oracle.
        self.write(f"CHANnel:ACQuisition:CURRent:INVert {'ON' if self._current_invert else 'OFF'}")
        self.write("CHANnel:MEASurement:FUNCtions " + ",".join(FUNCTIONS))
        got = self.query("CHANnel:MEASurement:FUNCtions?")
        if tuple(got.split(",")) != FUNCTIONS:
            raise NpaError(f"liste de fonctions non appliquée : {got!r}")
        return idn

    def close(self) -> None:
        if self._inst is not None:
            self._inst.close()
            self._inst = None

    # -- primitives SCPI -------------------------------------------------------

    def _reopen(self) -> None:
        """Le lien USB-VCP du NPA peut se ré-énumérer en cours de session
        (vu le 2026-11-24 : « WriteFile failed, le périphérique ne reconnaît
        pas la commande ») ; le handle est alors mort. On rouvre et on
        reprogramme l'instrument (liste de fonctions, inversion)."""
        if self._reopening:
            raise RuntimeError(f"{self._resource} : réouverture déjà en cours, lien injoignable")
        self._reopening = True
        self.close()
        time.sleep(_REOPEN_DELAY_S)
        try:
            self.open()
        finally:
            self._reopening = False

    def _io(self, action, *args):
        try:
            return action(*args)
        except Exception as exc:  # noqa: BLE001 — filtré par _is_link_error
            if not _is_link_error(exc):
                raise
            self._reopen()
            return action(*args)

    def query(self, command: str) -> str:
        return self._io(lambda c: self._inst.query(c).strip(), command)

    def write(self, command: str) -> None:
        self._io(lambda c: self._inst.write(c), command)
        self.check_errors(command)

    def drain_errors(self) -> list[str]:
        errors = []
        for _ in range(32):
            err = self.query("SYSTem:ERRor:NEXT?")
            if err.startswith("0,") or err.startswith("+0,"):
                break
            errors.append(err)
        return errors

    def check_errors(self, context: str) -> None:
        errors = self.drain_errors()
        if errors:
            raise NpaError(f"{context!r} refusée par le NPA : {errors}")

    # -- identification / état -------------------------------------------------

    def idn(self) -> str:
        return self.query("*IDN?")

    def ranges(self) -> tuple[float, float]:
        """(gamme tension V, gamme courant A) actives."""
        return (float(self.query("CHANnel:ACQuisition:VOLTage:RANGe?")),
                float(self.query("CHANnel:ACQuisition:CURRent:RANGe?")))

    def autorange(self, enabled: bool) -> None:
        state = "ON" if enabled else "OFF"
        self.write(f"CHANnel:ACQuisition:VOLTage:RANGe:AUTO {state}")
        self.write(f"CHANnel:ACQuisition:CURRent:RANGe:AUTO {state}")

    # -- mesures -----------------------------------------------------------------

    def measure(self) -> NpaMeasurement:
        raw = self.query("CHANnel:MEASurement:DATA?").split(",")
        if len(raw) != len(FUNCTIONS):
            raise NpaError(f"DATA? rend {len(raw)} valeurs pour {len(FUNCTIONS)} fonctions : {raw}")
        return NpaMeasurement(*[_parse(x) for x in raw])
