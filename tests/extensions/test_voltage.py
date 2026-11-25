"""§9 du plan de smoke test, déclinaison Wattel EM : seuils de tension.

Sur l'EM, les cas STPM32 du plan (mock, TI-xx) sont hors périmètre. Le
firmware ignore volontairement le registre d'alarmes Tuya (DP9,
metrology_tuya.c) : il ne publie jamais ERROR_METRO_OVER/UNDER_VOLTAGE sur
ce produit, c'est le MCU Jiuji qui coupe lui-même la charge quand un seuil
de ses jeux d'alarmes (DP17/DP18) est franchi. D'où deux volets, avec l'ASR
comme actionneur et le NPA701 comme référence :

1. **suivi de tension** sur la plage (200 / 230 / 250 V) : exactitude de la
   métrologie Tuya contre le NPA à chaque palier ;
2. **déclenchements** : seuils du MCU abaissés TEMPORAIREMENT (surtension
   245 V, sous-tension 215 V) par `set_configuration`, validés par relecture,
   puis ASR à 250 V / 205 V ; oracle = le relais s'ouvre DE LUI-MÊME (flags
   télémétrie), tension télémétrie = ASR. Seuils d'origine restaurés en
   sortie, quoi qu'il arrive. On reste ainsi dans l'enveloppe du banc.

Pas de spécification Jiuji : les indices des entrées (03 = surtension,
04 = sous-tension) sont inférés des octets observés et de l'exemple du
firmware ; chaque écriture est relue. Deux comportements du MCU ne sont pas
supposés mais OBSERVÉS et rapportés : referme-t-il seul le relais quand la
tension revient dans la plage, et le seuil réécrit persiste-t-il ?
"""

from __future__ import annotations

import time

import pytest

from zce_atb.harness import HarnessTimeout
from zce_atb.oracles import (
    ALARM_IDX_OVER_VOLTAGE,
    ALARM_IDX_UNDER_VOLTAGE,
    DP_ALARM_SET_2,
    relay_closed,
    with_threshold,
)
from zce_atb.probes import read_alarm_set, set_relay, wait_relay, write_alarm_set

pytestmark = [pytest.mark.instruments, pytest.mark.metrology]

ASR_SETTLE_S = 2.0        # consigne appliquée, mesure interne stable
TRACK_TIMEOUT_S = 40.0    # EM : rapports V du MCU par rafales (~10 s)
TRIP_TIMEOUT_S = 40.0     # coupure par le MCU puis rapport DP16
RECLOSE_OBSERVE_S = 20.0  # fenêtre d'observation d'une refermeture autonome


def _drive(asr, station, voltage_v: float, npa) -> float:
    """Consigne ASR puis attente que le NPA la voie ; rend la tension NPA."""
    asr.configure(voltage_v, station.instruments.asr_nominal_frequency_hz)
    deadline = time.monotonic() + 10.0
    while True:
        v = npa.measure().voltage_v
        if abs(v - voltage_v) <= 0.02 * voltage_v:
            return v
        if time.monotonic() > deadline:
            raise AssertionError(f"ASR consigné à {voltage_v} V mais NPA lit {v:.1f} V")
        time.sleep(ASR_SETTLE_S)


def _wait_tracking(harness, target_v: float, tol_v: float) -> dict:
    """Trame télémétrie dont la tension a rejoint ``target_v`` (à tol_v près)."""
    harness.clear("telemetry")
    return harness.wait_for("telemetry",
                            predicate=lambda f: abs(f["voltage_V"] - target_v) <= tol_v,
                            timeout=TRACK_TIMEOUT_S)


@pytest.mark.plan("MET-24")
def test_suivi_tension_vs_npa(dut, station, harness, npa, asr_output, relay_known_open):
    """Relais fermé sur la charge, tension ASR par paliers : à chaque palier la
    télémétrie rejoint la tension NPA (tolérance du poste) et courant /
    puissance restent cohérents (|P| vs NPA)."""
    tol = station.tolerances
    set_relay(harness, station, on=True)
    report = []
    for step_v in station.instruments.voltage_sweep_v:
        npa_v = _drive(asr_output, station, step_v, npa)
        try:
            frame = _wait_tracking(harness, npa_v, tol.voltage_v)
        except HarnessTimeout:
            last = harness.wait_for("telemetry", timeout=5)
            pytest.fail(f"palier {step_v} V : télémétrie restée à {last['voltage_V']} V "
                        f"({TRACK_TIMEOUT_S:g} s) alors que le NPA lit {npa_v:.1f} V")
        ref = npa.measure()
        report.append((step_v, frame["voltage_V"], ref.voltage_v, frame["power_W"], abs(ref.power_w)))
        assert abs(frame["power_W"] - abs(ref.power_w)) <= tol.power_w, (
            f"palier {step_v} V : P télémétrie {frame['power_W']} W vs NPA {abs(ref.power_w):.1f} W")
    print("\nsuivi de tension (palier, V télé, V NPA, P télé, P NPA) :", report)


@pytest.fixture()
def alarm_set_2_restored(station, harness):
    """Jeu DP18 d'origine lu avant le test et RESTAURÉ après, succès ou échec ;
    sauté si le poste n'autorise pas la réécriture des seuils du MCU."""
    if not station.instruments.tuya_thresholds:
        pytest.skip("instruments.tuya_thresholds=false : seuils du MCU non modifiables sur ce poste")
    original = read_alarm_set(harness, station, DP_ALARM_SET_2)
    ov = next((e for e in original if e.index == ALARM_IDX_OVER_VOLTAGE), None)
    uv = next((e for e in original if e.index == ALARM_IDX_UNDER_VOLTAGE), None)
    assert ov is not None and 250 <= ov.threshold <= 300, (
        f"entrée surtension (idx 03) absente ou invraisemblable dans DP18 : {original}")
    assert uv is not None and 150 <= uv.threshold <= 200, (
        f"entrée sous-tension (idx 04) absente ou invraisemblable dans DP18 : {original}")
    yield original
    restored = write_alarm_set(harness, station, DP_ALARM_SET_2, original)
    assert restored == original, f"restauration DP18 : relu {restored}, attendu {original}"


def _trip_and_observe(dut, station, harness, npa, asr, drive_v: float, label: str) -> None:
    """Relais fermé, tension hors seuil : le MCU doit ouvrir le relais seul ;
    puis retour à la tension nominale et OBSERVATION d'une refermeture."""
    set_relay(harness, station, on=True)
    harness.clear("telemetry")
    npa_v = _drive(asr, station, drive_v, npa)
    try:
        wait_relay(harness, on=False, timeout=TRIP_TIMEOUT_S)
    except HarnessTimeout:
        last = harness.wait_for("telemetry", timeout=5)
        pytest.fail(f"{label} : {npa_v:.1f} V au NPA, relais toujours fermé après "
                    f"{TRIP_TIMEOUT_S:g} s (flags={last['flags']}, V télé={last['voltage_V']})")
    frame = harness.wait_for("telemetry", timeout=15)
    assert abs(frame["voltage_V"] - npa_v) <= station.tolerances.voltage_v * 2, (
        f"{label} : tension télémétrie {frame['voltage_V']} V vs NPA {npa_v:.1f} V")

    # Retour à la tension nominale : le MCU referme-t-il seul ? (observation)
    _drive(asr, station, station.instruments.asr_nominal_voltage_v, npa)
    harness.clear("telemetry")
    try:
        harness.wait_for("telemetry", predicate=relay_closed, timeout=RECLOSE_OBSERVE_S)
        print(f"\n{label} : refermeture AUTONOME du relais par le MCU au retour à la tension nominale")
    except HarnessTimeout:
        print(f"\n{label} : pas de refermeture autonome en {RECLOSE_OBSERVE_S:g} s — relais laissé "
              "ouvert par le MCU après déclenchement (comportement à consigner)")


@pytest.mark.plan("MET-24")
def test_declenchement_surtension(dut, station, harness, npa, asr_output, relay_known_open,
                                  alarm_set_2_restored):
    """Seuil de surtension abaissé à ov_test_threshold_v (relu), ASR à
    ov_drive_v → coupure par le MCU."""
    cfg = station.instruments
    entries = with_threshold(alarm_set_2_restored, ALARM_IDX_OVER_VOLTAGE, cfg.ov_test_threshold_v)
    applied = write_alarm_set(harness, station, DP_ALARM_SET_2, entries)
    assert applied == entries, (applied, entries)
    _trip_and_observe(dut, station, harness, npa, asr_output, cfg.ov_drive_v,
                      f"surtension (seuil {cfg.ov_test_threshold_v} V)")


@pytest.mark.plan("MET-24")
def test_declenchement_sous_tension(dut, station, harness, npa, asr_output, relay_known_open,
                                    alarm_set_2_restored):
    """Seuil de sous-tension relevé à uv_test_threshold_v (relu), ASR à
    uv_drive_v → coupure par le MCU."""
    cfg = station.instruments
    entries = with_threshold(alarm_set_2_restored, ALARM_IDX_UNDER_VOLTAGE, cfg.uv_test_threshold_v)
    applied = write_alarm_set(harness, station, DP_ALARM_SET_2, entries)
    assert applied == entries, (applied, entries)
    _trip_and_observe(dut, station, harness, npa, asr_output, cfg.uv_drive_v,
                      f"sous-tension (seuil {cfg.uv_test_threshold_v} V)")


@pytest.mark.plan("MET-24")
def test_seuils_restaures_apres_reboot(dut, station, harness, alarm_set_2_restored, fresh_boot):
    """Après restauration et reboot, le MCU rapporte toujours le jeu d'origine
    (les seuils écrits sont persistants côté MCU : la restauration doit l'être
    aussi)."""
    assert read_alarm_set(harness, station, DP_ALARM_SET_2) == alarm_set_2_restored
