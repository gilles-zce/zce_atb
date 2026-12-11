"""Section ``bootstrap:`` de la configuration de poste.

Indépendante de la section ``dut:`` (la prise sous test du tronc commun) :
un poste peut ne déclarer que l'une des deux. Le mot de passe du Wi-Fi
atelier ne doit pas être écrit dans un fichier versionné : il vient de la
configuration locale (station.yaml, non versionné) ou de la variable
d'environnement ``ZCE_ATB_FLOOR_PSK``.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from ..config import DEFAULT_CONFIG, StationConfigError


@dataclass(frozen=True)
class Partitions:
    """Adresses de la table 16 Mo (N16R8). Sur N8R2, nvs_key est à 0x7E0000."""
    nvs_creds: tuple[int, int] = (0x814000, 0x6000)
    nvs_key: tuple[int, int] = (0x800000, 0x1000)
    nvs: tuple[int, int] = (0x11000, 0x6000)
    otadata: tuple[int, int] = (0x17000, 0x2000)   # effacée : la carte repart sur ota_0 (bootstrap)
    ota_1: tuple[int, int] = (0x410000, 0x1000)    # début de la cible du payload (effacée après refus)


@dataclass(frozen=True)
class FirstBootImages:
    """Images écrites EN CLAIR sur une puce vierge pour le premier démarrage du
    bootloader sécurisé (ordre A : bootloader et table du produit, bootstrap en
    ota_0). Le bootloader chiffre le tout en place et grave les eFuses :
    irréversible, une seule fois par carte (tests/bootstrap/test_first_boot.py)."""
    bootloader: Path
    partition_table: Path
    bootstrap: Path
    # Répétition : carte dont un premier démarrage a déjà gravé la clé et les
    # eFuses de sécurité sans aller au bout (SPI_BOOT_CRYPT_CNT à zéro, flash
    # effacée). Le bootloader réutilise la clé ; seul le compteur est gravé.
    preloaded_key: bool = False
    # Bundle NON sécurisé du banc (bootloader.bin, partition-table.bin,
    # firmware_bootstrap.bin) : sert au contrôle d'alimentation, radio allumée,
    # AVANT l'étape irréversible. Obligatoire sur puce vierge.
    power_check_bundle: Path | None = None


@dataclass(frozen=True)
class Containers:
    factory_app: str = "zce-factory-app"
    proxy: str = "zce-proxy"
    mock: str = "zce-mock-upstream"


@dataclass(frozen=True)
class BootstrapTimeouts:
    boot_s: float = 20.0            # reset -> BOOT|OK|FAIL
    claim_s: float = 30.0           # Wi-Fi bootstrap + /claim
    stage_s: float = 60.0           # une étape P1..P4 (SNTP compris : jusqu'à 15 s)
    unreachable_s: float = 150.0    # 5 x (15 s de connexion + 5 s) : ligne 4c
    floor_wifi_s: float = 60.0      # 5 reconnexions au Wi-Fi atelier : ligne 4b
    payload_s: float = 180.0        # téléchargement et installation de l'image produit (P6)
    identity_s: float = 120.0       # 5 tentatives /identity/issue : ligne 7
    product_boot_s: float = 30.0    # DONE -> boot du firmware produit
    product_check_s: float = 120.0  # firmware produit : Wi-Fi + SNTP -> contrôle de l'identité
    ott_ttl_s: int = 20             # TTL imposé au mock pour la ligne 6 (au lieu de 5 min)


@dataclass(frozen=True)
class BootstrapConfig:
    port: str                               # port série de la carte (ex. COM7)
    prod_url: str                           # proxy, zone appareils : http://<IP_LAN>:8000
    root_ca: Path                           # ancre de l'image dorée (test-pki du proxy en phase 1)
    floor_ssid: str                         # Wi-Fi atelier rétabli après la ligne 4b
    floor_password: str
    chip: str = "esp32s3"
    baudrate: int = 115200
    gateway_url: str | None = None          # None = https://<hôte de prod_url>:9443
    mgmt_url: str = "http://127.0.0.1:8080"
    model: str = "WE"                       # modèle armé
    arm_count: int = 5
    mac: str | None = None                  # None = lue par esptool en début de session
    expected_fw: str | None = None          # ex. "2.1.0" ; vérifié sur BOOT|OK
    bad_floor_ssid: str = "ZCE-ATB-NO-SUCH-AP"   # ligne 4b : SSID inexistant par défaut,
    bad_floor_password: str = "wrong-password-0"  # ou un second AP réel avec un mauvais mot de passe
    stack: str = "mock"                     # mock | authority : ce que l'on attend en P4
    flash_encryption: str = "none"          # none | development : état de chiffrement de flash ATTENDU de
                                            # la carte (vérifié par les eFuses en début de session)
    payload_image: Path | None = None       # image produit du modèle armé (lignes 1, 2, reprises de 7, 9, 9d)
    payload_secure: bool = False            # image compilée avec CONFIG_NVS_ENCRYPTION (donc chiffrement de
                                            # flash) : le produit ouvre nvs_creds scellée. False : il doit la
                                            # REFUSER (garde-fou storage.c), seul cas possible sans phase 3
    wrong_image: Path | None = None         # image valide d'un AUTRE produit (ligne 9), ex. firmware_bootstrap.bin
    renewal_image: Path | None = None       # image produit de TEST : NVS chiffrée, chiffrement de flash
                                            # configuré, contrôle au démarrage coupé ; renouvellement réel
    first_boot: FirstBootImages | None = None  # None : test de premier démarrage sauté
    partitions: Partitions = field(default_factory=Partitions)
    containers: Containers = field(default_factory=Containers)
    timeouts: BootstrapTimeouts = field(default_factory=BootstrapTimeouts)


def _pair(raw, default):
    if raw is None:
        return default
    return (int(str(raw[0]), 0), int(str(raw[1]), 0))


def load_bootstrap(path: str | Path | None = None) -> BootstrapConfig | None:
    """Section ``bootstrap:`` du fichier de poste, ou None si absente."""
    path = Path(path or os.environ.get("ZCE_ATB_CONFIG", DEFAULT_CONFIG))
    if not path.is_file():
        return None
    raw = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("bootstrap")
    if not raw:
        return None
    raw = dict(raw)
    try:
        password = raw.pop("floor_password", None) or os.environ.get("ZCE_ATB_FLOOR_PSK")
        if not password:
            raise StationConfigError(
                "bootstrap.floor_password absent : le renseigner dans station.yaml (non versionné) "
                "ou dans la variable ZCE_ATB_FLOOR_PSK")
        parts = raw.pop("partitions", None) or {}
        partitions = Partitions(
            nvs_creds=_pair(parts.get("nvs_creds"), Partitions.nvs_creds),
            nvs_key=_pair(parts.get("nvs_key"), Partitions.nvs_key),
            nvs=_pair(parts.get("nvs"), Partitions.nvs),
            otadata=_pair(parts.get("otadata"), Partitions.otadata),
            ota_1=_pair(parts.get("ota_1"), Partitions.ota_1),
        )
        for key in ("payload_image", "wrong_image", "renewal_image"):
            if raw.get(key):
                raw[key] = Path(raw[key])
        first = raw.pop("first_boot", None)
        first_boot = None
        if first:
            first = dict(first)
            preloaded = bool(first.pop("preloaded_key", False))
            first_boot = FirstBootImages(**{k: Path(v) for k, v in first.items()},
                                         preloaded_key=preloaded)
        cfg = BootstrapConfig(
            floor_password=password,
            first_boot=first_boot,
            root_ca=Path(raw.pop("root_ca")),
            partitions=partitions,
            containers=Containers(**(raw.pop("containers", None) or {})),
            timeouts=BootstrapTimeouts(**(raw.pop("timeouts", None) or {})),
            **raw,
        )
    except (KeyError, TypeError) as exc:
        raise StationConfigError(f"{path} : section bootstrap invalide ({exc})") from exc
    if cfg.flash_encryption not in ("none", "development"):
        raise StationConfigError(f"bootstrap.flash_encryption={cfg.flash_encryption!r} "
                                 f"(attendu : none | development ; le mode Release ne se reflashe plus)")
    if cfg.stack not in ("mock", "authority"):
        raise StationConfigError(f"bootstrap.stack={cfg.stack!r} (attendu : mock | authority)")
    if not cfg.root_ca.is_file():
        raise StationConfigError(f"bootstrap.root_ca introuvable : {cfg.root_ca}")
    for key in ("payload_image", "wrong_image", "renewal_image"):
        path = getattr(cfg, key)
        if path is not None and not path.is_file():
            raise StationConfigError(f"bootstrap.{key} introuvable : {path}")
    return cfg
