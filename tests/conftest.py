"""Fixtures du banc : configuration de poste, DUT, harnais backend.

Portée session : le harnais et la liaison série s'ouvrent une fois par
passe. Chaque test qui a besoin d'un état de boot connu redémarre la prise
lui-même (fixture ``fresh_boot``) plutôt que de dépendre de l'ordre des
tests.
"""

from __future__ import annotations

import pytest

from zce_atb.config import REPO_ROOT, StationConfig, load_station
from zce_atb.report import ReportCollector
from zce_instruments import Asr2100, Npa701
from zce_atb.drivers.wifi_ap import WifiAp
from zce_atb.dut import Dut
from zce_atb.harness import BenchHarness


def pytest_addoption(parser):
    parser.addoption("--zones", default="", help="zones du diff testées, reportées dans la fiche (C26)")


def pytest_configure(config):
    config._zce_report = ReportCollector(REPO_ROOT / "log")


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_makereport(item, call):
    outcome = yield
    rep = outcome.get_result()
    collector = item.config._zce_report
    cases = [c for m in item.iter_markers("plan") for c in m.args]
    markers = sorted({m.name for m in item.iter_markers()} - {"plan"})
    collector.start_test(item.nodeid, item.name, cases, markers)
    if rep.skipped:
        message = rep.longrepr[2] if isinstance(rep.longrepr, tuple) else str(rep.longrepr)
        result = "skipped"
    elif rep.failed:
        message = rep.longreprtext
        result = "failed"
    else:
        message, result = "", "passed"
    collector.record(item.nodeid, rep.when, result, rep.duration, message, rep.capstdout)


def pytest_sessionfinish(session, exitstatus):
    collector = getattr(session.config, "_zce_report", None)
    if collector is None or not collector.results:
        return
    tr = session.config.pluginmanager.get_plugin("terminalreporter")
    try:
        out = collector.finish()
    except Exception as exc:  # noqa: BLE001 — le rapport ne doit pas faire échouer la session
        tr.write_line(f"rapport de passe non généré : {type(exc).__name__}: {exc}")
        return
    for kind, path in out.items():
        tr.write_line(f"rapport {kind} : {path}")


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


#: Marqueurs des sessions qui n'utilisent pas la prise du tronc commun.
NO_DUT_MARKERS = {"bootstrap", "first_boot"}


@pytest.fixture(scope="session", autouse=True)
def bench_ready(request) -> None:
    """Porte d'entrée de la session : la prise doit être en ligne (télémétrie
    reçue, connectée au serveur de commandes) et joignable en BLE AVANT le
    premier test — sinon on le dit une fois, clairement, au lieu d'empiler
    des erreurs test après test (vu le 2026-11-24 : prise hors ligne au
    démarrage, 9 erreurs en cascade).

    Une session dont tous les tests portent un marqueur de NO_DUT_MARKERS
    (matrice du bootstrap : une carte de développement, pas la prise) ne
    l'ouvre pas : la prise, le harnais et la CLI BLE ne sont alors pas
    demandés."""
    items = request.session.items
    if items and all(any(item.get_closest_marker(m) for m in NO_DUT_MARKERS) for item in items):
        return
    station: StationConfig = request.getfixturevalue("station")
    dut: Dut = request.getfixturevalue("dut")
    harness: BenchHarness = request.getfixturevalue("harness")
    from zce_atb.harness import HarnessTimeout
    from zce_atb.probes import wait_online

    timeout = station.timeouts.broker_connect_s
    try:
        wait_online(harness, timeout)
    except HarnessTimeout as exc:
        pytest.exit(f"Prise {station.dut.serial} hors ligne au démarrage ({exc}) : alimentée ? "
                    f"Wi-Fi ? backend d'usine = ce poste ({harness.settings.lan_ip}) ? "
                    f"Session abandonnée.", returncode=3)
    resp = dut.cli("version")
    if not resp.ok:
        pytest.exit(f"CLI BLE de {station.dut.serial} en échec au démarrage (CR 0x{resp.status:X}). "
                    f"Session abandonnée.", returncode=3)
    request.config._zce_report.set_metadata(
        station, fw_version=" ".join(resp.data).strip(), zones=request.config.getoption("--zones"),
        markers_expr=request.config.getoption("-m") or "", bench_root=REPO_ROOT)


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


@pytest.fixture(scope="session")
def npa(station: StationConfig):
    """Analyseur NPA701 ; sauté si le poste n'en déclare pas."""
    if station.instruments.npa701 is None:
        pytest.skip("instruments.npa701 non renseigné dans la configuration du poste")
    analyser = Npa701(station.instruments.npa701,
                      current_invert=station.instruments.npa_current_invert)
    analyser.open()
    yield analyser
    analyser.close()


@pytest.fixture(scope="session")
def wifi_ap(station: StationConfig):
    """AP pilotable (hostapd sur le SBC) ; sauté si le poste n'en déclare pas.
    Quoi qu'il arrive, l'AP est relancé en fin de session : la prise ne doit
    jamais rester sans réseau après une passe."""
    cfg = station.wifi_ap
    if cfg.host is None:
        pytest.skip("wifi_ap.host non renseigné : pas d'AP pilotable sur ce poste")
    ap = WifiAp(cfg.host, cfg.user, key=cfg.key, service=cfg.service)
    if not ap.is_active():
        ap.start()
    yield ap
    try:
        if not ap.is_active():
            ap.start()
    except Exception:  # noqa: BLE001 — remise en route best effort
        pass


@pytest.fixture()
def asr_output(station: StationConfig, asr: Asr2100) -> Asr2100:
    """L'ASR avec droit de piloter sa sortie : exige `asr_output_control`
    (la prise sous test est alimentée par l'ASR). Laisse la sortie ON à la
    consigne nominale en sortant, pour ne jamais abandonner la prise hors
    tension."""
    if not station.instruments.asr_output_control:
        pytest.skip("instruments.asr_output_control=false : sortie ASR non pilotable sur ce poste")
    nominal_v = station.instruments.asr_nominal_voltage_v
    asr.configure(nominal_v, station.instruments.asr_nominal_frequency_hz,
                  current_limit_a=station.instruments.asr_current_limit_a)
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
    """Redémarre la prise (reset logiciel par BLE) et attend qu'elle soit à
    nouveau disponible — sans console : silence puis reprise de la
    télémétrie, nouvelle connexion au serveur de commandes (sondes
    zce_atb.probes). Rend le repère console (0 sans console) pris juste
    avant le reset, pour les tests qui enrichissent leur diagnostic avec la
    console quand elle existe."""
    from zce_atb.probes import wait_reboot

    harness.clear()
    mark = dut.mark()
    dut.reset()
    wait_reboot(harness, timeout=station.timeouts.boot_s + station.timeouts.broker_connect_s)
    return mark


BOOT_SETTLE_S = 3.0       # rafale ON/DP101/query du firmware EM vers le MCU Tuya au boot


@pytest.fixture()
def relay_known_open(dut: Dut, station: StationConfig, harness: BenchHarness, fresh_boot):
    """État de départ connu après un boot : relais ouvert, vérifié en
    télémétrie, une fois la liaison métrologie posée (sur l'EM, une commande
    talonnant la rafale de restauration du MCU au boot est perdue). Relais
    remis ouvert en sortant pour ne jamais laisser la charge alimentée ni
    une commande ON persistée."""
    import time

    from zce_atb.probes import set_relay

    time.sleep(BOOT_SETTLE_S)
    set_relay(harness, station, on=False)
    yield
    try:
        harness.send_command({"cmd": "relay", "value": 0}, timeout=station.timeouts.command_ack_s)
    except Exception:  # noqa: BLE001 — nettoyage best effort
        pass
