"""Opérations composées sur la carte : carte neuve, reprise, déroulé nominal."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

from .config import BootstrapConfig
from .console import BoardConsole, ConsoleTimeout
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
        # Mock enrichi (mock_matrix.py) : il signe la CSR, P4 aboutit. Renseigné
        # par la session ; False = mock simple, arrêt attendu en P4.
        self.matrix_mock = False

    @property
    def t(self):
        return self.cfg.timeouts

    # -- préparation ---------------------------------------------------------------

    def fresh(self, golden: bool = True) -> int:
        """Carte neuve : nvs_creds, nvs_key, nvs et otadata effacées (une carte
        passée sur le firmware produit repart sur le bootstrap en ota_0), image
        dorée écrite (ou non, ligne 10), puis reset. Renvoie le repère du
        premier boot. L'état serveur doit être prêt AVANT cet appel."""
        with self.console.released():
            self.flasher.erase("nvs_creds", "nvs_key", "nvs")
            self.flasher.reset_otadata(self.golden.parent)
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
        """Arrêt attendu après P3 selon la pile : contre le mock simple, la
        poignée de main mTLS échoue (certificat fixe, clé qui n'est pas celle de
        la carte). Contre le mock enrichi ou l'autorité, rien n'est attendu ici :
        la carte poursuit, et la remise à zéro suivante l'interrompt."""
        if self.cfg.stack != "mock" or self.matrix_mock:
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

    # -- phase 2 : Stage B, B2, C ------------------------------------------------------

    def expect_stage_b(self, since: int) -> None:
        """P4 réussi, clé NVS posée dans nvs_key, nvs_creds scellée (Change 10)."""
        m = self.console.wait_outcome("P4", self.t.stage_s, since)
        assert (m.step, m.event) == ("P4", "OK") and m.detail.get("uuid_match") == "1", \
            f"P4|OK|uuid_match=1 attendu, obtenu {m.step}|{m.event}|{m.detail_raw}"
        self.console.wait_marker("P5", "START", 5, since)
        self.console.wait_text(r"NVS key laid down in nvs_key", self.t.stage_s, since)
        self.console.wait_text(r"nvs_creds sealed", self.t.stage_s, since)
        m = self.console.wait_outcome("P5", self.t.stage_s, since)
        assert (m.step, m.event, m.detail) == ("P5", "OK", {"nvs_key": "written", "creds": "encrypted"}), \
            f"{m.step}|{m.event}|{m.detail_raw}"

    def expect_stage_b_skipped(self, since: int) -> None:
        """Reprise : clé déjà posée et nvs_creds scellée, pas de second /provision-secrets."""
        self.console.wait_text(r"NVS key already in place and nvs_creds sealed - Stage B skipped",
                               self.t.stage_s, since)
        m = self.console.wait_outcome("P4", self.t.stage_s, since)
        assert (m.step, m.event, m.detail.get("skipped")) == ("P4", "OK", "key_present"), m.detail_raw
        m = self.console.wait_outcome("P5", self.t.stage_s, since)
        assert (m.event, m.detail) == ("OK", {"nvs_key": "kept_existing", "creds": "encrypted"}), \
            f"{m.step}|{m.event}|{m.detail_raw}"

    def expect_identity(self, since: int) -> str:
        """Stage B2 : identité de production émise ; renvoie la date until=."""
        self.console.wait_marker("P5", "PROGRESS", self.t.stage_s, since, prodid="start")

        def done(ln):
            m = ln.marker
            return m is not None and ((m.step == "P5" and m.detail.get("prodid") in ("ok", "fail"))
                                      or m.event == "FAIL")
        m = self.console.wait(done, self.t.identity_s, since, "ZCE_PROV|P5|PROGRESS|prodid=ok/fail").marker
        assert m.detail.get("prodid") == "ok", f"{m.step}|{m.event}|{m.detail_raw}"
        return m.detail.get("until", "")

    def expect_stage_c(self, since: int, product: str) -> int:
        """Payload en clair, garde produit, DONE, puis boot du firmware produit.
        Renvoie le repère du boot du produit (contrôles côté produit)."""
        self.console.wait_marker("P6", "START", self.t.stage_s, since)
        self.console.wait_text(rf"product verified: {re.escape(product)}\b", self.t.payload_s, since)
        m = self.console.wait_outcome("P6", self.t.payload_s, since)
        assert (m.step, m.event, m.detail.get("sha256")) == ("P6", "OK", "match"), \
            f"{m.step}|{m.event}|{m.detail_raw}"
        self.console.wait_marker("DONE", "OK", self.t.stage_s, since)
        if self.cfg.stack == "authority":
            # La release de l'autorité peut avoir sa console sur USB Serial/JTAG
            # (constaté le 2026-12-04 : rien sur UART0 après le bootloader). La
            # preuve de boot côté UART est donc la ligne du bootloader.
            return self.console.wait_text(
                rf"Loaded app from partition at offset 0x{self.cfg.partitions.ota_1[0]:x}\b",
                self.t.product_boot_s, since).index
        return self.console.wait_text(rf"Project name:\s+{re.escape(product)}\b", self.t.product_boot_s,
                                      since).index

    def expect_payload_refused(self, since: int, why: str) -> None:
        """P6 refusé (mauvais produit, payload pré-chiffré) : DIGEST_MISMATCH et arrêt."""
        self.console.wait_marker("P6", "START", self.t.stage_s, since)
        self.console.wait_text(why, self.t.payload_s, since)
        m = self.console.wait_outcome("P6", self.t.payload_s, since)
        assert (m.step, m.event, m.detail.get("cause")) == ("P6", "FAIL", "DIGEST_MISMATCH"), \
            f"{m.step}|{m.event}|{m.detail_raw}"
        self.expect_halt(since, "payload installation failed")

    # -- firmware produit ------------------------------------------------------------

    #: Ce que le firmware produit écrit quand il ne peut pas exploiter ce que le
    #: bootstrap a laissé (storage.c, plug_manager.c, cert_renewal.c, ota_tls.c).
    PRODUCT_FAILURES = (
        "NVS keys unavailable",
        "Critical NVS partition",
        "refusing to open",
        "Device not provisioned",
        "Identity expiry unreadable",
        "No device identity",
    )

    def expect_product_refuses_clear(self, since: int) -> str:
        """Image produit sans chiffrement NVS sur une carte dont nvs_key porte
        une clé : le garde-fou de storage.c refuse d'ouvrir les partitions en
        clair plutôt que de les écraser. Renvoie la ligne de refus."""
        line = self.console.wait_text(
            r"NVS key present but firmware built without NVS encryption: refusing to open",
            self.t.product_boot_s, since)
        assert not any("Identity valid for" in ln.text for ln in self.console.lines(since)),             "le produit non chiffré a lu son identité : le garde-fou n'a pas joué"
        return line.text

    def expect_product_identity(self, since: int) -> int:
        """Le firmware produit ouvre nvs_creds scellée avec la clé de nvs_key, lit
        provision et prodid, et juge son identité valide ~1 an (§4.3 point 3).
        ``since`` = repère pris au boot du produit. Renvoie le nombre de jours."""
        failures = "|".join(re.escape(f) for f in self.PRODUCT_FAILURES)
        line = self.console.wait_text(rf"Identity valid for (\d+) more days|{failures}",
                                      self.t.product_check_s, since)
        found = re.search(r"Identity valid for (\d+) more days", line.text)
        assert found, f"firmware produit en échec sur ce que le bootstrap a laissé : {line.text}"
        bad = [ln.text for ln in self.console.lines(since)
               if any(f in ln.text for f in self.PRODUCT_FAILURES)]
        assert not bad, f"erreurs du firmware produit : {bad}"
        days = int(found.group(1))
        assert 360 <= days <= 366, f"identité valable {days} jours, ~365 attendus"
        return days

    #: Produit non scellé (factory_info sans cal_stamp, ZCE_PLUG >= 96e104b) : console
    #: usine, pas de réseau, donc pas de contrôle d'identité (main.c).
    PRODUCTION_MODE = "Production mode: factory console"

    def expect_product_production_mode(self, since: int) -> str:
        """Image sécurisée sur une unité non scellée : le produit ouvre ses NVS
        chiffrées (il lit factory_info pour constater l'absence de cal_stamp) et
        reste en mode production, sans réseau. Le contrôle d'identité (« Identity
        valid for N more days ») demande le scellement par la console usine
        (nvs_write_calib, calib_done) puis l'appairage Wi-Fi : hors de portée du
        harnais (phase 3 du 2026-12-09, faite à la main). Toute erreur du produit
        sur ce que le bootstrap a laissé échoue."""
        self.console.wait_text(re.escape(self.PRODUCTION_MODE), self.t.product_check_s, since)
        bad = [ln.text for ln in self.console.lines(since)
               if any(f in ln.text for f in self.PRODUCT_FAILURES)]
        assert not bad, f"erreurs du firmware produit : {bad}"
        return ("image sécurisée, unité non scellée : mode production, NVS chiffrées ouvertes sans "
                "erreur ; identité à contrôler après scellement (calib_done) et appairage")

    def observe_product(self, since: int) -> str:
        """Contre l'autorité réelle : l'image produit servie n'est pas la nôtre,
        on ne sait pas d'avance si elle est sécurisée. On relève ce qu'elle fait
        de ce que le bootstrap a laissé : identité lue (image sécurisée) ou refus
        du garde-fou (image non chiffrée). Toute autre erreur produit échoue."""
        failures = "|".join(re.escape(f) for f in self.PRODUCT_FAILURES)
        try:
            line = self.console.wait_text(
                rf"Identity valid for (\d+) more days|{re.escape(self.PRODUCTION_MODE)}|{failures}",
                self.t.product_check_s, since)
        except ConsoleTimeout:
            if not any("app_init: Project name" in ln.text for ln in self.console.lines(since)):
                return ("console produit muette sur UART0 (release sur USB Serial/JTAG) : "
                        "contrôle côté produit NON fait")
            raise
        if re.search(r"Identity valid for (\d+) more days", line.text):
            return f"image sécurisée : {self.expect_product_identity(since)} jours d'identité selon le produit"
        if "NVS key present but firmware built without NVS encryption" in line.text:
            return "image non chiffrée : garde-fou du produit vérifié (refus en clair)"
        if self.PRODUCTION_MODE in line.text:
            return self.expect_product_production_mode(since)
        raise AssertionError(f"firmware produit en échec sur ce que le bootstrap a laissé : {line.text}")

    #: Échecs du renouvellement côté produit (cert_renewal.c).
    RENEWAL_FAILURES = (
        "Renewal response unusable",
        "Renewal rejected",
        "Renewal aborted",
        "Identity expiry unreadable",
    )

    def expect_product_renewal(self, since: int) -> tuple[int, str, int]:
        """Identité dans la fenêtre de renouvellement : le produit renouvelle
        auprès de <gateway_url>/identity/renew, stocke la nouvelle identité,
        redémarre et la juge valide ~1 an. Renvoie (jours avant, until stocké,
        jours après)."""
        failures = "|".join(re.escape(f) for f in self.PRODUCT_FAILURES + self.RENEWAL_FAILURES)
        line = self.console.wait_text(rf"Identity expires in (-?\d+) days|{failures}",
                                      self.t.product_check_s, since)
        before = re.search(r"Identity expires in (-?\d+) days", line.text)
        assert before, f"renouvellement non déclenché : {line.text}"
        line = self.console.wait_text(rf"Identity renewed \(valid until (\S+)\)|{failures}",
                                      self.t.product_check_s, line.index)
        renewed = re.search(r"Identity renewed \(valid until (\S+)\)", line.text)
        assert renewed, f"renouvellement en échec : {line.text}"
        line = self.console.wait_text(rf"Identity valid for (\d+) more days|{failures}",
                                      self.t.product_check_s, line.index)
        after = re.search(r"Identity valid for (\d+) more days", line.text)
        assert after, f"après redémarrage : {line.text}"
        return int(before.group(1)), renewed.group(1), int(after.group(1))

    # -- scellement du produit (dernière étape de production_bench) --------------------

    def ble_address(self) -> str:
        """Adresse BLE de la carte : MAC Wi-Fi + 2 (adresses dérivées de l'ESP32-S3)."""
        value = int(self.mac.replace(":", ""), 16) + 2
        raw = f"{value:012X}"
        return ":".join(raw[i:i + 2] for i in range(0, 12, 2))

    def seal_product(self, stamp: str, stpm32: bool = True) -> list[str]:
        """Scelle le produit en mode production comme le fait production_bench :
        calibration enregistrée (produits STPM32), puis ``calib_done``, qui lit
        l'uuid et le modèle dans nvs_creds scellée et redémarre en mode
        application. Sans ce scellement, le produit n'ouvre pas le réseau."""
        from ..config import DutConfig
        from ..dut import Dut
        dut = Dut(DutConfig(serial="bootstrap-board", ble_address=self.ble_address()),
                  log_dir=self.console.log_path.parent)
        dut.open()
        out = []
        try:
            steps = ([("nvs_write_calib",)] if stpm32 else []) + [("calib_done", stamp, "ATB", "1")]
            for cmd in steps:
                resp = dut.cli(*cmd)
                out.append(f"{' '.join(cmd)} -> {' | '.join(resp.data)}")
                assert resp.ok, f"{cmd[0]} refusé (CR 0x{resp.status:X}) : {resp.data}"
        finally:
            dut.close()
        return out
