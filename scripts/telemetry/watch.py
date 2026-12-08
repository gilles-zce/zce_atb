"""Écoute d'une prise sur le backend de test, hors pytest.

Démarre le broker, l'observateur et le serveur de commandes du harnais, puis
résume ce que la prise publie pendant la durée demandée : disponibilité, état,
télémétrie (cadence, CRC), erreurs, lien websocket de commandes. Ne commande
rien et ne touche à aucun instrument : la prise peut être alimentée par
l'ESP-Prog, hors secteur (tension, courant et puissance valent alors 0).

Le proxy d'usine doit être arrêté (sa zone de gestion tient 127.0.0.1:8080, le
port websocket du broker de test).

    poetry run python scripts/telemetry/watch.py ZCE-GE-xxxxxxxxxxxxxxxxxx --seconds 60
"""

from __future__ import annotations

import argparse
import json
import queue
import time

from zce_atb.harness import BenchHarness


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("serial", help="sérial de la prise (ZCE-<modèle>-<18 hex>)")
    ap.add_argument("--lan-ip", default="192.168.1.39", help="adresse LAN du poste (broker de test)")
    ap.add_argument("--seconds", type=float, default=60.0)
    args = ap.parse_args()

    harness = BenchHarness(args.serial, lan_ip=args.lan_ip)
    settings = harness.settings
    print(f"broker mqtt :{settings.mqtt_port}, ws :{settings.mqtt_ws_port} ; sérial attendu {args.serial}")
    harness.start()
    seen: dict[str, list[dict]] = {}
    first_at: dict[str, float] = {}
    t0 = time.monotonic()
    try:
        while time.monotonic() - t0 < args.seconds:
            with harness._queues_lock:   # lecture de toutes les files, quel que soit le kind
                items = list(harness._queues.items())
            for kind, q in items:
                while True:
                    try:
                        frame = q.get_nowait()
                    except queue.Empty:
                        break
                    seen.setdefault(kind, []).append(frame)
                    first_at.setdefault(kind, time.monotonic() - t0)
            time.sleep(0.25)
        print(f"clients websocket de commandes : {harness.ws_client_count} "
              f"(connexions depuis le début : {harness.connections_total})")
        for kind, frames in sorted(seen.items()):
            print(f"--- {kind} : {len(frames)} message(s), premier après {first_at[kind]:.1f} s")
            print("  premier :", json.dumps(frames[0], default=str, ensure_ascii=False)[:600])
            if len(frames) > 1:
                print("  dernier :", json.dumps(frames[-1], default=str, ensure_ascii=False)[:600])
        telemetry = seen.get("telemetry", [])
        if telemetry:
            bad = sum(1 for f in telemetry if not f.get("crc_valid"))
            print(f"télémétrie : {len(telemetry) / args.seconds:.2f} trame/s, CRC invalides {bad}")
        if not seen:
            print("aucun message reçu")
    finally:
        harness.stop()


if __name__ == "__main__":
    main()
