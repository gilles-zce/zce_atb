"""Fixtures du banc : configuration de poste, DUT, harnais backend.

Portée session : le harnais et la liaison série s'ouvrent une fois par
passe. Chaque test qui a besoin d'un état de boot connu redémarre la prise
lui-même (fixture ``fresh_boot``) plutôt que de dépendre de l'ordre des
tests.
"""

from __future__ import annotations

import pytest

from zce_atb.config import StationConfig, load_station
from zce_atb.drivers.asr2100 import Asr2100
from zce_atb.dut import Dut
from zce_atb.harness import BenchHarness


@pytest.fixture(scope="session")
def station() -> StationConfig:
    return load_station()


@pytest.fixture(scope="session")
def harness(station: StationConfig):
    h = BenchHarness(serial=station.dut.serial, lan_ip=station.lan_ip,
                     services=station.harness.services)
    h.start()
    yield h
    h.stop()


@pytest.fixture(scope="session")
def dut(station: StationConfig):
    d = Dut(station.dut, log_dir=station.log_dir)
    d.open()
    yield d
    d.close()


@pytest.fixture(scope="session")
def asr(station: StationConfig):
    """Source AC ASR-2100 ; sautée si le poste n'en déclare pas."""
    if station.instruments.asr2100 is None:
        pytest.skip("instruments.asr2100 non renseigné dans la configuration du poste")
    source = Asr2100(station.instruments.asr2100,
                     max_voltage_v=station.instruments.asr_max_voltage_v)
    source.open()
    yield source
    source.close()


@pytest.fixture()
def asr_output(station: StationConfig, asr: Asr2100) -> Asr2100:
    """L'ASR avec droit de piloter sa sortie : exige `asr_output_control`
    (la prise sous test est alimentée par l'ASR). Laisse la sortie ON à la
    consigne nominale en sortant, pour ne jamais abandonner la prise hors
    tension."""
    if not station.instruments.asr_output_control:
        pytest.skip("instruments.asr_output_control=false : sortie ASR non pilotable sur ce poste")
    nominal_v = station.instruments.asr_nominal_voltage_v
    asr.configure(nominal_v, station.instruments.asr_nominal_frequency_hz)
    if not asr.is_on():
        asr.output(True)
    measured = asr.measure().voltage_v
    assert abs(measured - nominal_v) < 0.05 * nominal_v, (
        f"sortie ASR ON mais {measured:.1f} V mesurés (consigne {nominal_v} V)")
    yield asr
    asr.configure(station.instruments.asr_nominal_voltage_v,
                  station.instruments.asr_nominal_frequency_hz)
    if not asr.is_on():
        asr.output(True)


@pytest.fixture()
def fresh_boot(dut: Dut, harness: BenchHarness, station: StationConfig) -> int:
    """Redémarre la prise (reset logiciel) et attend la fin du boot.
    Rend le repère UART pris juste avant le reset : tout ce qui suit dans le
    log appartient à ce boot."""
    harness.clear()
    mark = dut.mark()
    dut.reset()
    dut.wait_for_log(r"event_journal: mounted on 'journal'",
                     since=mark, timeout=station.timeouts.boot_s)
    return mark
