"""Rejeu hors carte : les attentes du harnais contre des consoles réelles.

Les extraits viennent des journaux de la phase 1 manuelle (2026-12-03, carte
WE MAC 94:A9:90:27:58:00, pile mock) : seules les lignes utiles aux attentes
sont gardées. Aucune carte ni pile n'est nécessaire.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from zce_atb.bootstrap.board import Board, Claim
from zce_atb.bootstrap.config import BootstrapConfig
from zce_atb.bootstrap.console import BoardConsole, ConsoleTimeout

pytestmark = pytest.mark.bootstrap

NOMINAL = """\
I (455) BOOTSTRAP_FW: bootstrap firmware starting (ZCE_BUILD|efuse=virtual)...
ZCE_PROV|1|BOOT|OK|fw=2.1.0;serial=unclaimed;efuse=virtual
I (485) BOOTSTRAP_FW: joining bootstrap Wi-Fi 'Alacrite'
ZCE_PROV|2|BOOT|PROGRESS|claim=start
I (3835) BOOTSTRAP_FW: claiming identity for mac 94:A9:90:27:58:00 at http://192.168.1.39:8000/claim (attempt 1/5)...
I (3955) BOOTSTRAP_FW: claim: assigned serial=ZCE-WE-03673271f5a34382ae uuid=03673271-f5a3-4382-aea4-1755d1014b92
ZCE_PROV|3|BOOT|PROGRESS|claim=ok;serial=ZCE-WE-03673271f5a34382ae
I (3965) wifi_connect: already on 'Alacrite'
I (7765) BOOTSTRAP_FW: time synced: Thu Dec  3 15:05:06 2026
ZCE_PROV|4|P1|START|-
ZCE_PROV|5|P1|OK|curve=P256
ZCE_PROV|6|P2|START|-
I (8035) BOOTSTRAP_FW: enrolling against http://192.168.1.39:8000/enroll (attempt 1/5)...
ZCE_PROV|7|P2|OK|cn=ZCE-WE-03673271f5a34382ae
ZCE_PROV|8|P3|OK|-
ZCE_PROV|9|P4|START|-
E (10215) esp-tls-mbedtls: read error :-0x7780
ZCE_PROV|10|P4|FAIL|cause=RELAY_CONNECT
E (10235) BOOTSTRAP_FW: halted: secret provisioning over mTLS failed
"""

NOT_ARMED = """\
ZCE_PROV|1|BOOT|OK|fw=2.1.0;serial=unclaimed;efuse=virtual
ZCE_PROV|2|BOOT|PROGRESS|claim=start
I (4565) BOOTSTRAP_FW: claiming identity for mac 94:A9:90:27:58:00 at http://192.168.1.39:8000/claim (attempt 1/5)...
E (4685) claim: claim refused (HTTP 403): NOT_ARMED: no armed window — arm a batch before flashing — mac=94:A9:90:27:58:00
ZCE_PROV|3|BOOT|FAIL|cause=CLAIM_REFUSED;http=403
E (4695) BOOTSTRAP_FW: halted: claim refused: factory not armed - arm the model (POST /arm via mgmt :8080) and reboot [NOT_ARMED: no armed window]
"""

FALLBACK = """\
ZCE_PROV|1|BOOT|OK|fw=2.1.0;serial=ZCE-WE-04f443bf725c409d9a;efuse=virtual
I (485) BOOTSTRAP_FW: provisioned: serial=ZCE-WE-04f443bf725c409d9a uuid=04f443bf-725c-409d-9ad7-a78667b75343 prod_url=http://192.168.1.39:8000 gateway=https://192.168.1.39:9443 ott=...6bVsdg
I (495) BOOTSTRAP_FW: joining floor Wi-Fi 'AndroidAP_1127'
E (17115) wifi_connect: could not connect to 'AndroidAP_1127' after 5 attempts
W (17115) BOOTSTRAP_FW: floor network unavailable, fell back to bootstrap SSID 'Alacrite'
ZCE_PROV|2|BOOT|PROGRESS|wifi=fallback_bootstrap
ZCE_PROV|3|P1|START|-
ZCE_PROV|4|P1|OK|curve=P256
ZCE_PROV|5|P2|START|-
ZCE_PROV|6|P2|OK|cn=ZCE-WE-04f443bf725c409d9a
ZCE_PROV|7|P3|OK|-
ZCE_PROV|8|P4|START|-
ZCE_PROV|9|P4|FAIL|cause=RELAY_CONNECT
E (29245) BOOTSTRAP_FW: halted: secret provisioning over mTLS failed
"""

GOLDEN_MISSING = """\
I (455) BOOTSTRAP_FW: bootstrap firmware starting (ZCE_BUILD|efuse=virtual)...
E (475) provision_store: namespace 'provision' absent - golden NVS image not flashed
ZCE_PROV|1|BOOT|FAIL|cause=NVS_CONFIG;what=golden
E (475) BOOTSTRAP_FW: halted: golden image data missing or unreadable - flash the golden NVS image first (scripts/provision_nvs.py scripts/golden.json)
"""


def _board(tmp_path: Path, text: str, stack: str = "mock") -> Board:
    ca = tmp_path / "root_ca.crt"
    ca.write_text("-----BEGIN CERTIFICATE-----\n")
    cfg = BootstrapConfig(port="COM0", prod_url="http://192.168.1.39:8000", root_ca=ca,
                          floor_ssid="Alacrite", floor_password="x", expected_fw="2.1.0", stack=stack)
    console = BoardConsole("COM0", 115200, tmp_path / "console.log")
    for line in text.splitlines():
        console._append(line)
    return Board(cfg, console, flasher=None, golden=tmp_path / "golden.bin", mac="94:A9:90:27:58:00")


def test_replay_nominal_until_mock_stop(tmp_path):
    board = _board(tmp_path, NOMINAL)
    claim = board.nominal_until_stop(0)
    assert claim == Claim("ZCE-WE-03673271f5a34382ae", "03673271-f5a3-4382-aea4-1755d1014b92")


def test_replay_nominal_against_authority_does_not_expect_p4_failure(tmp_path):
    board = _board(tmp_path, NOMINAL.split("ZCE_PROV|9|")[0], stack="authority")
    board.nominal_until_stop(0)


def test_replay_not_armed(tmp_path):
    board = _board(tmp_path, NOT_ARMED)
    board.expect_boot(0)
    m = board.console.wait_marker("BOOT", "FAIL", 1, 0)
    assert m.detail == {"cause": "CLAIM_REFUSED", "http": "403"}
    board.expect_halt(0, "claim refused: factory not armed", "POST /arm", "NOT_ARMED")
    with pytest.raises(ConsoleTimeout):
        board.console.wait_marker("BOOT", "PROGRESS", 0.2, 0, claim="ok")


def test_replay_fallback_keeps_the_claim(tmp_path):
    board = _board(tmp_path, FALLBACK)
    board.expect_boot(0, serial="ZCE-WE-04f443bf725c409d9a")
    assert board.expect_provisioned(0) == Claim("ZCE-WE-04f443bf725c409d9a",
                                               "04f443bf-725c-409d-9ad7-a78667b75343")
    board.console.wait_marker("BOOT", "PROGRESS", 1, 0, wifi="fallback_bootstrap")
    board.expect_through_p3(0)
    board.expect_p4_stop(0)


def test_replay_golden_missing(tmp_path):
    board = _board(tmp_path, GOLDEN_MISSING)
    m = board.expect_boot_fail(0, "NVS_CONFIG")
    assert m.detail.get("what") == "golden"
    board.expect_halt(0, "golden image data missing or unreadable")


def test_replay_wrong_serial_is_reported(tmp_path):
    board = _board(tmp_path, FALLBACK)
    with pytest.raises(AssertionError, match="serial=ZCE-WE-04f443bf725c409d9a, attendu unclaimed"):
        board.expect_boot(0)


def test_replay_failure_before_p3_is_reported(tmp_path):
    board = _board(tmp_path, NOT_ARMED)
    with pytest.raises(AssertionError, match="BOOT"):
        board.expect_through_p3(0)


# Phase 2 : pas encore de console réelle, lignes construites sur les formats
# du firmware (ecdsa_keygen.c, nvs_key_store.c, creds_seal.c, payload_client.c).
STAGES_BC = """\
ZCE_PROV|8|P3|OK|-
ZCE_PROV|9|P4|START|-
I (9001) BOOTSTRAP_FW: secrets received over mTLS: uuid=03673271-f5a3-4382-aea4-1755d1014b92, NVS key=64 bytes (redacted)
ZCE_PROV|10|P4|OK|uuid_match=1
ZCE_PROV|11|P5|START|-
I (9100) nvs_key_store: NVS key laid down in nvs_key @ 0x800000 (64 bytes + CRC, read back OK)
I (9300) creds_seal: nvs_creds sealed: provisioning and identities now encrypted
ZCE_PROV|12|P5|OK|nvs_key=written;creds=encrypted
ZCE_PROV|13|P5|PROGRESS|prodid=start
ZCE_PROV|14|P5|PROGRESS|prodid=ok;until=2027-12-03T16:00:00Z
I (12000) BOOTSTRAP_FW: fetching production payload for serial ZCE-WE-03673271f5a34382ae...
ZCE_PROV|15|P6|START|-
I (30000) payload_client: product verified: ZCE_PLUG_mqtt_n16r8 1.14.0 for model WE
ZCE_PROV|16|P6|OK|sha256=match
ZCE_PROV|17|DONE|OK|-
I (334) app_init: Project name:     ZCE_PLUG_mqtt_n16r8
"""

RESUMED_B = """\
I (6465) BOOTSTRAP_FW: device already enrolled (identity found in NVS)
I (6466) BOOTSTRAP_FW: NVS key already in place and nvs_creds sealed - Stage B skipped
ZCE_PROV|2|P4|OK|skipped=key_present
ZCE_PROV|3|P5|OK|nvs_key=kept_existing;creds=encrypted
"""

REFUSED_C = """\
ZCE_PROV|15|P6|START|-
E (30000) payload_client: product mismatch: image is 'firmware_bootstrap', serial ZCE-WE-03673271f5a34382ae requires 'ZCE_PLUG_mqtt_n16r8' - refusing
ZCE_PROV|16|P6|FAIL|cause=DIGEST_MISMATCH
E (30010) BOOTSTRAP_FW: halted: payload installation failed - see above
"""


def test_replay_stages_b_b2_c(tmp_path):
    board = _board(tmp_path, STAGES_BC)
    board.expect_stage_b(0)
    assert board.expect_identity(0) == "2027-12-03T16:00:00Z"
    board.expect_stage_c(0, "ZCE_PLUG_mqtt_n16r8")


def test_replay_stage_c_wrong_product_is_reported(tmp_path):
    board = _board(tmp_path, STAGES_BC)
    with pytest.raises(ConsoleTimeout, match="product verified: ZCE_PLUG_ocpp_n16r8"):
        board.console.wait_text(r"product verified: ZCE_PLUG_ocpp_n16r8\b", 0.2, 0)


def test_replay_stage_b_skipped(tmp_path):
    board = _board(tmp_path, RESUMED_B)
    board.expect_stage_b_skipped(0)


def test_replay_payload_refused(tmp_path):
    board = _board(tmp_path, REFUSED_C)
    board.expect_payload_refused(0, r"product mismatch: image is '")


def test_replay_matrix_mock_does_not_expect_p4_failure(tmp_path):
    board = _board(tmp_path, STAGES_BC)
    board.matrix_mock = True
    board.expect_p4_stop(0)          # P4|OK : aucune attente d'échec avec le mock enrichi


PRODUCT_OK = """I (951) app_init: Project name:     ZCE_PLUG_mqtt_n16r8
I (1200) storage: NVS initialized successfully.
I (25000) cert_renewal: Identity valid for 364 more days, renewal not due
"""

PRODUCT_LOCKED_OUT = """I (951) app_init: Project name:     ZCE_PLUG_mqtt_n16r8
E (1200) storage: Critical NVS partition nvs_creds unavailable: ESP_ERR_NVS_CORRUPT_KEY_PART
E (9000) plug_manager: Device not provisioned (prodid identity or provision/root_ca missing): backend connection refused
"""


def test_replay_product_identity(tmp_path):
    board = _board(tmp_path, PRODUCT_OK)
    assert board.expect_product_identity(0) == 364


def test_replay_product_failure_is_reported(tmp_path):
    board = _board(tmp_path, PRODUCT_LOCKED_OUT)
    with pytest.raises(AssertionError, match="Critical NVS partition"):
        board.expect_product_identity(0)


PRODUCT_PRODUCTION_MODE = """I (1324) app_init: Project name:     ZCE_PLUG_mqtt_n16r8
I (09:33:04.815) nvs: NVS partition "nvs" is encrypted.
I (09:33:04.839) Storage: NVS initialized successfully.
W (09:33:04.940) Storage: Key 'factory_info_t' not found.
W (09:33:09.054) MAIN_APP: Production mode: factory console, no network (cal_stamp empty)
"""


def test_replay_product_in_production_mode(tmp_path):
    """Phase 3 du 2026-12-09 (carte chiffrée, autorité du LAN) : le produit
    sécurisé d'une carte neuve reste en mode production, sans contrôle d'identité."""
    board = _board(tmp_path, PRODUCT_PRODUCTION_MODE)
    assert board.observe_product(0).startswith("image sécurisée, unité non scellée")


def test_replay_product_identity_is_observed(tmp_path):
    board = _board(tmp_path, PRODUCT_OK)
    assert board.observe_product(0).startswith("image sécurisée : 364 jours")


def test_replay_production_mode_with_a_storage_failure(tmp_path):
    board = _board(tmp_path, PRODUCT_LOCKED_OUT + PRODUCT_PRODUCTION_MODE.splitlines(keepends=True)[-1])
    with pytest.raises(AssertionError, match="Critical NVS partition"):
        board.observe_product(0)


def test_efuse_changes():
    from zce_atb.bootstrap.flash import efuse_changes
    before = {"SPI_BOOT_CRYPT_CNT": {"raw": "0x0", "readable": True, "writeable": True},
              "BLOCK_KEY0": {"raw": "00", "readable": True, "writeable": True}}
    assert efuse_changes(before, dict(before)) == []
    after = dict(before, SPI_BOOT_CRYPT_CNT={"raw": "0x1", "readable": True, "writeable": True})
    assert efuse_changes(before, after) == [
        "SPI_BOOT_CRYPT_CNT: {'raw': '0x0', 'readable': True, 'writeable': True} -> "
        "{'raw': '0x1', 'readable': True, 'writeable': True}"]


PRODUCT_CLEAR_REFUSED = """I (951) app_init: Project name:     ZCE_PLUG_mqtt_n16r8
E (17:55:20.489) Storage: NVS key present but firmware built without NVS encryption: refusing to open nvs_factory in clear - flash a secure build
"""


def test_replay_product_guard(tmp_path):
    board = _board(tmp_path, PRODUCT_CLEAR_REFUSED)
    assert "refusing to open nvs_factory" in board.expect_product_refuses_clear(0)


def test_flash_encryption_state():
    from zce_atb.bootstrap.flash import flash_encryption_enabled
    state = lambda raw: flash_encryption_enabled({"SPI_BOOT_CRYPT_CNT": {"raw": raw}})  # noqa: E731
    assert [state(r) for r in ("0x0", "0x1", "0x3", "0x7", 1)] == [False, True, False, True, True]


@pytest.mark.parametrize("mode, expected", [
    ("none", [("erase_region", "0x17000", "0x2000")]),
    ("development", [("write_flash", "--encrypt", "0x17000")]),
])
def test_reset_otadata_by_encryption_mode(tmp_path, mode, expected):
    from dataclasses import replace

    from zce_atb.bootstrap.flash import Flasher
    board = _board(tmp_path, "")
    flasher = Flasher(replace(board.cfg, flash_encryption=mode))
    calls = []
    flasher._esptool = lambda *args, what: calls.append(args) or ""
    flasher.reset_otadata(tmp_path / "work")
    assert [c[:len(expected[0])] for c in calls] == expected
    if mode == "development":
        image = tmp_path / "work" / "otadata_initial.bin"
        assert image.read_bytes() == b"\xff" * 0x2000 and calls[0][-1] == str(image)


RENEWAL = """\
I (951) app_init: Project name:     ZCE_PLUG_mqtt_n16r8
W (25000) CERT_RENEWAL: Identity expires in 9 days (not_after 2026-12-14T09:00:00Z): renewing
I (25100) CERT_RENEWAL: Renewing the device identity at https://192.168.1.39:9443/identity/renew
W (27000) CERT_RENEWAL: Identity renewed (valid until 2027-12-04T09:00:00Z): rebooting
I (951) app_init: Project name:     ZCE_PLUG_mqtt_n16r8
I (24000) CERT_RENEWAL: Identity valid for 364 more days, renewal not due
"""

RENEWAL_BROKEN = """\
W (25000) CERT_RENEWAL: Identity expires in 9 days (not_after 2026-12-14T09:00:00Z): renewing
E (27000) CERT_RENEWAL: Renewal response unusable (cert/not_after)
"""


def test_replay_renewal(tmp_path):
    board = _board(tmp_path, RENEWAL)
    assert board.expect_product_renewal(0) == (9, "2027-12-04T09:00:00Z", 364)


def test_replay_renewal_failure_is_reported(tmp_path):
    board = _board(tmp_path, RENEWAL_BROKEN)
    with pytest.raises(AssertionError, match="Renewal response unusable"):
        board.expect_product_renewal(0)


def test_ble_address_is_wifi_mac_plus_two(tmp_path):
    board = _board(tmp_path, "")
    assert board.ble_address() == "94:A9:90:27:58:02"
