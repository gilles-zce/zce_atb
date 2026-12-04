"""État serveur de la matrice : API de gestion de la factory-app et Docker.

L'API de gestion (``/arm``, ``/wifi-config``, ``/pool-status``) est celle
de l'opérateur, liée au port local 8080. Deux manipulations n'ont pas
d'API et passent par la base SQLite du conteneur, **sur un banc de test
seulement** :

- oublier l'affectation d'une MAC : la factory-app sert une MAC connue en
  rejeu idempotent avant même de regarder la fenêtre armée, donc une carte
  déjà réclamée n'est jamais refusée ni « neuve » ;
- vider le pool : les uuid disponibles sont retirés et le conteneur mock
  arrêté, pour que le réapprovisionnement échoue (``POOL_EMPTY``).
"""

from __future__ import annotations

import datetime as _dt
import http.client
import json
import subprocess
import urllib.error
import urllib.request

from .config import BootstrapConfig

_DB = "/data/factory.db"


class StationError(RuntimeError):
    pass


class FactoryStation:
    def __init__(self, cfg: BootstrapConfig) -> None:
        self.cfg = cfg

    # -- API de gestion ---------------------------------------------------------

    def _call(self, method: str, path: str, body: dict | None = None) -> dict:
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(self.cfg.mgmt_url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=10) as resp:
                text = resp.read().decode()
        except urllib.error.HTTPError as exc:
            raise StationError(f"{method} {path} -> {exc.code} {exc.read().decode()[:200]}") from exc
        except urllib.error.URLError as exc:
            raise StationError(f"{method} {path} : station injoignable ({exc.reason})") from exc
        except (http.client.HTTPException, OSError) as exc:
            # Juste après `docker start` du proxy, le port publié accepte la
            # connexion avant que nginx réponde : coupure sans réponse
            # (RemoteDisconnected, vu le 2026-12-03 sur la ligne 4c).
            raise StationError(f"{method} {path} : station pas prête ({type(exc).__name__})") from exc
        return json.loads(text) if text else {}

    def pool_status(self) -> dict:
        return self._call("GET", "/pool-status")

    def arm(self, count: int | None = None) -> None:
        self._call("POST", "/arm", {"model": self.cfg.model, "count": count or self.cfg.arm_count})

    def disarm(self) -> None:
        self._call("DELETE", "/arm")

    def set_wifi(self, ssid: str, password: str) -> None:
        self._call("PUT", "/wifi-config", {"ssid": ssid, "password": password})

    def restore_wifi(self) -> None:
        self.set_wifi(self.cfg.floor_ssid, self.cfg.floor_password)

    # -- base de la factory-app (banc seulement) ---------------------------------

    def _sql(self, statement: str, params: tuple = ()) -> int:
        script = ("import sqlite3,sys,json;c=sqlite3.connect(sys.argv[1]);"
                  "n=c.execute(sys.argv[2],json.loads(sys.argv[3])).rowcount;c.commit();print(n)")
        out = docker("exec", self.cfg.containers.factory_app, "python3", "-c", script, _DB,
                     statement, json.dumps(list(params)))
        return int(out.strip() or 0)

    def forget_mac(self, mac: str) -> int:
        return self._sql("DELETE FROM assignments WHERE mac = ?", (mac.upper(),))

    def retire_pool(self) -> int:
        return self._sql("UPDATE pool SET state = 'retired' WHERE state = 'unassigned'")

    # -- journal de la factory-app ----------------------------------------------

    @staticmethod
    def now() -> str:
        return _dt.datetime.now(_dt.UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    def claim_requests(self, since: str) -> list[str]:
        """Lignes d'accès ``POST /claim`` depuis l'instant ``since`` (UTC)."""
        out = docker("logs", "--since", since, self.cfg.containers.factory_app, merge_stderr=True)
        return [ln for ln in out.splitlines() if '"POST /claim' in ln]


# -- Docker -----------------------------------------------------------------------

def docker(*args: str, merge_stderr: bool = False) -> str:
    proc = subprocess.run(["docker", *args], capture_output=True, text=True, timeout=60,
                          encoding="utf-8", errors="replace")
    if proc.returncode != 0:
        raise StationError(f"docker {' '.join(args[:2])} en échec : {proc.stderr.strip()[:300]}")
    return proc.stdout + (proc.stderr if merge_stderr else "")


class MockControl:
    """Défauts injectables et images du mock enrichi (secure_firmware_delivery,
    mock-upstream/mock_matrix.py). Le mock ne publie aucun port : on passe
    par ``docker exec`` sur le réseau interne, que le proxy ne relaie pas."""

    def __init__(self, cfg: BootstrapConfig) -> None:
        self.name = cfg.containers.mock

    def _faults(self, method: str, body: dict | None = None) -> dict:
        script = ("import json,sys,urllib.request as u;"
                  "d=sys.argv[2].encode() if sys.argv[2] else None;"
                  "r=u.Request('http://127.0.0.1:8001/mock/faults',data=d,method=sys.argv[1],"
                  "headers={'Content-Type':'application/json'});"
                  "print(u.urlopen(r,timeout=5).read().decode())")
        out = docker("exec", self.name, "python3", "-c", script, method,
                     json.dumps(body) if body is not None else "")
        return json.loads(out)

    def supported(self) -> bool:
        try:
            self._faults("GET")
            return True
        except (StationError, ValueError):
            return False

    def set(self, **faults) -> dict:
        return self._faults("POST", faults)

    def reset(self) -> dict:
        return self._faults("DELETE")

    def upload(self, image, name: str) -> None:
        docker("cp", str(image), f"{self.name}:/payloads/{name}")

    def log_lines(self, since: str, needle: str) -> list[str]:
        out = docker("logs", "--since", since, self.name, merge_stderr=True)
        return [ln for ln in out.splitlines() if needle in ln]


def container_running(name: str) -> bool:
    try:
        return docker("inspect", "-f", "{{.State.Running}}", name).strip() == "true"
    except StationError:
        return False


def stop(name: str) -> None:
    docker("stop", name)


def start(name: str) -> None:
    docker("start", name)
