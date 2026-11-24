"""§4 du plan de smoke test : relais et télémétrie sous charge, avec le
NPA701 comme oracle métrologique (WATTELGO-ATB-SPEC-1.1 §2.2).

Montage : prise alimentée par l'ASR, NPA701 entre la prise et une charge
résistive à demeure (210 Ω). C'est le relais de la prise qui fait « sous
charge » / « hors charge ». Oracles : flags relais et mesures de la trame
télémétrie contre les lectures NPA, dans les tolérances du poste.

Deux comportements du produit EM, vus le 2026-11-19, dictent la mécanique :

- le MCU Tuya garde l'état du relais à travers un reset de l'ESP (et le
  restaure seul après coupure secteur) ; au boot, le firmware ne force le
  relais que si la commande persistée vaut ON — commande persistée OFF et
  relais physiquement fermé ne sont pas réconciliés. Chaque test part donc
  d'un état connu, établi ET vérifié (`relay_known_open`) ;
- une commande relais (trame Tuya 0x06, sans acquittement) envoyée ~200 ms
  après la rafale de restauration au boot est perdue (DP16 inchangé 30 s).
  On laisse la liaison MCU se poser avant la première commande, et une
  commande non suivie d'effet échoue avec un message explicite.
"""

from __future__ import annotations

import time

import pytest

from zce_atb.harness import HarnessTimeout
from zce_atb.oracles import last_event, relay_closed, relay_open

pytestmark = [pytest.mark.tronc_commun, pytest.mark.instruments]

BOOT_SETTLE_S = 3.0       # rafale ON/DP101/query du firmware vers le MCU au boot
SETTLE_S = 3.0            # télémétrie chaque seconde, métrologie Tuya ~1 s de latence
APPLY_TIMEOUT_S = 15.0    # DP16 suit en ~1 s quand la commande est appliquée
MIN_LOAD_CURRENT_A = 0.5  # en dessous, la charge n'est pas branchée


def _relay(harness, dut, station, on: bool) -> dict:
    """Commande relais vérifiée : console « Relay command », puis trame
    télémétrie reflétant l'état. Sans effet dans le délai = commande non
    appliquée par la métrologie (DP16 inchangé), nommée comme telle."""
    mark = dut.mark()
    harness.clear("telemetry")
    harness.send_command({"cmd": "relay", "value": 1 if on else 0},
                         timeout=station.timeouts.command_ack_s)
    dut.wait_for_log(r"Relay command: " + ("ON" if on else "OFF"), since=mark, timeout=5)
    predicate = relay_closed if on else relay_open
    try:
        return harness.wait_for("telemetry", predicate=predicate, timeout=APPLY_TIMEOUT_S)
    except HarnessTimeout:
        last = harness.wait_for("telemetry", timeout=5)
        pytest.fail(f"relay {'ON' if on else 'OFF'} reçu par la prise mais relais inchangé "
                    f"{APPLY_TIMEOUT_S:g} s plus tard (flags={last['flags']}) : commande non "
                    f"appliquée par le MCU Tuya (DP16, trame 0x06 sans acquittement)")


def _fresh_frame(harness, predicate, timeout: float = 15.0) -> dict:
    """Une trame postérieure au temps de stabilisation (pas celle du
    changement d'état, dont la mesure peut être à cheval)."""
    time.sleep(SETTLE_S)
    harness.clear("telemetry")
    return harness.wait_for("telemetry", predicate=predicate, timeout=timeout)


@pytest.fixture()
def relay_known_open(dut, station, harness, fresh_boot):
    """État de départ connu : relais ouvert, vérifié en télémétrie, après
    que la liaison MCU s'est posée ; relais remis ouvert en sortant pour ne
    pas laisser la charge alimentée ni une commande ON persistée."""
    time.sleep(BOOT_SETTLE_S)
    _relay(harness, dut, station, on=False)
    yield
    try:
        harness.send_command({"cmd": "relay", "value": 0}, timeout=station.timeouts.command_ack_s)
    except Exception:  # noqa: BLE001 — nettoyage best effort
        pass


def test_relais_on_off_journal(dut, station, harness, relay_known_open):
    """§4.1 : relay on puis off → commutation (console), état reflété par
    les flags télémétrie, RELAY_ON puis RELAY_OFF au journal."""
    _relay(harness, dut, station, on=True)
    _relay(harness, dut, station, on=False)
    events = dut.journal_list(8)
    on, off = last_event(events, "RELAY_ON"), last_event(events, "RELAY_OFF")
    assert on is not None, f"RELAY_ON absent du journal : {[e.event for e in events]}"
    assert off is not None and off.index > on.index, [e.event for e in events]


def test_telemetrie_sous_charge_contre_npa(dut, station, harness, npa, asr_output, relay_known_open):
    """§4.2 : relais fermé sur la charge → tension, courant, puissance de la
    télémétrie cohérents avec le NPA701 (tolérances du poste), fréquence
    nominale, trame conforme (CRC valide), facteur de puissance résistif."""
    tol = station.tolerances
    _relay(harness, dut, station, on=True)
    frame = _fresh_frame(harness, relay_closed)
    ref = npa.measure()
    assert ref.has_signal, "le NPA ne voit aucune tension relais fermé : câblage NPA ↔ sortie prise ?"
    assert ref.current_a >= MIN_LOAD_CURRENT_A, (
        f"courant NPA {ref.current_a:.3f} A : charge non branchée (210 Ω ≈ 1,1 A attendu) ; "
        f"lecture brute : {ref}")
    # Le signe de P est une convention du circuit de mesure (manuel NPA §4 :
    # COM est la masse commune, le shunt interne est entre A et COM) et, sur
    # ce firmware, CHANnel:ACQuisition:CURRent:INVert ne le change pas dans
    # DATA? (vérifié le 2026-11-24 : INVert=1, P toujours négatif). L'oracle
    # du §4 est l'amplitude ; on compare |P|.
    ref_power_w = abs(ref.power_w)

    plug = (f"télémétrie V={frame['voltage_V']} V I={frame['current_A']} A P={frame['power_W']} W "
            f"PF={frame['power_factor']} f={frame['frequency_Hz']} Hz")
    npa_ = f"NPA V={ref.voltage_v} V I={ref.current_a} A |P|={ref_power_w} W PF={ref.power_factor}"
    assert frame["crc_valid"], frame
    assert abs(frame["voltage_V"] - ref.voltage_v) <= tol.voltage_v, f"tension : {plug} / {npa_}"
    assert abs(frame["current_A"] - ref.current_a) <= tol.current_a, (
        f"courant : {plug} / {npa_} — si la console montre Irms ≈ 0 côté STPM32 avec du courant "
        f"au NPA, le canal courant de la prise ne mesure pas (vu le 2026-11-24 sur une GE : "
        f"Irms 12 mA pour 1,07 A, delta energy 0)")
    assert abs(frame["power_W"] - ref_power_w) <= tol.power_w, f"puissance : {plug} / {npa_}"
    assert abs(frame["frequency_Hz"] - station.instruments.asr_nominal_frequency_hz) <= 0.2, frame
    assert ref.power_factor > 0.95, ref
    assert frame["power_factor"] > 0.95, frame


def test_hors_charge_mesures_a_zero(dut, station, harness, npa, relay_known_open):
    """§4.3 : relais ouvert → courant et puissance nuls en télémétrie et au
    NPA (plus de tension côté charge), pas d'événement journal parasite."""
    frame = _fresh_frame(harness, relay_open)
    ref = npa.measure()
    assert frame["current_A"] <= station.tolerances.current_a, frame
    assert frame["power_W"] <= station.tolerances.power_w, frame
    assert (not ref.has_signal) or ref.current_a <= station.tolerances.current_a, ref
    before = dut.journal_stats()[0]
    time.sleep(5)
    assert dut.journal_stats()[0] == before, "événement journal parasite relais ouvert"
