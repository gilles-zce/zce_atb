"""Source AC GW Instek ASR-2100 — pilote SCPI (phase 2).

Rôles sur le banc (WATTELGO-ATB-SPEC-1.1 §2.2) : alimentation du DUT,
coupure secteur franche (persistance §6), variations de tension (seuils
métrologie réels), micro-coupures.

Liaison validée le 2026-10-20 : USB-CDC (VID 2184), vu par pyvisa-py comme
``ASRLn::INSTR``, 115200 8N1, terminaison LF (manuel ASR-2000 p. 28/44).
Syntaxe d'après le manuel de programmation (dépôt de la spec, doc/instruments/)
et confrontée à l'instrument (firmware 1.41) : ``[:SOURce]:VOLTage``,
``FREQuency``, ``VOLTage:RANGe {100|200|AUTO}``, ``CURRent:LIMit:RMS``,
``:OUTPut[:STATe]``, ``:MEASure[:SCALar]:VOLTage|CURRent|POWer…``.

Une commande refusée n'interrompt pas l'instrument : elle empile une
erreur (ex. -113 Undefined header) dans ``SYSTem:ERRor?``. Le pilote vide
cette file après chaque écriture et lève — pas d'échec silencieux.
"""

from __future__ import annotations

import time
from dataclasses import dataclass


def _is_link_error(exc: Exception) -> bool:
    """Erreur de transport (port disparu, écriture refusée, timeout VISA) —
    par opposition à une erreur de protocole, que l'on ne masque pas."""
    name = type(exc).__name__
    return name in ("SerialException", "VisaIOError", "PortNotOpenError") or isinstance(exc, OSError)


class AsrError(RuntimeError):
    """Commande refusée par l'instrument (file SYSTem:ERRor non vide)."""


class AsrSafetyError(ValueError):
    """Consigne hors de l'enveloppe autorisée pour ce banc (garde-fou local)."""


@dataclass(frozen=True)
class AsrSettings:
    voltage_v: float
    frequency_hz: float
    range_v: str            # "100" | "200" | "AUTO"
    current_limit_a: float
    output_on: bool


@dataclass(frozen=True)
class AsrMeasurement:
    voltage_v: float
    current_a: float
    power_w: float
    apparent_va: float
    power_factor: float


class Asr2100:
    def __init__(self, resource: str, *, max_voltage_v: float = 270.0,
                 baud_rate: int = 115200, timeout_ms: int = 3000) -> None:
        self._resource = resource
        self._max_voltage_v = max_voltage_v
        self._baud_rate = baud_rate
        self._timeout_ms = timeout_ms
        self._inst = None
        self._reopening = False

    # -- cycle de vie --------------------------------------------------------

    def open(self) -> str:
        import pyvisa

        rm = pyvisa.ResourceManager("@py")
        kwargs = {"read_termination": "\n", "write_termination": "\n", "timeout": self._timeout_ms}
        if self._resource.upper().startswith("ASRL"):
            kwargs["baud_rate"] = self._baud_rate
        self._inst = rm.open_resource(self._resource, **kwargs)
        idn = self._inst.query("*IDN?").strip()
        if "ASR-2" not in idn:
            raise AsrError(f"{self._resource} n'est pas une ASR-2000 : {idn!r}")
        self.drain_errors()
        return idn

    def close(self) -> None:
        if self._inst is not None:
            self._inst.close()
            self._inst = None

    # -- primitives SCPI -----------------------------------------------------

    def _reopen(self) -> None:
        """Lien USB-CDC ré-énuméré en cours de session : handle mort, on
        rouvre (l'état de l'instrument — consignes, sortie — est conservé)."""
        if self._reopening:
            raise RuntimeError(f"{self._resource} : réouverture déjà en cours, lien injoignable")
        self._reopening = True
        self.close()
        time.sleep(1.0)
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

    def _query_float(self, command: str) -> float:
        return float(self.query(command))

    def drain_errors(self) -> list[str]:
        """Vide la file d'erreurs (max 32) et la rend, sans lever."""
        errors = []
        for _ in range(32):
            err = self.query("SYSTem:ERRor?")
            if err.startswith("+0,") or err.startswith("0,"):
                break
            errors.append(err)
        return errors

    def check_errors(self, context: str) -> None:
        errors = self.drain_errors()
        if errors:
            raise AsrError(f"{context!r} refusée par l'ASR : {errors}")

    def wait_complete(self, timeout_s: float = 5.0) -> None:
        old = self._inst.timeout
        self._inst.timeout = int(timeout_s * 1000)
        try:
            self.query("*OPC?")
        finally:
            self._inst.timeout = old

    # -- identification / état -----------------------------------------------

    def idn(self) -> str:
        return self.query("*IDN?")

    def settings(self) -> AsrSettings:
        return AsrSettings(
            voltage_v=self._query_float("VOLTage?"),
            frequency_hz=self._query_float("FREQuency?"),
            range_v=self.query("VOLTage:RANGe?"),
            current_limit_a=self._query_float("CURRent:LIMit:RMS?"),
            output_on=self.query("OUTPut?").lstrip("+") == "1",
        )

    def is_on(self) -> bool:
        return self.query("OUTPut?").lstrip("+") == "1"

    # -- consignes -------------------------------------------------------------

    def configure(self, voltage_v: float, freq_hz: float = 50.0, *,
                  current_limit_a: float | None = None, range_v: str | None = None) -> None:
        """Consigne tension/fréquence (et limites optionnelles). La gamme
        200 V est requise au-delà de 100 V ; la changer sortie active est
        refusé par l'instrument, d'où le garde-fou."""
        if not 0.0 <= voltage_v <= self._max_voltage_v:
            raise AsrSafetyError(f"{voltage_v} V hors enveloppe banc (0..{self._max_voltage_v} V)")
        if range_v is not None:
            if self.is_on():
                raise AsrSafetyError("changement de gamme interdit sortie active")
            self.write(f"VOLTage:RANGe {range_v}")
        if current_limit_a is not None:
            self.write(f"CURRent:LIMit:RMS {current_limit_a:.3f}")
        self.write(f"FREQuency {freq_hz:.3f}")
        self.write(f"VOLTage {voltage_v:.3f}")
        self.wait_complete()

    def output(self, on: bool) -> None:
        self.write(f"OUTPut {'ON' if on else 'OFF'}")
        self.wait_complete()

    def mains_cut(self, off_s: float = 3.0) -> None:
        """Coupure secteur franche du DUT (§6 du plan) : sortie OFF puis ON
        après ``off_s`` — assez long pour vider les condensateurs de la prise
        et garantir un reset POWERON (BOOT cause 01), pas un brownout."""
        self.output(False)
        time.sleep(off_s)
        self.output(True)

    def protection_clear(self) -> None:
        self.write("OUTPut:PROTection:CLEar")

    # -- mesures ---------------------------------------------------------------

    def measure(self) -> AsrMeasurement:
        return AsrMeasurement(
            voltage_v=self._query_float("MEASure:VOLTage?"),
            current_a=self._query_float("MEASure:CURRent?"),
            power_w=self._query_float("MEASure:POWer?"),
            apparent_va=self._query_float("MEASure:POWer:APParent?"),
            power_factor=self._query_float("MEASure:POWer:PFACtor?"),
        )
