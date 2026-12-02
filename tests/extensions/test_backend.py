"""§8 du plan de smoke test : extension backend (`set_backend`).

Scénario nominal du plan backend_uri — set_backend valide → persistance NVS
sans effet immédiat → prise d'effet au reboot (migration A→B) → retour par
`backend reset` — plus un cas de rejet (URI invalide, tout-ou-rien).

Le « backend B » est une seconde instance em_mqtt lancée par le harnais avec
un décalage de ports (+10) : ses URIs sont celles de l'instance A avec le
port décalé d'autant. Oracles sans console : après reboot, c'est l'instance
qui reçoit la télémétrie et la connexion de commandes qui dit sur quel
backend la prise est partie ; `backend show` (BLE) donne l'état EFFECTIF,
résolu au boot (backend_uri_storage.c) — jamais un override en attente.

Garde-fou : la fixture `backend_defaults` fait toujours `backend reset`
avant ET après chaque test, pour ne jamais laisser la prise pointer sur B.
"""

from __future__ import annotations

import warnings

import pytest

from zce_atb.dut import BackendUris
from zce_atb.harness import BenchHarness, HarnessTimeout
from zce_atb.oracles import relay_closed, shift_uri_port
from zce_atb.probes import wait_plug_dead, wait_reboot, wait_relay

pytestmark = pytest.mark.backend

PORT_OFFSET_B = 10


@pytest.fixture(scope="module")
def harness_b(station):
    """Backend B : seconde instance em_mqtt, ports décalés de +10."""
    h = BenchHarness(serial=station.dut.serial, lan_ip=station.lan_ip,
                     services=station.harness.services, port_offset=PORT_OFFSET_B)
    h.start()
    yield h
    h.stop()


PERSIST_S = 3.0           # écriture NVS après set_backend (pas d'ack réseau du firmware)
LINK_PROBE_TIMEOUT_S = 15.0
PROBE_ATTEMPTS = 3


def _send_set_backend(station, harness, payload: dict) -> None:
    """``set_backend`` envoyé juste après un aller-retour du relais réussi
    par le même websocket. Le firmware n'acquitte pas set_backend et le banc
    compte un envoi réussi comme délivré : une commande perdue ne se voit
    qu'au reboot (vu le 2026-12-02 sur un WE : override absent, cas OK rejoué
    seul). L'aller-retour, confirmé par la télémétrie, prouve que la prise
    exécute nos commandes à cet instant. Commande relais ré-émise jusqu'à
    PROBE_ATTEMPTS fois (des commandes isolées se perdent aussi sur le WE,
    vu le même jour) : seul le succès compte, et un lien réellement mort
    échoue toujours. Le nombre d'essais est consigné : c'est une mesure de
    la fiabilité du canal de commandes."""
    for on in (True, False):
        for attempt in range(1, PROBE_ATTEMPTS + 1):
            harness.clear("telemetry")
            harness.send_command({"cmd": "relay", "value": 1 if on else 0},
                                 timeout=station.timeouts.command_ack_s)
            try:
                wait_relay(harness, on, timeout=LINK_PROBE_TIMEOUT_S)
                break
            except HarnessTimeout:
                if attempt == PROBE_ATTEMPTS:
                    pytest.fail(_probe_failure(harness, on))
        if attempt > 1:
            warnings.warn(f"canal de commandes : `relay {'on' if on else 'off'}` exécuté au "
                          f"{attempt}e envoi (commandes perdues avant set_backend)", stacklevel=2)
    harness.send_command(payload, timeout=station.timeouts.command_ack_s)


def _latest(harness, kind: str, timeout: float) -> dict | None:
    """Dernier message ``kind`` disponible (la file rend le plus ancien :
    un instantané d'erreurs périmé tromperait le diagnostic)."""
    last = None
    try:
        last = harness.wait_for(kind, timeout=timeout)
        while True:
            last = harness.wait_for(kind, timeout=0.5)
    except HarnessTimeout:
        return last


def _probe_failure(harness, on: bool) -> str:
    """Pourquoi le relais n'a pas suivi. Trois causes, discernables sans
    console : la prise ne publie plus du tout (plus de télémétrie : broker
    perdu) ; elle refuse `relay on` en silence tant qu'un défaut HIGH est
    latché (plug_manager.c) ; ou la commande s'est perdue (websocket muet).
    Le message `errors`, retenu, est relu dans sa DERNIÈRE version, avec le
    contexte de chaque erreur (code esp_err pour ERROR_FLASH_WRITE)."""
    what = f"`relay {'on' if on else 'off'}` sans effet en {LINK_PROBE_TIMEOUT_S:g} s"
    frame = _latest(harness, "telemetry", timeout=5)
    if frame is None:
        return f"{what} : plus aucune télémétrie reçue — prise déconnectée du broker A"
    seen = f"télémétrie reçue, relais {'fermé' if relay_closed(frame) else 'ouvert'}"
    msg = _latest(harness, "errors", timeout=3)
    errors = msg.get("errors", []) if msg is not None else None
    if errors:
        listed = ", ".join(
            f"{e.get('code')} ({e.get('severity')}, ctx 0x{int(e.get('ctx', 0)):X})" for e in errors
        )
        if on and any(str(e.get("severity", "")).upper() in ("HIGH", "CRITICAL") for e in errors):
            return (f"{what} ({seen}) : défaut latché — {listed} ; le firmware refuse de fermer "
                    f"le relais jusqu'au redémarrage : état de la prise, pas set_backend")
        return (f"{what} ({seen}) ; aucun défaut latché, erreurs actives : {listed} — "
                f"commande relais jamais exécutée en {PROBE_ATTEMPTS} envois")
    state = "aucune erreur active" if errors == [] else "message errors non reçu"
    return (f"{what} ({seen}, {state}) — commande relais non reçue : websocket de commandes "
            f"à moitié mort (pas un défaut de set_backend)")


def _reboot_towards(dut, station, harness_from, harness_to, *, expect_telemetry: bool = True) -> None:
    """Redémarre la prise par BLE (`reset_mcu`) et vérifie qu'elle réapparaît
    sur ``harness_to``. Le reboot passe par BLE, pas par la commande websocket
    `reset` : ici c'est la bascule de backend qui est testée, pas le mécanisme
    de reset ; et le serveur de commandes tournant sans ping (le firmware n'y
    répond pas), une connexion de la prise devenue zombie ne se détecte pas et
    un `reset` websocket peut partir dans le vide (vu le 2026-11-24). BLE est
    le canal de contrôle fiable."""
    harness_from.clear()
    harness_to.clear()
    connections_before = harness_to.connections_total
    dut.reset()                           # reset_mcu par BLE ; ferme la session
    wait_plug_dead(harness_from, timeout=station.timeouts.boot_s)
    if expect_telemetry:
        harness_to.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)
        harness_to.wait_for_new_ws_connection(connections_before,
                                              timeout=station.timeouts.broker_connect_s)


def _restore_factory_defaults(dut, station, harness) -> BackendUris:
    """Toujours `backend reset` (idempotent côté firmware) ; reboot seulement
    si l'état effectif est overridé (prise sur B) — par BLE, indépendant du
    backend courant."""
    resp = dut.cli("backend", "reset")
    assert resp.ok, f"backend reset : CR 0x{resp.status:X}"
    # `backend reset` sans surcharge efface des clés absentes : ce n'est pas un
    # échec d'écriture (firmware corrigé le 2026-12-02, fix/nvs-erase-not-found ;
    # avant, ERROR_FLASH_WRITE ctx 0x1102 à chaque reset).
    errors = _latest(harness, "errors", timeout=3)
    flash = [e for e in (errors or {}).get("errors", []) if e.get("code") == "ERROR_FLASH_WRITE"]
    assert not flash, (
        f"ERROR_FLASH_WRITE après `backend reset` : {flash} — ctx 0x1102 = clé absente signalée "
        f"à tort (firmware sans le correctif fix/nvs-erase-not-found)")
    state = dut.backend_show()
    if state.broker_overridden or state.websocket_overridden:
        harness.clear()
        dut.reset()
        wait_reboot(harness, station.timeouts.boot_s + station.timeouts.broker_connect_s)
        state = dut.backend_show()
    assert not (state.broker_overridden or state.websocket_overridden), state
    return state


@pytest.fixture()
def backend_defaults(dut, station, harness) -> BackendUris:
    state = _restore_factory_defaults(dut, station, harness)
    yield state
    _restore_factory_defaults(dut, station, harness)


@pytest.mark.plan("BCK-23")
def test_set_backend_nominal_migration_et_retour(dut, station, harness, harness_b, backend_defaults):
    """set_backend valide → sans effet avant reboot (état effectif et
    télémétrie inchangés) → au reboot la prise bascule sur B (télémétrie et
    commandes sur B, plus rien sur A) → `backend reset` + reboot → retour
    sur A en factory default."""
    target_broker = shift_uri_port(backend_defaults.broker, PORT_OFFSET_B)
    target_ws = shift_uri_port(backend_defaults.websocket, PORT_OFFSET_B)

    target = BackendUris(target_broker, True, target_ws, True)

    # 1. Accepté, sans effet immédiat : l'état effectif reste les défauts et
    #    la prise reste servie par A (le set_backend ne prend qu'au reboot).
    import time
    _send_set_backend(station, harness, {"cmd": "set_backend", "broker_uri": target_broker,
                                         "websocket_uri": target_ws})
    time.sleep(PERSIST_S)
    assert dut.backend_show() == backend_defaults
    harness.clear("telemetry")
    harness.wait_for("telemetry", timeout=15)          # toujours servie par A

    # 2. Migration A → B au reboot : confirmée par l'état effectif (BLE) puis
    #    par la bascule de la télémétrie sur B et son silence sur A.
    _reboot_towards(dut, station, harness, harness_b, expect_telemetry=False)
    assert dut.backend_show() == target, "override non appliqué au reboot (set_backend non persisté ?)"
    harness_b.clear("telemetry")
    harness_b.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)
    harness.clear("telemetry")
    with pytest.raises(HarnessTimeout):
        harness.wait_for("telemetry", timeout=10)      # A ne reçoit plus rien

    # 3. Retour sur A : overrides levés par la CLI (BLE), reboot, défauts usine.
    resp = dut.cli("backend", "reset")
    assert resp.ok and any("Overrides dropped" in line for line in resp.data), resp
    _reboot_towards(dut, station, harness_b, harness, expect_telemetry=False)
    assert dut.backend_show() == backend_defaults
    harness.clear("telemetry")
    harness.wait_for("telemetry", timeout=station.timeouts.broker_connect_s)


@pytest.mark.plan("BCK-23")
def test_set_backend_rejet_tout_ou_rien(dut, station, harness, backend_defaults):
    """URI websocket invalide (schéma hors ws/wss) → rejet, et le broker
    pourtant valide n'est pas persisté non plus : après reboot la prise est
    toujours sur A, sans override."""
    valid_broker = shift_uri_port(backend_defaults.broker, PORT_OFFSET_B)
    _send_set_backend(station, harness, {"cmd": "set_backend", "broker_uri": valid_broker,
                                         "websocket_uri": "http://invalid"})
    import time
    time.sleep(PERSIST_S)
    assert dut.backend_show() == backend_defaults
    _reboot_towards(dut, station, harness, harness)
    assert dut.backend_show() == backend_defaults
