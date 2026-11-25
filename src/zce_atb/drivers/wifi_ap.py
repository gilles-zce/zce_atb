"""Point d'accès Wi-Fi pilotable : hostapd sur le SBC du banc, commandé par SSH.

Actionneur du §5.4 (couple ERROR → ERROR_CLEARED Wi-Fi) et, plus largement,
de tout scénario de perte de réseau : on arrête le service hostapd du SBC
(l'AP « Zce-Group » disparaît pour la prise), on le relance. Le SBC est un
Raspberry Pi (OS officiel) relié en Ethernet au LAN du banc, son Wi-Fi
intégré ponté sur ce LAN (scripts/sbc/install_hostapd.sh) : la prise garde
son adresse et ses URIs backend.

Transport : le client ``ssh`` du poste (OpenSSH de Windows ou de Git), clé
sans mot de passe, ``BatchMode`` pour ne jamais bloquer sur une invite. Le
compte du banc a le droit sudo sans mot de passe sur ``systemctl``
(règle installée par le script). ``runner`` est injectable pour les tests à
blanc.
"""

from __future__ import annotations

import subprocess
import time
from collections.abc import Callable

Runner = Callable[[list[str]], tuple[int, str]]


class WifiApError(RuntimeError):
    """Le SBC ne répond pas ou hostapd n'a pas pris l'état demandé."""


def _subprocess_runner(args: list[str]) -> tuple[int, str]:
    proc = subprocess.run(args, capture_output=True, text=True, timeout=30)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


class WifiAp:
    def __init__(self, host: str, user: str, *, key: str | None = None,
                 service: str = "hostapd", runner: Runner | None = None) -> None:
        self._host = host
        self._user = user
        self._key = key
        self._service = service
        self._run = runner or _subprocess_runner

    # -- transport -------------------------------------------------------------

    def _ssh(self, *remote: str) -> str:
        args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "StrictHostKeyChecking=accept-new"]
        if self._key:
            args += ["-i", self._key]
        args += [f"{self._user}@{self._host}", *remote]
        rc, out = self._run(args)
        if rc != 0:
            raise WifiApError(f"ssh {self._user}@{self._host} {' '.join(remote)!r} → rc={rc} : {out}")
        return out

    # -- état ------------------------------------------------------------------

    def is_active(self) -> bool:
        """`systemctl is-active` rend 0 si actif, 3 si inactif : les deux sont
        des réponses valides, pas des erreurs de transport."""
        args = ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=10",
                "-o", "StrictHostKeyChecking=accept-new"]
        if self._key:
            args += ["-i", self._key]
        args += [f"{self._user}@{self._host}", "systemctl", "is-active", self._service]
        rc, out = self._run(args)
        if out.strip() in ("active", "activating"):
            return True
        if out.strip() in ("inactive", "failed", "deactivating", "unknown"):
            return False
        raise WifiApError(f"is-active {self._service} : rc={rc}, sortie {out!r}")

    def idn(self) -> str:
        return self._ssh("hostname", "&&", "hostapd", "-v", "2>&1", "|", "head", "-1")

    # -- actions ---------------------------------------------------------------

    def stop(self, settle_s: float = 2.0) -> None:
        """Coupe l'AP : la prise perd le réseau (DISCONNECTED, retries, puis
        ERROR_WIFI_CONN_LOST après MAX_ASSOC_RETRIES)."""
        self._ssh("sudo", "systemctl", "stop", self._service)
        time.sleep(settle_s)
        if self.is_active():
            raise WifiApError(f"{self._service} toujours actif après stop")

    def start(self, settle_s: float = 3.0) -> None:
        self._ssh("sudo", "systemctl", "start", self._service)
        time.sleep(settle_s)
        if not self.is_active():
            raise WifiApError(f"{self._service} inactif après start")

    def outage(self, duration_s: float) -> None:
        """Coupure franche de l'AP pendant ``duration_s`` puis retour."""
        self.stop()
        try:
            time.sleep(duration_s)
        finally:
            self.start()
