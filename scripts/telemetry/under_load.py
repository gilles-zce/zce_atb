"""Télémétrie sous charge, de bout en bout, hors pytest.

La prise est alimentée par l'ASR-2100, le NPA701 est en série avec la charge
résistive (en aval du relais). Pour chaque tension demandée : relais fermé par
le serveur de commandes, puis comparaison de la télémétrie publiée (tension,
courant, puissance) aux lectures du NPA701, et bilan d'énergie sur une fenêtre
chronométrée.

Plusieurs tensions sur la même charge séparent un écart de GAIN (constant en
pourcentage) d'un écart d'OFFSET (constant en watts) sur la puissance : la
calibration du banc règle les gains tension et courant, pas l'offset de
puissance.

Le proxy d'usine doit être arrêté (sa zone de gestion tient 127.0.0.1:8080, le
port websocket du broker de test) et aucune autre application ne doit tenir
les ports des instruments. La source est coupée sur tous les chemins de sortie.

    poetry run python scripts/telemetry/under_load.py ZCE-GE-xxxxxxxxxxxxxxxxxx --voltages 230,160,100
"""

from __future__ import annotations

import argparse
import statistics
import time

from zce_atb.harness import BenchHarness, HarnessTimeout
from zce_atb.oracles import relay_closed, relay_open
from zce_instruments import Asr2100, Npa701


def mean(frames: list[dict], key: str) -> float:
    return statistics.fmean(f[key] for f in frames)


def collect(harness: BenchHarness, n: int, timeout: float = 20.0) -> list[dict]:
    harness.clear("telemetry")
    return [harness.wait_for("telemetry", timeout=timeout) for _ in range(n)]


def npa_mean(npa: Npa701, n: int = 5, gap: float = 1.0) -> dict[str, float]:
    measures = []
    for _ in range(n):
        measures.append(npa.measure())
        time.sleep(gap)
    return {k: statistics.fmean(getattr(m, k) for m in measures)
            for k in ("voltage_v", "current_a", "power_w", "power_factor", "frequency_hz")}


def relay(harness: BenchHarness, on: bool) -> dict:
    """Commande ré-émise tant qu'elle reste sans effet (comme probes.set_relay)."""
    for _ in range(3):
        harness.clear("telemetry")
        harness.send_command({"cmd": "relay", "value": 1 if on else 0}, timeout=5.0)
        try:
            return harness.wait_for("telemetry",
                                    predicate=relay_closed if on else relay_open, timeout=15.0)
        except HarnessTimeout:
            continue
    raise SystemExit(f"relais {'ON' if on else 'OFF'} : commande sans effet après 3 essais")


def pct(value: float, reference: float) -> float:
    return 100.0 * (value - reference) / reference if reference else float("nan")


def energy_window(harness: BenchHarness, npa: Npa701, seconds: float) -> tuple[float, float, float]:
    """Énergie comptée par la prise sur une fenêtre chronométrée, contre
    l'intégrale de la puissance du NPA701 : (Wh prise, Wh référence, durée s)."""
    first = collect(harness, 1)[0]
    t0 = time.monotonic()
    powers = []
    while time.monotonic() - t0 < seconds:
        powers.append(npa.measure().power_w)
        time.sleep(1.0)
    last = collect(harness, 1)[0]
    elapsed = time.monotonic() - t0
    return last["energy_Wh"] - first["energy_Wh"], statistics.fmean(powers) * elapsed / 3600.0, elapsed


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("serial", help="sérial de la prise (ZCE-<modèle>-<18 hex>)")
    ap.add_argument("--lan-ip", default="192.168.1.39", help="adresse LAN du poste (broker de test)")
    ap.add_argument("--asr", default="ASRL4::INSTR", help="ressource VISA de l'ASR-2100")
    ap.add_argument("--npa", default="ASRL24::INSTR", help="ressource VISA du NPA701")
    ap.add_argument("--voltages", default="230", help="tensions à relever, séparées par des virgules")
    ap.add_argument("--frequency", type=float, default=50.0)
    ap.add_argument("--energy-s", type=float, default=30.0,
                    help="fenêtre du bilan d'énergie à la première tension (0 = aucun)")
    ap.add_argument("--max-voltage", type=float, default=270.0, help="enveloppe de la source")
    args = ap.parse_args()
    # De la plus haute à la plus basse : la source garde la gamme de la première
    # consigne (un changement de gamme sortie active est refusé).
    voltages = sorted((float(v) for v in args.voltages.split(",") if v.strip()), reverse=True)

    asr = Asr2100(args.asr, max_voltage_v=args.max_voltage)
    npa = Npa701(args.npa, current_invert=True)
    harness = BenchHarness(args.serial, lan_ip=args.lan_ip)
    asr.open()
    npa.open()
    started = False
    rows = []
    try:
        asr.configure(voltages[0], args.frequency)
        asr.output(True)
        t_on = time.monotonic()
        print(f"source ON : {asr.measure().voltage_v:.1f} V")
        harness.start()
        started = True
        first = harness.wait_for("telemetry", timeout=90.0)
        harness.wait_for_ws_client(timeout=60.0)
        print(f"prise en ligne {time.monotonic() - t_on:.1f} s après la mise sous tension "
              f"(uptime {first['uptime_s']} s)")
        status = harness.wait_for("status", timeout=45.0)
        print("status :", {k: status[k] for k in ("device_id", "fw", "wifi", "mqtt") if k in status})

        relay(harness, False)
        time.sleep(4.0)
        idle = collect(harness, 5)
        print(f"\nHORS CHARGE : {mean(idle, 'voltage_V'):.1f} V  {mean(idle, 'current_A'):.3f} A  "
              f"{mean(idle, 'power_W'):.1f} W  {mean(idle, 'frequency_Hz'):.1f} Hz")

        relay(harness, True)
        frames_checked = list(idle)
        for i, volts in enumerate(voltages):
            if i:
                asr.configure(volts, args.frequency)
            time.sleep(8.0)                      # RMS du STPM32 et gammes du NPA701 stabilisés
            loaded = collect(harness, 10)
            ref = npa_mean(npa, 5)
            frames_checked += loaded
            tv, ti, tp = (mean(loaded, k) for k in ("voltage_V", "current_A", "power_W"))
            rows.append((volts, tv, ti, tp, ref))
            print(f"\nSOUS CHARGE, consigne {volts:g} V")
            print(f"  télémétrie : {tv:.2f} V  {ti:.4f} A  {tp:.2f} W  FP {mean(loaded, 'power_factor'):.3f}")
            print(f"  NPA701     : {ref['voltage_v']:.2f} V  {ref['current_a']:.4f} A  "
                  f"{ref['power_w']:.2f} W  FP {ref['power_factor']:.3f}")
            print(f"  écarts     : tension {pct(tv, ref['voltage_v']):+.2f} %  "
                  f"courant {pct(ti, ref['current_a']):+.2f} %  "
                  f"puissance {pct(tp, ref['power_w']):+.2f} % ({tp - ref['power_w']:+.2f} W)  "
                  f"P / (V x I) télémétrie {pct(tp, tv * ti):+.2f} %")
            if i == 0 and args.energy_s > 0:
                wh, wh_ref, elapsed = energy_window(harness, npa, args.energy_s)
                print(f"  énergie sur {elapsed:.1f} s : prise {wh:.3f} Wh, référence {wh_ref:.3f} Wh "
                      f"({pct(wh, wh_ref):+.1f} %)")

        if len(rows) > 1:
            print("\nÉCART DE PUISSANCE SELON LA CHARGE (gain : constant en % ; offset : constant en W)")
            for volts, _tv, _ti, tp, ref in rows:
                print(f"  {volts:5g} V  {ref['power_w']:7.2f} W  {pct(tp, ref['power_w']):+6.2f} %  "
                      f"{tp - ref['power_w']:+6.2f} W")

        bad = [f for f in frames_checked if not f.get("crc_valid")]
        print(f"\nCRC invalides : {len(bad)} sur {len(frames_checked)}")
        asr.configure(voltages[0], args.frequency)
        relay(harness, False)
        time.sleep(4.0)
        after = collect(harness, 3)
        print(f"RETOUR HORS CHARGE : {mean(after, 'current_A'):.3f} A, {mean(after, 'power_W'):.1f} W")
        try:
            errors = harness.wait_for("errors", timeout=2.0)["errors"]
        except HarnessTimeout:
            errors = "aucune nouvelle"
        print("erreurs publiées :", errors)
    finally:
        try:
            if started:
                try:
                    harness.send_command({"cmd": "relay", "value": 0}, timeout=3.0)
                except Exception:  # noqa: BLE001 — au mieux : la source est coupée juste après
                    pass
                time.sleep(1.0)
        finally:
            try:
                asr.output(False)
                print("\nsource OFF")
            finally:
                if started:
                    harness.stop()
                npa.close()
                asr.close()


if __name__ == "__main__":
    main()
