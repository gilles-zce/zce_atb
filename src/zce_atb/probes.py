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
from .oracles import (AlarmEntry, alarm_set_from_errors_msg, encode_alarm_set,
                      parse_alarm_set, relay_closed, relay_open)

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


# --- Seuils Tuya (EM) -----------------------------------------------------------

def wait_alarm_set(harness: BenchHarness, dpid: int, timeout: float = 20.0,
                   expected_hex: str | None = None) -> list[AlarmEntry]:
    """Prochaine publication du jeu d'alarmes ``dpid`` sur le topic errors
    (le MCU les rapporte au boot et sur requête 0x08)."""
    def _pred(msg: dict) -> bool:
        decoded = alarm_set_from_errors_msg(msg)
        if decoded is None or decoded[0] != dpid:
            return False
        return expected_hex is None or decoded[1].hex().upper() == expected_hex.upper()
    msg = harness.wait_for("errors", predicate=_pred, timeout=timeout)
    return parse_alarm_set(alarm_set_from_errors_msg(msg)[1])


def read_alarm_set(harness: BenchHarness, station, dpid: int) -> list[AlarmEntry]:
    """`get_configuration` → le firmware redemande le statut au MCU, qui
    rapporte DP17 et DP18, republiés sur errors."""
    harness.clear("errors")
    harness.send_command({"cmd": "get_configuration", "key": "all"},
                         timeout=station.timeouts.command_ack_s)
    return wait_alarm_set(harness, dpid)


def write_alarm_set(harness: BenchHarness, station, dpid: int,
                    entries: list[AlarmEntry]) -> list[AlarmEntry]:
    """`set_configuration` puis relecture : rend ce que le MCU a accepté, et
    lève si ce n'est pas ce qui a été écrit (indices inférés, pas de spec)."""
    key = {17: "alarm_set_1", 18: "alarm_set_2"}[dpid]
    hex_payload = encode_alarm_set(entries)
    harness.clear("errors")
    harness.send_command({"cmd": "set_configuration", "key": key, "hex": hex_payload},
                         timeout=station.timeouts.command_ack_s)
    try:
        return wait_alarm_set(harness, dpid, expected_hex=hex_payload)
    except HarnessTimeout:
        try:
            got = read_alarm_set(harness, station, dpid)
        except HarnessTimeout:
            got = "(aucune relecture)"
        raise AssertionError(f"seuils DP{dpid} non appliqués par le MCU : écrit {hex_payload}, "
                             f"relu {got}")
