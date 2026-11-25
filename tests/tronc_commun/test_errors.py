"""§5 du plan de smoke test : chaîne d'erreurs (échantillon).

Un défaut de chaque classe, pas la campagne error manager complète. Exerce
d'un coup error manager, journal, pont MQTT (topic retenu `errors`, contrat
docs/error_manager/mqtt_error_reporting.md) et plug_manager.

Injection par la CLI admin `err_raise <code> <sévérité>` (codes = index de
l'enum error_types.h : 5 = ERROR_FLASH_READ, 11 = ERROR_METRO_OVER_CURRENT).
Oracles sans console : payload `errors`, flags relais de la télémétrie,
journal flash par BLE, reboot observé par silence/reprise de la télémétrie.
"""

from __future__ import annotations

import pytest

from zce_atb.harness import HarnessTimeout

from zce_atb.oracles import error_codes, has_error, last_event, no_error
from zce_atb.probes import relay_stays, set_relay, wait_reboot, wait_relay

pytestmark = pytest.mark.tronc_commun

CODE_FLASH_READ = "5"            # ERROR_FLASH_READ, diagnostic MEDIUM non latché
CODE_METRO_OVER_CURRENT = "11"   # ERROR_METRO_OVER_CURRENT, HIGH : latch + coupure
SEV_MEDIUM, SEV_HIGH = "2", "3"
REFUSAL_WINDOW_S = 5.0           # `relay on` refusé : aucune trame « fermé » pendant ce délai


def _relay(harness, station, on: bool) -> dict:
    """Commande relais par websocket, vérifiée dans la télémétrie."""
    return set_relay(harness, station, on)


def _wait_errors_republished_empty(harness, station) -> None:
    """Précondition d'un boot sain : le payload retenu `errors`, republié à
    la connexion broker, ne porte plus aucune erreur active."""
    harness.wait_for("errors", predicate=no_error, timeout=station.timeouts.broker_connect_s)


@pytest.mark.plan("ERR-14")
def test_erreur_medium_non_latchee(dut, station, harness, relay_known_open):
    """§5.1 : err_raise 5 2 (ERROR_FLASH_READ) → publication sur `errors`,
    `ERROR` au journal (payload 05 00 02), la prise reste opérationnelle."""
    _wait_errors_republished_empty(harness, station)
    before = dut.journal_list(5)

    resp = dut.cli_admin("err_raise", CODE_FLASH_READ, SEV_MEDIUM)
    assert resp.ok, f"err_raise : CR 0x{resp.status:X}"

    msg = harness.wait_for("errors", predicate=has_error("ERROR_FLASH_READ", "MEDIUM"),
                           timeout=10)
    assert not msg["malformed"], f"payload errors non conforme : {msg['raw']!r}"

    event = last_event(dut.journal_list(10), "ERROR")
    assert event is not None, "aucun événement ERROR au journal"
    anchor = last_event(before, "ERROR")
    assert anchor is None or event.index > anchor.index, "ERROR au journal antérieur à l'injection"
    assert event.payload[:3] == bytes.fromhex("05 00 02"), f"payload ERROR : {event.payload.hex(' ')}"

    # Opérationnelle : une commande relais passe (pas de latch sur MEDIUM).
    _relay(harness, station, on=True)
    _relay(harness, station, on=False)


@pytest.mark.plan("ERR-15")
def test_defaut_high_latche_coupe_la_charge(dut, station, harness, relay_known_open):
    """§5.2 : relais fermé, err_raise 11 3 (ERROR_METRO_OVER_CURRENT HIGH) →
    coupure (relais ouvert en télémétrie, RELAY_OFF après ERROR au journal),
    défaut latché : `relay on` refusé (relais reste ouvert, pas de RELAY_ON)."""
    _wait_errors_republished_empty(harness, station)
    _relay(harness, station, on=True)
    assert last_event(dut.journal_list(5), "RELAY_ON") is not None

    harness.clear("telemetry")
    resp = dut.cli_admin("err_raise", CODE_METRO_OVER_CURRENT, SEV_HIGH)
    assert resp.ok, f"err_raise : CR 0x{resp.status:X}"

    msg = harness.wait_for("errors", predicate=has_error("ERROR_METRO_OVER_CURRENT", "HIGH"),
                           timeout=10)
    assert "ERROR_METRO_OVER_CURRENT" in error_codes(msg)
    try:
        wait_relay(harness, on=False, timeout=15)
    except AssertionError:
        last = harness.wait_for("telemetry", timeout=5)
        pytest.fail("relais toujours fermé en télémétrie 15 s après la coupure sur défaut "
                    f"(flags={last['flags']}) : commande relais non appliquée par la "
                    "métrologie (EM : DP16 inchangé, trame Tuya 0x06 sans acquittement)")

    events = dut.journal_list(10)
    err = last_event(events, "ERROR")
    off = last_event(events, "RELAY_OFF")
    assert err is not None and err.payload[:3] == bytes.fromhex("0B 00 03"), \
        f"ERROR au journal : {err}"
    assert off is not None and off.index > err.index, "RELAY_OFF attendu après l'ERROR"

    # Latché : la fermeture est refusée tant que la prise n'a pas redémarré —
    # le relais reste ouvert et aucun RELAY_ON n'est journalisé.
    on_before = last_event(events, "RELAY_ON")
    harness.send_command({"cmd": "relay", "value": 1}, timeout=station.timeouts.command_ack_s)
    assert relay_stays(harness, on=False, duration_s=REFUSAL_WINDOW_S), \
        "relais fermé malgré le défaut latché"
    on_after = last_event(dut.journal_list(5), "RELAY_ON")
    assert on_after is None or on_before is None or on_after.index == on_before.index, \
        "RELAY_ON journalisé malgré le défaut latché"


@pytest.mark.plan("ERR-16")
def test_deblocage_par_reset_websocket(dut, station, harness, relay_known_open):
    """§5.3 : défaut latché, puis {"cmd":"reset"} → reboot (BOOT cause 03),
    retour nominal, topic `errors` purgé, relais à nouveau commandable."""
    _wait_errors_republished_empty(harness, station)
    resp = dut.cli_admin("err_raise", CODE_METRO_OVER_CURRENT, SEV_HIGH)
    assert resp.ok
    harness.wait_for("errors", predicate=has_error("ERROR_METRO_OVER_CURRENT"), timeout=10)

    count_before = dut.journal_stats()[0]
    harness.clear()
    harness.send_command({"cmd": "reset"}, timeout=station.timeouts.command_ack_s)
    dut.forget_cli()                       # la session BLE tombe avec le reboot
    wait_reboot(harness, timeout=station.timeouts.boot_s + station.timeouts.broker_connect_s)

    # Le BOOT se cherche parmi les événements AJOUTÉS depuis le reset (le
    # boot en journalise plus de cinq : RELAY_OFF du reset, BOOT, Wi-Fi,
    # backend, republication…), pas dans une fenêtre fixe.
    count_after = dut.journal_stats()[0]
    added = dut.journal_list(count_after - count_before) if count_after > count_before else []
    boot = last_event(added, "BOOT")
    assert boot is not None, f"aucun BOOT parmi les {len(added)} événements ajoutés : {[e.event for e in added]}"
    assert boot.payload[:1] == b"\x03", f"BOOT : {boot}"

    # Retour nominal : errors republié vide à la reconnexion, relais pilotable.
    msg = harness.wait_for("errors", predicate=no_error, timeout=station.timeouts.broker_connect_s)
    assert error_codes(msg) == []
    _relay(harness, station, on=True)
    _relay(harness, station, on=False)


ERROR_CODE_WIFI_CONN_LOST = bytes.fromhex("0E 00")   # enum error_types.h, index 14, u16 LE


@pytest.mark.plan("ERR-17")
@pytest.mark.wifi
def test_couple_error_cleared_wifi(dut, station, harness, wifi_ap, fresh_boot):
    """§5.4 : AP coupé > 1 min puis rétabli → une seule paire
    WIFI_DISCONNECTED / WIFI_CONNECTED au journal, ERROR Wi-Fi (code 14,
    MEDIUM, après MAX_ASSOC_RETRIES) puis ERROR_CLEARED à la reconnexion, et
    le topic `errors` mis à jour : rapport reçu à la reconnexion puis purgé
    (contrat mqtt_error_reporting.md, erreurs auto-effacées).

    Sans console : le journal se lit par BLE (qui ne dépend pas du Wi-Fi), la
    prise disparaît puis réapparaît côté broker et serveur de commandes."""
    from zce_atb.probes import wait_plug_dead

    count_before = dut.journal_stats()[0]
    harness.clear()
    connections_before = harness.connections_total

    wifi_ap.stop()
    try:
        wait_plug_dead(harness, timeout=60)
        # Pendant la coupure, le LWT du broker peut passer availability à
        # offline (selon le keepalive MQTT) : observé, non exigé.
        try:
            harness.wait_for("availability", predicate=lambda d: d.get("state") == "offline",
                             timeout=station.wifi_ap.outage_s)
            print("\navailability offline par LWT pendant la coupure")
        except HarnessTimeout:
            print("\npas de LWT offline dans la fenêtre de coupure (keepalive MQTT plus long)")
    finally:
        wifi_ap.start()

    # Retour nominal sans intervention : télémétrie, serveur de commandes.
    harness.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)
    harness.wait_for_new_ws_connection(connections_before, timeout=station.timeouts.broker_connect_s)
    harness.wait_for("availability", predicate=lambda d: d.get("state") == "online",
                     timeout=station.timeouts.broker_connect_s)

    # Topic errors : le rapport WIFI_CONN_LOST mis en file hors ligne arrive à
    # la reconnexion, suivi de près par sa disparition.
    harness.wait_for("errors", predicate=has_error("ERROR_WIFI_CONN_LOST", "MEDIUM"),
                     timeout=station.timeouts.broker_connect_s)
    harness.wait_for("errors", predicate=no_error, timeout=station.timeouts.broker_connect_s)

    # Journal : une seule paire, ERROR puis ERROR_CLEARED du même code.
    count_after = dut.journal_stats()[0]
    added = dut.journal_list(count_after - count_before) if count_after > count_before else []
    names = [e.event for e in added]
    assert names.count("WIFI_DISCONNECTED") == 1 and names.count("WIFI_CONNECTED") == 1, names
    errors = [e for e in added if e.event == "ERROR" and e.payload[:2] == ERROR_CODE_WIFI_CONN_LOST]
    cleared = [e for e in added
               if e.event == "ERROR_CLEARED" and e.payload[:2] == ERROR_CODE_WIFI_CONN_LOST]
    assert len(errors) == 1, (
        f"ERROR WIFI_CONN_LOST attendu une fois, vu {len(errors)} : {names} — si absent, la "
        f"coupure ({station.wifi_ap.outage_s:g} s) n'a pas couvert MAX_ASSOC_RETRIES × backoff")
    assert errors[0].payload[2:3] == b"\x02", f"sévérité MEDIUM attendue : {errors[0]}"
    assert len(cleared) == 1 and cleared[0].index > errors[0].index, names
    assert all(e.event != "BOOT" for e in added), "reboot pendant la coupure"
