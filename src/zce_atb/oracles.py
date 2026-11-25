"""Oracles : lecture des observations du banc en faits vérifiables.

Regroupe la connaissance des formats (trame télémétrie, payload `errors`,
journal) pour que les tests s'écrivent en termes métier — « relais fermé »,
« code d'erreur publié » — et non en bits et en index.
"""

from __future__ import annotations

import re

from .dut import JournalEvent

_URI_PORT = re.compile(r"^(\w+://[^/:]+):(\d+)(.*)$")


def shift_uri_port(uri: str, offset: int) -> str:
    """`ws://192.168.1.39:8080` + 10 → `ws://192.168.1.39:8090` : l'URI de la
    même ressource sur une instance em_mqtt décalée de `offset` ports."""
    m = _URI_PORT.match(uri)
    if m is None:
        raise ValueError(f"URI sans port explicite : {uri!r}")
    return f"{m.group(1)}:{int(m.group(2)) + offset}{m.group(3)}"

# Flags de la trame télémétrie (spec ZCE_Wattel_EM_Protocol, octets 3-4) :
# bit 0 = état relais connu, bit 1 = relais fermé, bits 2-3 = commande persistée.
_FLAG_RELAY_KNOWN = 0x01
_FLAG_RELAY_CLOSED = 0x02


def _flags(frame: dict) -> int:
    return int.from_bytes(bytes.fromhex(frame["flags"]), "little")


def relay_state_known(frame: dict) -> bool:
    return bool(_flags(frame) & _FLAG_RELAY_KNOWN)


def relay_closed(frame: dict) -> bool:
    """Vrai si la trame télémétrie dit « relais fermé » (et état connu)."""
    flags = _flags(frame)
    return bool(flags & _FLAG_RELAY_KNOWN) and bool(flags & _FLAG_RELAY_CLOSED)


def relay_open(frame: dict) -> bool:
    flags = _flags(frame)
    return bool(flags & _FLAG_RELAY_KNOWN) and not (flags & _FLAG_RELAY_CLOSED)


def error_codes(errors_msg: dict) -> list[str]:
    """Codes actifs d'un message `errors` décodé par em_mqtt
    (contrat mqtt_error_reporting.md : instantané complet, retenu)."""
    return [e["code"] for e in errors_msg.get("errors", [])]


def has_error(code: str, severity: str | None = None):
    """Prédicat pour harness.wait_for("errors", …)."""
    def _pred(msg: dict) -> bool:
        return any(e["code"] == code and (severity is None or e["severity"] == severity)
                   for e in msg.get("errors", []))
    return _pred


def no_error(msg: dict) -> bool:
    """Prédicat : payload `errors` vide (plus aucune erreur active)."""
    return not msg.get("malformed") and not msg.get("errors")


def last_event(events: list[JournalEvent], name: str) -> JournalEvent | None:
    for event in reversed(events):
        if event.event == name:
            return event
    return None


def events_after(events: list[JournalEvent], anchor: JournalEvent) -> list[JournalEvent]:
    return [e for e in events if e.index > anchor.index]


# --- Jeux d'alarmes Tuya (EM) --------------------------------------------------
# DP17 / DP18 : entrées de 4 octets (indice, action 0x01 = déclenche / 0x00 =
# alarme seule, seuil sur 2 octets big-endian). Pas de spécification Jiuji
# disponible : les indices ci-dessous sont INFÉRÉS des octets observés sur
# cible (DP18 = 01·01·0028 | 03·01·010E | 04·01·00AA → 270 V / 170 V) et de
# l'exemple du firmware (websocket_manager.c : "010100FD030100F5", entrée 03 à
# 245). Toute écriture est validée par relecture.
import json as _json
from dataclasses import dataclass as _dataclass

DP_ALARM_SET_1 = 17
DP_ALARM_SET_2 = 18
ALARM_IDX_OVER_VOLTAGE = 0x03     # DP18, seuil en V
ALARM_IDX_UNDER_VOLTAGE = 0x04    # DP18, seuil en V
ALARM_ACTION_TRIP = 0x01


@_dataclass(frozen=True)
class AlarmEntry:
    index: int
    action: int
    threshold: int

    def encode(self) -> bytes:
        return bytes([self.index, self.action]) + self.threshold.to_bytes(2, "big")


def parse_alarm_set(raw: bytes) -> list[AlarmEntry]:
    if len(raw) % 4:
        raise ValueError(f"jeu d'alarmes de {len(raw)} octets, multiple de 4 attendu")
    return [AlarmEntry(raw[i], raw[i + 1], int.from_bytes(raw[i + 2:i + 4], "big"))
            for i in range(0, len(raw), 4)]


def encode_alarm_set(entries: list[AlarmEntry]) -> str:
    """Chaîne hexa majuscule attendue par set_configuration."""
    return b"".join(e.encode() for e in entries).hex().upper()


def with_threshold(entries: list[AlarmEntry], index: int, threshold: int) -> list[AlarmEntry]:
    """Même jeu, le seuil de l'entrée ``index`` remplacé (action conservée)."""
    if not any(e.index == index for e in entries):
        raise ValueError(f"entrée {index:#04x} absente du jeu {entries}")
    return [AlarmEntry(e.index, e.action, threshold) if e.index == index else e for e in entries]


def alarm_set_from_errors_msg(msg: dict) -> tuple[int, bytes] | None:
    """Le firmware publie les seuils sur le topic errors sous la forme
    {"alarm_set":18,"bytes":"…","len":n} (plug_on_alarm_config) — em_mqtt
    le rend `malformed` avec le texte brut, d'où ce décodage."""
    if not msg.get("malformed"):
        return None
    try:
        doc = _json.loads(msg.get("raw", ""))
    except ValueError:
        return None
    if not isinstance(doc, dict) or "alarm_set" not in doc:
        return None
    return int(doc["alarm_set"]), bytes.fromhex(doc.get("bytes", ""))
