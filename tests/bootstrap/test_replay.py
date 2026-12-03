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
