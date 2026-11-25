"""§6 du plan de smoke test : persistance à travers reboot et coupure secteur.

La coupure secteur franche est jouée par l'ASR-2100 (sortie OFF/ON) : elle
exige que la prise soit alimentée par la source (`asr_output_control`), et
le test le VÉRIFIE avant d'attendre un boot — une prise qui continue de
publier sa télémétrie sortie ASR coupée n'est pas sur l'ASR, et c'est un
défaut de câblage du banc, pas du firmware.

Après la coupure : BOOT cause 01 (POWERON), journal conservé (compte non
réinitialisé, événements antérieurs toujours listés), identité et backend
intacts, retour nominal sans intervention (Wi-Fi, broker, websocket).
Oracles sans console : télémétrie (silence pendant la coupure, reprise
après), connexion de commandes, journal et `backend show` par BLE.
"""

from __future__ import annotations

import time

import pytest

from zce_atb.harness import HarnessTimeout
from zce_atb.oracles import last_event
from zce_atb.probes import DEAD_SILENCE_S, plug_silent_for

pytestmark = [pytest.mark.instruments, pytest.mark.tronc_commun]

MAINS_OFF_S = 5.0
ASR_OFF_SETTLE_S = 2.0      # l'ASR mesure ~0 V peu après OUTPut OFF


def _assert_plug_powered_by_asr(asr, nominal_v: float, plug_frame: dict) -> None:
    """Précondition : la tension vue par la prise est celle de l'ASR."""
    asr_v = asr.measure().voltage_v
    plug_v = plug_frame["voltage_V"]
    assert abs(asr_v - nominal_v) < 0.05 * nominal_v, f"ASR : {asr_v:.1f} V"
    assert abs(plug_v - asr_v) < 0.05 * nominal_v, (
        f"la prise mesure {plug_v:.1f} V, l'ASR {asr_v:.1f} V : pas la même source ?")


@pytest.mark.plan("PER-18", "BOO-06")
def test_persistance_apres_coupure_secteur(dut, station, harness, asr_output, fresh_boot):
    nominal_v = station.instruments.asr_nominal_voltage_v
    frame = harness.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)
    _assert_plug_powered_by_asr(asr_output, nominal_v, frame)

    # Référence après un reset logiciel : état du journal et un événement
    # ancien qui doit survivre.
    count_before, capacity = dut.journal_stats()
    events_before = dut.journal_list(10)
    anchor = events_before[-1]
    backend_before = dut.backend_show()

    harness.clear()
    connections_before = harness.connections_total
    asr_output.output(False)
    dut.forget_cli()                                  # la session BLE va tomber
    time.sleep(ASR_OFF_SETTLE_S)
    asr_v = asr_output.measure().voltage_v
    assert asr_v < 10.0, f"sortie ASR OFF mais {asr_v:.1f} V mesurés"
    if not plug_silent_for(harness, DEAD_SILENCE_S):
        asr_output.output(True)
        pytest.fail("la prise continue de publier sortie ASR coupée : elle n'est pas "
                    "alimentée par la sortie de l'ASR (câblage du banc), §6 non jouable")
    time.sleep(max(0.0, MAINS_OFF_S - ASR_OFF_SETTLE_S - DEAD_SILENCE_S))
    asr_output.output(True)

    # Reprise : télémétrie et connexion de commandes, sans intervention.
    harness.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)
    harness.wait_for_new_ws_connection(connections_before,
                                       timeout=station.timeouts.broker_connect_s)

    # BOOT cause 01 = POWERON (03 serait un reset logiciel, 0x0F un brownout).
    boot = last_event(dut.journal_list(5), "BOOT")
    assert boot is not None and boot.payload[:1] == b"\x01", f"BOOT : {boot}"

    count_after, _ = dut.journal_stats()
    assert count_after >= count_before + 1, (count_before, count_after)
    assert count_after <= capacity
    events_after = dut.journal_list(count_after - anchor.index + 10)
    assert any(e.index == anchor.index and e.event == anchor.event and e.payload == anchor.payload
               for e in events_after), f"événement {anchor} absent après la coupure"

    assert dut.backend_show() == backend_before
