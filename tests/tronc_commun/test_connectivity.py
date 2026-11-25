"""§3 du plan de smoke test : identité et connectivité.

Référence : ZCE_PLUG_MQTT/docs/functional_smoke_test_plan.md, étape 3.
Oracles sans console : topic `status` (device_id, fw), télémétrie (lien
broker), connexions comptées par le serveur de commandes (reprise CNX-10).
"""

from __future__ import annotations

import pytest

from zce_atb.probes import wait_online

pytestmark = pytest.mark.tronc_commun


@pytest.mark.plan("CNX-07")
def test_identite_device(dut, station, harness, fresh_boot):
    """Prise provisionnée : le `status` publié porte le sérial du poste
    (identité device au boot, politique D5)."""
    status = harness.wait_for("status", timeout=station.timeouts.broker_connect_s)
    assert status["device_id"] == station.dut.serial, status
    assert status["fw"], status


@pytest.mark.plan("CNX-10")
def test_connexion_broker(dut, station, harness, fresh_boot):
    """Wi-Fi + MQTT : télémétrie reçue par l'observateur — preuve que le lien
    prise↔broker est établi (publiée chaque seconde, oracle robuste)."""
    frame = harness.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)
    assert frame["crc_valid"], frame


@pytest.mark.plan("CNX-10")
def test_availability_online(dut, station, harness, fresh_boot):
    """`availability` state=online publié par la prise (backend_publish_
    availability : {"state":"online","ts":<epoch>})."""
    msg = harness.wait_for("availability", predicate=lambda d: d.get("state") == "online",
                           timeout=station.timeouts.broker_connect_s)
    assert msg["state"] == "online"


@pytest.mark.plan("CNX-10")
def test_connexion_serveur_de_commandes(dut, station, harness, fresh_boot):
    """La prise se connecte au serveur websocket de commandes."""
    harness.wait_for_ws_client(timeout=station.timeouts.broker_connect_s)
    assert harness.ws_client_count >= 1


def _assert_reprise_apres_redemarrage(dut, station, harness, *, brutal: bool) -> int:
    """Redémarre le serveur de commandes et vérifie que la prise se
    reconnecte seule (nouvelle connexion comptée) et reste pilotable."""
    wait_online(harness, station.timeouts.broker_connect_s)
    before = harness.connections_total
    mark = dut.mark()

    harness.restart_command_server(brutal=brutal)

    harness.wait_for_new_ws_connection(before, timeout=station.timeouts.ws_reconnect_s)
    assert harness.send_command({"cmd": "relay", "value": 0},
                                timeout=station.timeouts.command_ack_s) >= 1
    return mark


@pytest.mark.plan("CNX-10")
def test_reprise_apres_redemarrage_du_serveur(dut, station, harness):
    """CNX-10, chemin « fermeture propre » : trames CLOSE puis fermeture ; la
    prise se reconnecte seule et reste pilotable."""
    _assert_reprise_apres_redemarrage(dut, station, harness, brutal=False)


@pytest.mark.plan("CNX-10")
def test_reprise_apres_arret_brutal_du_serveur(dut, station, harness):
    """CNX-10, chemin « arrêt brutal » : sockets abandonnés sans handshake
    (processus tué). Reprise exigée ; avec console, on vérifie en plus que
    le firmware est passé par DISCONNECTED/ERROR et jamais par CLOSED."""
    mark = _assert_reprise_apres_redemarrage(dut, station, harness, brutal=True)
    if dut.has_console:
        lines = dut.log_since(mark)
        assert not any("Websocket closed by the server" in l for l in lines), \
            "chemin CLOSED observé alors qu'aucune trame CLOSE n'a été envoyée"
        assert any("Websocket disconnected" in l or "Websocket error" in l for l in lines), \
            "ni DISCONNECTED ni ERROR loggé avant la reconnexion"
