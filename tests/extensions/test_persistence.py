"""§6 du plan de smoke test : persistance à travers reboot et coupure secteur.

La coupure secteur franche est jouée par l'ASR-2100 (sortie OFF/ON) : elle
exige que la prise soit alimentée par la source (`asr_output_control`), et
le test le VÉRIFIE avant d'attendre un boot — une prise qui continue de
publier sa télémétrie sortie ASR coupée n'est pas sur l'ASR, et c'est un
défaut de câblage du banc, pas du firmware.

Après la coupure : BOOT cause 01 (POWERON), journal conservé (compte non
réinitialisé, événements antérieurs toujours listés), identité et backend
intacts, retour nominal sans intervention (Wi-Fi, broker, websocket).

La console de la prise (USB Serial/JTAG) disparaît pendant la coupure : le
lecteur de `Dut` rouvre le port de lui-même.
"""

from __future__ import annotations

import time

import pytest

from zce_atb.oracles import last_event

pytestmark = [pytest.mark.instruments, pytest.mark.tronc_commun]

MAINS_OFF_S = 5.0
ASR_OFF_SETTLE_S = 2.0      # l'ASR mesure ~0 V peu après OUTPut OFF
PLUG_SILENCE_S = 3.0        # télémétrie chaque seconde : 3 s muettes = hors tension


def _assert_plug_powered_by_asr(dut, asr, nominal_v: float, plug_frame: dict) -> None:
    """Précondition : la tension vue par la prise est celle de l'ASR."""
    asr_v = asr.measure().voltage_v
    plug_v = plug_frame["voltage_V"]
    assert abs(asr_v - nominal_v) < 0.05 * nominal_v, f"ASR : {asr_v:.1f} V"
    assert abs(plug_v - asr_v) < 0.05 * nominal_v, (
        f"la prise mesure {plug_v:.1f} V, l'ASR {asr_v:.1f} V : pas la même source ?")


def test_persistance_apres_coupure_secteur(dut, station, harness, asr_output, fresh_boot):
    nominal_v = station.instruments.asr_nominal_voltage_v
    harness.wait_for_ws_client(timeout=station.timeouts.broker_connect_s)
    frame = harness.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)
    _assert_plug_powered_by_asr(dut, asr_output, nominal_v, frame)

    # Référence après un reset logiciel : état du journal et un événement
    # ancien qui doit survivre.
    count_before, capacity = dut.journal_stats()
    events_before = dut.journal_list(10)
    anchor = events_before[-1]
    backend_before = dut.backend_show()

    harness.clear()
    mark = dut.mark()
    asr_output.output(False)
    dut.forget_cli()                                  # la session BLE va tomber
    time.sleep(ASR_OFF_SETTLE_S)
    asr_v = asr_output.measure().voltage_v
    assert asr_v < 10.0, f"sortie ASR OFF mais {asr_v:.1f} V mesurés"
    if not dut.console_silent_for(PLUG_SILENCE_S):
        asr_output.output(True)
        pytest.fail("la prise continue de publier sortie ASR coupée : elle n'est pas "
                    "alimentée par la sortie de l'ASR (câblage du banc), §6 non jouable")
    time.sleep(max(0.0, MAINS_OFF_S - ASR_OFF_SETTLE_S - PLUG_SILENCE_S))
    asr_output.output(True)

    # Reprise ancrée sur des oracles INDÉPENDANTS de la console : à la remise
    # sous tension, le port USB Serial/JTAG se ré-énumère et perd/tronque ses
    # toutes premières lignes de boot (vu le 2026-11-19 : « event_journal:
    # mounted » émis mais jamais capté). La télémétrie qui redémarre côté
    # broker prouve que la prise a rebooté et s'est reconnectée seule ; la
    # cause du reset se lit ensuite dans le journal par BLE.
    harness.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)
    harness.wait_for_ws_client(timeout=station.timeouts.broker_connect_s)
    assert not dut.console_silent_for(2.0), "console toujours muette après la reprise"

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
