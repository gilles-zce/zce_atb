"""Sondes d'état indépendantes de la console série.

La console (USB Serial/JTAG ou UART) est un confort de développement : une
prise fermée n'en a pas, et son port disparaît à chaque coupure. Tout ce
qu'un test doit savoir se lit par les interfaces du produit — BLE pour la
CLI et le journal, broker et serveur de commandes pour l'état :

- un **reboot** = la télémétrie s'arrête (≥ `DEAD_SILENCE_S`) puis reprend,
  et le journal gagne un événement BOOT ;
- la **disponibilité** = télémétrie publiée et prise connectée au serveur de
  commandes (nouvelle connexion comptée par le harnais) ;
- l'**effet d'une commande relais** = flags de la trame télémétrie ;
- un **défaut** = payload retenu `errors` + flags relais.
"""

from __future__ import annotations

import time

from .harness import BenchHarness, HarnessTimeout
from .oracles import relay_closed, relay_open

DEAD_SILENCE_S = 3.0      # télémétrie chaque seconde : 3 s muettes = prise hors ligne


def plug_silent_for(harness: BenchHarness, duration_s: float) -> bool:
    """Vrai si aucune trame télémétrie n'arrive pendant ``duration_s``."""
    harness.clear("telemetry")
    try:
        harness.wait_for("telemetry", timeout=duration_s)
    except HarnessTimeout:
        return True
    return False


def wait_plug_dead(harness: BenchHarness, timeout: float) -> None:
    """Attend que la prise cesse de publier (reset, coupure secteur)."""
    deadline = time.monotonic() + timeout
    while not plug_silent_for(harness, DEAD_SILENCE_S):
        if time.monotonic() > deadline:
            raise HarnessTimeout(f"la prise publie toujours après {timeout:g} s")


def wait_online(harness: BenchHarness, timeout: float) -> dict:
    """Télémétrie reçue et prise connectée au serveur de commandes."""
    frame = harness.wait_for("telemetry", timeout=timeout)
    harness.wait_for_ws_client(timeout=timeout)
    return frame


def wait_reboot(harness: BenchHarness, timeout: float) -> dict:
    """Après une action qui redémarre la prise : silence puis reprise de la
    télémétrie, nouvelle connexion au serveur de commandes. Rend la première
    trame d'après reboot (son ``uptime_s`` est celui du nouveau boot)."""
    connections_before = harness.connections_total
    wait_plug_dead(harness, timeout)
    frame = harness.wait_for("telemetry", timeout=timeout)
    harness.wait_for_new_ws_connection(connections_before, timeout=timeout)
    return frame


def wait_relay(harness: BenchHarness, on: bool, timeout: float = 15.0) -> dict:
    """Trame télémétrie reflétant l'état relais demandé."""
    return harness.wait_for("telemetry", predicate=relay_closed if on else relay_open,
                            timeout=timeout)


def set_relay(harness: BenchHarness, station, on: bool, *, attempts: int = 3,
              timeout: float = 15.0) -> dict:
    """Commande relais RÉ-ÉMISE tant qu'elle reste sans effet : la trame Tuya
    0x06 de l'EM n'est pas acquittée et peut être perdue par le MCU, et le
    firmware ne réessaie pas. Rend la trame reflétant l'état demandé, ou lève
    HarnessTimeout après ``attempts`` essais (relais réellement bloqué)."""
    last_exc: HarnessTimeout | None = None
    for _ in range(attempts):
        harness.clear("telemetry")
        harness.send_command({"cmd": "relay", "value": 1 if on else 0},
                             timeout=station.timeouts.command_ack_s)
        try:
            return wait_relay(harness, on, timeout=timeout)
        except HarnessTimeout as exc:
            last_exc = exc
    raise last_exc


def relay_stays(harness: BenchHarness, on: bool, duration_s: float) -> bool:
    """Vrai si, pendant ``duration_s``, aucune trame ne montre l'état opposé
    (ex. `relay on` refusé sur défaut latché : le relais reste ouvert)."""
    harness.clear("telemetry")
    try:
        harness.wait_for("telemetry", predicate=relay_closed if not on else relay_open,
                         timeout=duration_s)
    except HarnessTimeout:
        return True
    return False
