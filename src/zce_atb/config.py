"""Configuration de poste : un YAML par banc, validé au chargement.

Même philosophie que production_bench (config.*.yaml) : tout ce qui varie
d'un poste à l'autre (ports COM, adresses VISA, sérial du DUT, tolérances)
vit ici, rien dans le code. Le chemin vient de ZCE_ATB_CONFIG ou, à défaut,
de config/station.yaml à la racine du dépôt.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CONFIG = REPO_ROOT / "config" / "station.yaml"

PRODUCTS = ("zce", "wattel_em", "ocpp")


class StationConfigError(RuntimeError):
    """Configuration de poste absente ou invalide : on refuse de démarrer."""


@dataclass(frozen=True)
class DutConfig:
    serial: str                 # ex. ZCE-GE-f96dc3ee76ab4291a3 (modèle en majuscules, D9)
    log_port: str | None = None # console de LOGS optionnelle (ex. COM19) ; None = banc sans console
    ble_address: str | None = None   # MAC du service CLI BLE ; None = scan par ble_name
    ble_name: str = "zce-cli"        # nom annoncé par le service CLI (production_bench)
    baudrate: int = 115200
    cli_profile: str = "internal"
    expected_version: str | None = None   # si renseigné, vérifié par test_version


@dataclass(frozen=True)
class HarnessConfig:
    services: tuple[str, ...] = ("broker", "observer", "commands")


@dataclass(frozen=True)
class Timeouts:
    boot_s: float = 40.0
    broker_connect_s: float = 90.0      # Wi-Fi + SNTP + MQTT, généreux à dessein
    ws_reconnect_s: float = 20.0        # ~10 s nominal après retour du serveur
    command_ack_s: float = 5.0


@dataclass(frozen=True)
class Instruments:
    """Adresses VISA (phase 2). None = instrument absent de ce poste ;
    les tests marqués `instruments` sont alors sautés."""
    asr2100: str | None = None          # ex. ASRL4::INSTR (USB-CDC) ou TCPIP0::…::INSTR
    npa701: str | None = None
    # Garde-fous ASR : enveloppe de tension du banc, et autorisation explicite
    # de piloter la SORTIE (coupures secteur §6, cycles ON/OFF) — à n'activer
    # que lorsque la prise sous test est effectivement alimentée par l'ASR.
    asr_max_voltage_v: float = 270.0
    asr_output_control: bool = False
    asr_nominal_voltage_v: float = 230.0
    asr_nominal_frequency_hz: float = 50.0
    asr_current_limit_a: float = 3.0      # charge 210 ohm = 1,1 A ; marge inrush
    npa_current_invert: bool = False      # bornes courant du NPA cablees a l'envers
    # §9 EM — suivi de tension et déclenchements par seuils Tuya (DP18).
    voltage_sweep_v: tuple[float, ...] = (200.0, 230.0, 250.0)
    tuya_thresholds: bool = False         # autorise la réécriture TEMPORAIRE des seuils du MCU
    ov_test_threshold_v: int = 245        # surtension : seuil abaissé, puis ASR à ov_drive_v
    ov_drive_v: float = 250.0
    uv_test_threshold_v: int = 215        # sous-tension : seuil relevé, puis ASR à uv_drive_v
    uv_drive_v: float = 205.0


@dataclass(frozen=True)
class Tolerances:
    """Écarts admis entre la télémétrie du DUT et la référence NPA701."""
    voltage_v: float = 2.0
    current_a: float = 0.5
    power_w: float = 5.0


@dataclass(frozen=True)
class WifiApConfig:
    """Point d'accès pilotable (§5.4) : hostapd sur le SBC du banc, par SSH.
    host=None → pas d'AP pilotable sur ce poste, tests `wifi` sautés."""
    host: str | None = None             # ex. zce-bench-sbc.local ou 192.168.1.50
    user: str = "zce"
    key: str | None = None              # chemin de la clé privée ; None = agent / clé par défaut
    service: str = "hostapd"
    outage_s: float = 120.0             # > MAX_ASSOC_RETRIES × backoff : ERROR_WIFI_CONN_LOST levé


@dataclass(frozen=True)
class ReportConfig:
    """Fiche d'exécution et rapport de passe (zce_atb.report)."""
    firmware_workspace: str | None = None   # dépôt firmware : `west list`, HEAD, modèle xlsx dans docs/
    template_xlsx: str | None = None        # modèle de fiche ; défaut : <workspace>/docs/functional_smoke_test_plan.xlsx
    build_profile: str = "debug"
    wifi_ssid: str | None = None
    tester: str | None = None               # None = utilisateur du poste
    bench_name: str = "Banc de test ZCE"
    copy_to_docs: bool = False              # copie de la fiche dans <workspace>/docs/ (convention manuelle)


@dataclass(frozen=True)
class StationConfig:
    product: str
    dut: DutConfig
    lan_ip: str | None = None           # None = détection automatique (em_mqtt)
    harness: HarnessConfig = field(default_factory=HarnessConfig)
    timeouts: Timeouts = field(default_factory=Timeouts)
    instruments: Instruments = field(default_factory=Instruments)
    tolerances: Tolerances = field(default_factory=Tolerances)
    wifi_ap: WifiApConfig = field(default_factory=WifiApConfig)
    report: ReportConfig = field(default_factory=ReportConfig)
    log_dir: Path = REPO_ROOT / "log"


def _instruments(raw: dict) -> Instruments:
    raw = dict(raw)
    if "voltage_sweep_v" in raw:
        raw["voltage_sweep_v"] = tuple(float(v) for v in raw["voltage_sweep_v"])
    return Instruments(**raw)


def load_station(path: str | Path | None = None) -> StationConfig:
    path = Path(path or os.environ.get("ZCE_ATB_CONFIG", DEFAULT_CONFIG))
    if not path.is_file():
        raise StationConfigError(
            f"Configuration de poste introuvable : {path}\n"
            f"Copier config/station.example.yaml vers {DEFAULT_CONFIG} et l'adapter, "
            f"ou pointer ZCE_ATB_CONFIG vers le fichier du poste."
        )
    raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    try:
        product = raw["product"]
        if product not in PRODUCTS:
            raise StationConfigError(f"product={product!r} inconnu (attendu : {PRODUCTS})")
        dut = DutConfig(**raw["dut"])
        harness = HarnessConfig(services=tuple(raw.get("harness", {}).get("services",
                                                                          HarnessConfig().services)))
        return StationConfig(
            product=product,
            dut=dut,
            lan_ip=raw.get("lan_ip"),
            harness=harness,
            timeouts=Timeouts(**raw.get("timeouts", {})),
            instruments=_instruments(raw.get("instruments", {}) or {}),
            tolerances=Tolerances(**raw.get("tolerances", {})),
            wifi_ap=WifiApConfig(**(raw.get("wifi_ap", {}) or {})),
            report=ReportConfig(**(raw.get("report", {}) or {})),
        )
    except (KeyError, TypeError) as exc:
        raise StationConfigError(f"{path} : clé manquante ou invalide ({exc})") from exc
