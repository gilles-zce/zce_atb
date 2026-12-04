"""Matrice bootstrap, phase 1 : lignes jouables contre le mock de prod-proxy.

Chaque test prépare l'état serveur AVANT de remettre la carte à zéro (la
carte réclame dès son premier boot), puis vérifie la séquence de la
matrice et sa reprise. Contre le mock, le déroulé nominal s'arrête en
``P4|FAIL|cause=RELAY_CONNECT`` (certificat client fixe) : c'est l'arrêt
attendu, pas un échec.

Lignes hors de portée du mock, jouées en phase 2 : 6 et 6b (le mock ne
vérifie pas l'âge du jeton), 8 (il ne signe pas la CSR), et la suite de 1.
"""

from __future__ import annotations

import re

import pytest

from zce_atb.bootstrap import station as docker_ctl

pytestmark = pytest.mark.bootstrap


def _fresh_mac(bench) -> None:
    """La MAC de la carte redevient inconnue de la factory-app (banc seulement)."""
    bench.station.forget_mac(bench.board.mac)


@pytest.mark.matrix("1")
def test_row1_nominal_until_stack_stop(bench):
    """Carte neuve, fenêtre armée : claim, bascule atelier, SNTP, P1 à P3,
    puis l'arrêt attendu de la pile (P4 contre le mock)."""
    _fresh_mac(bench)
    bench.station.arm()
    since = bench.station.now()
    claim = bench.board.nominal_until_stop(bench.board.fresh())
    assert len(bench.station.claim_requests(since)) == 1
    print(f"claim : {claim.serial} uuid={claim.uuid}")


@pytest.mark.matrix("3")
def test_row3_not_armed(bench):
    """Fenêtre fermée : refus 403 NOT_ARMED, une seule requête par boot, puis
    reprise après armement."""
    board, station = bench.board, bench.station
    station.disarm()
    _fresh_mac(bench)
    since = station.now()
    mark = board.fresh()
    board.expect_boot(mark)
    m = bench.console.wait_marker("BOOT", "FAIL", board.t.claim_s, mark)
    assert m.detail == {"cause": "CLAIM_REFUSED", "http": "403"}, m.detail_raw
    board.expect_halt(mark, "claim refused: factory not armed", "POST /arm", "NOT_ARMED")
    assert not any("attempt 2/5" in ln.text for ln in bench.console.lines(mark)), "réessai après un 403"
    assert len(station.claim_requests(since)) == 1, station.claim_requests(since)

    station.arm()
    claim = board.nominal_until_stop(board.reboot())
    print(f"reprise : {claim.serial}")


@pytest.mark.matrix("4")
def test_row4_pool_empty(bench):
    """Pool vide et réapprovisionnement impossible (mock arrêté) : refus 503
    POOL_EMPTY, puis reprise une fois le mock revenu."""
    board, station, cfg = bench.board, bench.station, bench.cfg
    if cfg.stack != "mock":
        pytest.skip("vider le pool demande d'arrêter le mock (pile mock seulement)")
    _fresh_mac(bench)
    station.arm()
    retired = station.retire_pool()
    docker_ctl.stop(cfg.containers.mock)
    try:
        assert station.pool_status().get("pooled") == 0
        mark = board.fresh()
        board.expect_boot(mark)
        m = bench.console.wait_marker("BOOT", "FAIL", board.t.claim_s, mark)
        assert m.detail == {"cause": "CLAIM_REFUSED", "http": "503"}, m.detail_raw
        board.expect_halt(mark, "claim refused: uuid pool empty", "POOL_EMPTY")
    finally:
        docker_ctl.start(cfg.containers.mock)
        bench.wait_stack_ready()
    print(f"{retired} uuid retirés du pool")

    claim = board.nominal_until_stop(board.reboot())
    print(f"reprise : {claim.serial}")


@pytest.mark.matrix("4b")
def test_row4b_bad_floor_wifi(bench):
    """Wi-Fi atelier injoignable : arrêt WIFI_FLOOR au premier boot ; au
    suivant, pas de second claim, repli sur le Wi-Fi bootstrap et poursuite
    du provisioning (comportement accepté le 2026-12-03)."""
    board, station, cfg = bench.board, bench.station, bench.cfg
    if cfg.bad_floor_ssid == cfg.floor_ssid:
        pytest.skip("bad_floor_ssid = floor_ssid : wifi_switch() ne tenterait rien")
    _fresh_mac(bench)
    station.set_wifi(cfg.bad_floor_ssid, cfg.bad_floor_password)
    station.arm()
    since = station.now()
    mark = board.fresh()
    board.expect_boot(mark)
    claim = board.expect_claim(mark)
    bench.console.wait_text(re.escape(f"switching to floor Wi-Fi '{cfg.bad_floor_ssid}'"), 5, mark)
    m = bench.console.wait_marker("BOOT", "FAIL", board.t.floor_wifi_s, mark)
    assert m.detail == {"cause": "WIFI_FLOOR", "ssid": cfg.bad_floor_ssid}, m.detail_raw
    board.expect_halt(mark, f"floor Wi-Fi '{cfg.bad_floor_ssid}' unreachable", "fix PUT /wifi-config")

    mark = board.reboot()
    board.expect_boot(mark, serial=claim.serial)
    assert board.expect_provisioned(mark) == claim
    bench.console.wait_marker("BOOT", "PROGRESS", board.t.floor_wifi_s, mark, wifi="fallback_bootstrap")
    board.expect_through_p3(mark)
    board.expect_p4_stop(mark)
    assert len(station.claim_requests(since)) == 1, station.claim_requests(since)


@pytest.mark.matrix("4c")
def test_row4c_claim_endpoint_down(bench):
    """Proxy arrêté : 5 tentatives espacées, arrêt CLAIM_UNREACHABLE, puis
    reprise sans rien avoir consommé."""
    board, station, cfg = bench.board, bench.station, bench.cfg
    _fresh_mac(bench)
    station.arm()
    docker_ctl.stop(cfg.containers.proxy)
    try:
        mark = board.fresh()
        board.expect_boot(mark)
        board.expect_boot_fail(mark, "CLAIM_UNREACHABLE", timeout=board.t.unreachable_s)
        attempts = [ln.text for ln in bench.console.lines(mark) if re.search(r"attempt \d/5", ln.text)]
        assert len(attempts) == 5, attempts
        board.expect_halt(mark, "claim endpoint unreachable after all retries", "proxy :8000")
    finally:
        docker_ctl.start(cfg.containers.proxy)
        bench.wait_stack_ready()

    claim = board.nominal_until_stop(board.reboot())
    print(f"reprise : {claim.serial}")


@pytest.mark.matrix("5")
def test_row5_power_loss_between_claim_and_enroll(bench):
    """Reset juste après le claim, avant l'enrôlement : au boot suivant,
    même serial et même uuid, aucun second /claim, enrôlement normal."""
    board, station = bench.board, bench.station
    _fresh_mac(bench)
    station.arm()
    since = station.now()
    mark = board.fresh()
    board.expect_boot(mark)
    claim = board.expect_claim(mark)
    cut = board.reboot()
    early = [ln.text for ln in bench.console.lines(mark)[: cut - mark] if "enrolling against" in ln.text]
    assert not early, f"reset trop tardif, l'enrôlement avait commencé : {early}"

    board.expect_boot(cut, serial=claim.serial)
    assert board.expect_provisioned(cut) == claim
    board.expect_through_p3(cut)
    board.expect_p4_stop(cut)
    assert len(station.claim_requests(since)) == 1, station.claim_requests(since)


@pytest.mark.matrix("10")
def test_row10_golden_image_missing(bench):
    """Partitions effacées sans image dorée : arrêt NVS_CONFIG avant tout
    réseau ; image dorée écrite, la carte repart comme une carte neuve."""
    board, station = bench.board, bench.station
    mark = board.fresh(golden=False)
    m = board.expect_boot_fail(mark, "NVS_CONFIG")
    assert m.detail.get("what") == "golden", m.detail_raw
    board.expect_halt(mark, "golden image data missing or unreadable")
    assert not any("Wi-Fi" in ln.text for ln in bench.console.lines(mark)), "réseau tenté sans image dorée"

    _fresh_mac(bench)
    station.arm()
    with bench.console.released():
        board.flasher.write_golden(board.golden)
    claim = board.nominal_until_stop(board.reboot())
    print(f"reprise : {claim.serial}")
