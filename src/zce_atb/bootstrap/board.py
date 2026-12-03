"""Opérations composées sur la carte : carte neuve, reprise, déroulé nominal."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import BootstrapConfig
from .console import BoardConsole
from .flash import Flasher

_ASSIGNED = re.compile(r"claim: assigned serial=(\S+) uuid=(\S+)")
_PROVISIONED = re.compile(r"provisioned: serial=(\S+) uuid=(\S+)")


@dataclass(frozen=True)
class Claim:
    serial: str
    uuid: str


class Board:
    def __init__(self, cfg: BootstrapConfig, console: BoardConsole, flasher: Flasher,
                 golden: Path, mac: str) -> None:
        self.cfg, self.console, self.flasher = cfg, console, flasher
        self.golden, self.mac = golden, mac

    @property
    def t(self):
        return self.cfg.timeouts

    # -- préparation ---------------------------------------------------------------

    def fresh(self, golden: bool = True) -> int:
        """Carte neuve : nvs_creds, nvs_key et nvs effacées, image dorée écrite
        (ou non, ligne 10), puis reset. Renvoie le repère du premier boot.
        L'état serveur doit être prêt AVANT cet appel."""
        with self.console.released():
            self.flasher.erase("nvs_creds", "nvs_key", "nvs")
            if golden:
                self.flasher.write_golden(self.golden)
        return self.console.reset()

    def reboot(self) -> int:
        return self.console.reset()

    # -- attentes ----------------------------------------------------------------------

    def expect_boot(self, since: int, serial: str = "unclaimed"):
        m = self.console.wait_marker("BOOT", ("OK", "FAIL"), self.t.boot_s, since)
        assert m.event == "OK", f"BOOT|FAIL au démarrage : {m.detail_raw}"
        assert m.detail.get("serial") == serial, f"BOOT|OK serial={m.detail.get('serial')}, attendu {serial}"
        if self.cfg.expected_fw:
            assert m.detail.get("fw") == self.cfg.expected_fw, f"fw={m.detail.get('fw')}"
        return m

    def expect_boot_fail(self, since: int, cause: str, timeout: float | None = None):
        m = self.console.wait_marker("BOOT", "FAIL", timeout or self.t.boot_s, since)
        assert m.detail_raw.startswith(f"cause={cause}"), f"BOOT|FAIL|{m.detail_raw}, attendu cause={cause}"
        return m

    def expect_claim(self, since: int) -> Claim:
        self.console.wait_marker("BOOT", "PROGRESS", self.t.claim_s, since, claim="ok")
        line = self.console.wait_text(_ASSIGNED.pattern, 1, since)
        serial, uuid = _ASSIGNED.search(line.text).groups()
        assert serial.startswith(f"ZCE-{self.cfg.model}-"), f"serial {serial} : modèle armé {self.cfg.model}"
        assert uuid.replace("-", "").startswith(serial.rsplit("-", 1)[1]), \
            f"uuid {uuid} n'embarque pas le suffixe du serial {serial}"
        return Claim(serial, uuid)

    def expect_provisioned(self, since: int) -> Claim:
        line = self.console.wait_text(_PROVISIONED.pattern, self.t.boot_s, since)
        return Claim(*_PROVISIONED.search(line.text).groups())

    def expect_halt(self, since: int, *fragments: str) -> str:
        line = self.console.wait_text(r"halted: ", 5, since)
        for frag in fragments:
            assert frag in line.text, f"message d'arrêt sans « {frag} » : {line.text}"
        return line.text

    def expect_through_p3(self, since: int) -> None:
        """P1 -> P3 sans échec (SNTP compris dans l'attente de P1)."""
        for step in ("P1", "P2"):
            m = self.console.wait_outcome(step, self.t.stage_s, since)
            assert m.step == step and m.event == "OK", f"{m.step}|{m.event}|{m.detail_raw}"
        m = self.console.wait_outcome("P3", self.t.stage_s, since)
        assert m.step == "P3" and m.event == "OK", f"{m.step}|{m.event}|{m.detail_raw}"

    def expect_p4_stop(self, since: int) -> None:
        """Arrêt attendu après P3 selon la pile : contre le mock, la poignée de
        main mTLS échoue (certificat fixe, clé qui n'est pas celle de la carte)."""
        if self.cfg.stack != "mock":
            return
        m = self.console.wait_outcome("P4", self.t.stage_s, since)
        assert (m.step, m.event, m.detail.get("cause")) == ("P4", "FAIL", "RELAY_CONNECT"), \
            f"mock : P4|FAIL|cause=RELAY_CONNECT attendu, obtenu {m.step}|{m.event}|{m.detail_raw}"
        assert not any(x.step == "P5" for x in self.console.markers(since)), "P5 atteint contre le mock"

    def nominal_until_stop(self, since: int, serial: str = "unclaimed") -> Claim:
        """Ligne 1 jusqu'à l'arrêt attendu de la pile, depuis un boot donné."""
        self.expect_boot(since, serial)
        claim = self.expect_claim(since) if serial == "unclaimed" else self.expect_provisioned(since)
        self.expect_through_p3(since)
        self.expect_p4_stop(since)
        return claim
