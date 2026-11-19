"""Source AC ASR-2100 : premier contact et consignes nominales.

Lecture seule et consignes sortie OFF par défaut ; le cycle de sortie
n'est exécuté que si le poste autorise le pilotage de la sortie
(`asr_output_control`), c'est-à-dire si la prise est alimentée par l'ASR.
"""

from __future__ import annotations

import pytest

from zce_atb.drivers.asr2100 import AsrError, AsrSafetyError

pytestmark = pytest.mark.instruments


def test_identification(asr):
    idn = asr.idn()
    assert idn.startswith("GW-INSTEK,ASR-2"), idn
    assert asr.drain_errors() == []


def test_commande_invalide_detectee(asr):
    """Une commande refusée doit lever (file SYSTem:ERRor), pas passer en
    silence — c'est la garantie de tout le pilote."""
    with pytest.raises(AsrError):
        asr.write("VOLTage:LIMit:NOPE 1")
    assert asr.drain_errors() == []


def test_garde_fou_tension(asr, station):
    with pytest.raises(AsrSafetyError):
        asr.configure(station.instruments.asr_max_voltage_v + 1)


def test_consignes_nominales(asr, station):
    """230 V / 50 Hz acceptés et relus ; gamme 200 V requise au-delà de 100 V."""
    v = station.instruments.asr_nominal_voltage_v
    f = station.instruments.asr_nominal_frequency_hz
    asr.configure(v, f)
    s = asr.settings()
    assert abs(s.voltage_v - v) < 0.05 and abs(s.frequency_hz - f) < 0.01, s
    assert s.range_v in ("200", "AUTO"), f"gamme {s.range_v} incompatible avec {v} V"


def test_cycle_sortie_et_mesure(asr_output, station):
    """Sortie ON : la mesure interne confirme la consigne ; OFF : retombe à 0."""
    v = station.instruments.asr_nominal_voltage_v
    asr_output.configure(v, station.instruments.asr_nominal_frequency_hz)
    asr_output.output(True)
    m = asr_output.measure()
    assert abs(m.voltage_v - v) < 0.02 * v, m
    asr_output.output(False)
    assert not asr_output.is_on()
