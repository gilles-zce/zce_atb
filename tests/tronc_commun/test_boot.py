"""§2 du plan de smoke test : boot et intégrité de base.

Référence : ZCE_PLUG_MQTT/docs/functional_smoke_test_plan.md, étape 2.
Oracles sans console : journal flash par BLE (un seul BOOT ajouté, cause
03 après reset logiciel), payload retenu `errors` sans ERROR_WATCHDOG_RESET
ni ERROR_BROWNOUT (un boot sur panic ou brownout les publie), télémétrie
reprise. La console, si présente, ajoute la recherche de backtrace.
"""

from __future__ import annotations

import pytest

from zce_atb.oracles import error_codes, last_event

pytestmark = pytest.mark.tronc_commun


@pytest.fixture()
def journal_before(dut):
    """Compte du journal AVANT le reset de fresh_boot (ordre des fixtures :
    celle-ci est demandée avant fresh_boot par les tests qui en ont besoin)."""
    return dut.journal_stats()[0]


@pytest.mark.plan("BOO-05")
def test_boot_propre_et_journal(dut, station, harness, journal_before, fresh_boot):
    """Un boot, un seul : exactement un BOOT ajouté au journal (pas de reset
    en boucle), pas de panic ni de brownout signalé, pas de backtrace si la
    console est là."""
    count_after, capacity = dut.journal_stats()
    assert count_after <= capacity
    added = dut.journal_list(count_after - journal_before) if count_after > journal_before else []
    boots = [e for e in added if e.event == "BOOT"]
    assert len(boots) == 1, f"{len(boots)} BOOT ajoutés depuis le reset : {[e.event for e in added]}"

    errors = harness.wait_for("errors", timeout=station.timeouts.broker_connect_s)
    assert not {"ERROR_WATCHDOG_RESET", "ERROR_BROWNOUT"} & set(error_codes(errors)), errors["raw"]

    if dut.has_console:
        boot_log = dut.log_since(fresh_boot)
        crashes = [l for l in boot_log if "Backtrace:" in l or "Guru Meditation" in l]
        assert not crashes, f"backtrace au boot : {crashes[0]}"


@pytest.mark.plan("BOO-06")
def test_cause_de_reset_correcte(dut, station, fresh_boot):
    """Après un reset logiciel, le dernier événement BOOT du journal porte la
    cause 03 (reset logiciel ; 01 = POWERON après coupure secteur)."""
    boot = last_event(dut.journal_list(5), "BOOT")
    assert boot is not None, "aucun événement BOOT dans les 5 derniers du journal"
    assert boot.payload[:1] == b"\x03", f"cause de reset inattendue : {boot.payload.hex(' ')}"


@pytest.mark.plan("BOO-05")
def test_version_conforme(dut, station):
    """`version` répond CR 0x00 ; si la config du poste fixe une version
    attendue, elle doit apparaître dans la réponse."""
    resp = dut.cli("version")
    assert resp.ok, f"version : statut 0x{resp.status:X}"
    if station.dut.expected_version:
        payload = " ".join(resp.data)
        assert station.dut.expected_version in payload, (
            f"version attendue {station.dut.expected_version!r} absente de {payload!r}")
