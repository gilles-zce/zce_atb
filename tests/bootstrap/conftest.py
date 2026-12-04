"""Fixtures de la matrice bootstrap : carte de développement + pile prod-proxy.

La session vérifie d'abord la pile (station joignable, conteneurs démarrés),
lit la MAC de la carte, produit l'image dorée, puis ouvre la console. Après
chaque test, l'état serveur est remis d'aplomb (conteneurs redémarrés,
Wi-Fi atelier rétabli) même si le test a échoué en cours de route.
"""

from __future__ import annotations

import datetime as _dt
import time

import pytest

from zce_atb.bootstrap import station as docker_ctl
from zce_atb.bootstrap.board import Board
from zce_atb.bootstrap.config import BootstrapConfig, load_bootstrap
from zce_atb.bootstrap.console import BoardConsole
from zce_atb.bootstrap.flash import Flasher, build_golden, flash_encryption_enabled, image_product
from zce_atb.bootstrap.station import FactoryStation, MockControl, StationError
from zce_atb.config import REPO_ROOT
from zce_atb.report import _git_head


class Bench:
    """Ce dont un test de la matrice a besoin, en un objet."""

    def __init__(self, cfg: BootstrapConfig, board: Board, station: FactoryStation,
                 mock: MockControl, workdir) -> None:
        self.cfg, self.board, self.station, self.mock = cfg, board, station, mock
        self.console = board.console
        self.workdir = workdir          # lectures de partitions, images
        self.product: str | None = None  # produit de payload_image, servi par le mock enrichi

    @property
    def matrix_mock(self) -> bool:
        return self.board.matrix_mock

    def require_matrix_mock(self) -> None:
        if not self.matrix_mock:
            pytest.skip("mock enrichi requis (secure_firmware_delivery, mock-upstream/mock_matrix.py)")

    def require_product(self) -> str:
        if self.cfg.stack == "mock":
            self.require_matrix_mock()
        if self.product is None:
            pytest.skip("bootstrap.payload_image non renseigné : image produit du modèle armé")
        return self.product

    def wait_stack_ready(self, timeout: float = 30.0) -> None:
        """Après un redémarrage de conteneur : proxy et factory-app répondent,
        et le mock (s'il fait partie de la pile) écoute."""
        deadline = time.monotonic() + timeout
        last = None
        while time.monotonic() < deadline:
            try:
                self.station.pool_status()
                if self.cfg.stack == "mock":
                    docker_ctl.docker("exec", self.cfg.containers.mock, "python3", "-c",
                                      "import urllib.request as u;"
                                      "u.urlopen('http://127.0.0.1:8001/health',timeout=2)")
                return
            except StationError as exc:
                last = exc
                time.sleep(1)
        raise StationError(f"pile non prête après {timeout:.0f} s : {last}")

    def heal(self) -> None:
        names = [self.cfg.containers.proxy, self.cfg.containers.factory_app]
        if self.cfg.stack == "mock":
            names.append(self.cfg.containers.mock)
        restarted = False
        for name in names:
            if not docker_ctl.container_running(name):
                docker_ctl.start(name)
                restarted = True
        if restarted:
            self.wait_stack_ready()
        self.station.restore_wifi()
        if self.matrix_mock:
            self.mock.reset()


@pytest.fixture(scope="session")
def bootstrap_cfg() -> BootstrapConfig:
    cfg = load_bootstrap()
    if cfg is None:
        pytest.skip("pas de section bootstrap: dans la configuration de poste")
    return cfg


@pytest.fixture(scope="session")
def bench(request, bootstrap_cfg: BootstrapConfig):
    cfg = bootstrap_cfg
    station = FactoryStation(cfg)
    missing = [n for n in ([cfg.containers.proxy, cfg.containers.factory_app]
                           + ([cfg.containers.mock] if cfg.stack == "mock" else []))
               if not docker_ctl.container_running(n)]
    if missing:
        pytest.exit(f"conteneur(s) arrêté(s) : {', '.join(missing)}. Démarrer la pile "
                    f"(validation_v2.md, phase 1, point 1). Session abandonnée.", returncode=3)
    try:
        station.pool_status()
        station.restore_wifi()
    except StationError as exc:
        pytest.exit(f"station de gestion injoignable sur {cfg.mgmt_url} : {exc}. Session abandonnée.",
                    returncode=3)

    stamp = _dt.datetime.now().strftime("%Y%m%d-%H%M%S")
    log_dir = REPO_ROOT / "log"
    flasher = Flasher(cfg)
    mac = (cfg.mac or flasher.read_mac()).upper()
    # La carte doit être dans l'état de chiffrement annoncé : sur une carte
    # chiffrée, les lectures brutes de nvs_key changent de sens, et une carte
    # « none » qui serait chiffrée fausserait tout le passage.
    encrypted = flash_encryption_enabled(flasher.efuses())
    if encrypted != (cfg.flash_encryption == "development"):
        pytest.exit(f"carte {mac} : chiffrement de flash {'ACTIF' if encrypted else 'inactif'} "
                    f"(SPI_BOOT_CRYPT_CNT), configuration bootstrap.flash_encryption="
                    f"{cfg.flash_encryption}. Session abandonnée.", returncode=3)
    golden = build_golden(cfg, log_dir / f"{stamp}-bootstrap-golden")
    console = BoardConsole(cfg.port, cfg.baudrate, log_dir / f"{stamp}-bootstrap-{mac.replace(':', '')}.log")
    console.open()
    mock = MockControl(cfg)
    bench = Bench(cfg, Board(cfg, console, flasher, golden, mac), station, mock,
                  log_dir / f"{stamp}-bootstrap-work")
    bench.workdir.mkdir(parents=True, exist_ok=True)
    if cfg.stack == "mock" and mock.supported():
        bench.board.matrix_mock = True
        mock.reset()
        if cfg.payload_image is not None:
            bench.product = image_product(cfg.payload_image)
            mock.upload(cfg.payload_image, f"{bench.product}.bin")
        if cfg.wrong_image is not None:
            mock.upload(cfg.wrong_image, "wrong_product.bin")
    elif cfg.stack == "authority" and cfg.payload_image is not None:
        # L'autorité sert sa propre release : payload_image ne donne que le nom
        # du produit attendu (descripteur d'image), rien n'est téléversé.
        bench.product = image_product(cfg.payload_image)

    collector = request.config._zce_report
    collector.meta.product = "bootstrap"
    collector.meta.serial = f"bootstrap-{mac.replace(':', '')}"
    collector.meta.bench_commit = _git_head(REPO_ROOT)
    collector.meta.markers_expr = request.config.getoption("-m") or ""
    collector.meta.bench_name = (f"Matrice bootstrap ({cfg.stack}"
                                 f"{', mock enrichi' if bench.matrix_mock else ''}"
                                 f"{', flash chiffré (Development)' if encrypted else ''})")
    yield bench
    try:
        bench.heal()
        station.disarm()
    finally:
        console.shutdown()


@pytest.fixture(autouse=True)
def matrix_row(request):
    """Séparateur dans l'archive console, et remise d'aplomb après le test.
    Seuls les tests marqués ``matrix`` ouvrent le banc (les tests de rejeu
    hors carte n'en ont pas besoin)."""
    rows = [r for m in request.node.iter_markers("matrix") for r in m.args]
    if not rows:
        yield
        return
    bench: Bench = request.getfixturevalue("bench")
    bench.console.note(f"{request.node.name} (ligne {', '.join(rows)})")
    yield
    bench.heal()
