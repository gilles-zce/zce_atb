"""Effacements et image NVS dorée, par esptool, sans reset de la carte.

Toutes les opérations passent ``--after no_reset`` : la carte reste en
mode téléchargement jusqu'au reset commandé par la console, ce qui donne
au banc le premier boot complet (la leçon de la phase 1 manuelle :
``provision_nvs.py --port`` redémarrait la carte, qui réclamait avant que
l'état serveur soit prêt).

L'image dorée est produite ici, avec le générateur NVS installé dans
l'environnement (paquet ``esp-idf-nvs-partition-gen``), sans environnement
ESP-IDF : mêmes clés que ``firmware_bootstrap/scripts/provision_nvs.py``.
"""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path
from urllib.parse import urlparse

from .config import BootstrapConfig


class FlashError(RuntimeError):
    pass


def default_gateway(prod_url: str) -> str:
    return f"https://{urlparse(prod_url).hostname}:9443"


def build_golden(cfg: BootstrapConfig, workdir: Path) -> Path:
    """Image NVS « provision » non réclamée : prod_url, gateway_url, root_ca."""
    workdir.mkdir(parents=True, exist_ok=True)
    csv_path, out = workdir / "golden.csv", workdir / "golden.bin"
    with csv_path.open("w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(["key", "type", "encoding", "value"])
        w.writerow(["provision", "namespace", "", ""])
        w.writerow(["prod_url", "data", "string", cfg.prod_url])
        w.writerow(["gateway_url", "data", "string", cfg.gateway_url or default_gateway(cfg.prod_url)])
        w.writerow(["root_ca", "file", "string", str(cfg.root_ca.resolve())])
    _run([sys.executable, "-m", "esp_idf_nvs_partition_gen", "generate", str(csv_path), str(out),
          hex(cfg.partitions.nvs_creds[1])], "génération de l'image dorée")
    return out


class Flasher:
    def __init__(self, cfg: BootstrapConfig) -> None:
        self.cfg = cfg

    def _esptool(self, *args: str, what: str) -> str:
        return _run([sys.executable, "-m", "esptool", "--chip", self.cfg.chip, "-p", self.cfg.port,
                     "--after", "no_reset", *args], what)

    def read_mac(self) -> str:
        out = self._esptool("read_mac", what="lecture de la MAC")
        for line in out.splitlines():
            if line.strip().upper().startswith("MAC:"):
                return line.split(":", 1)[1].strip().upper()
        raise FlashError(f"MAC introuvable dans la sortie d'esptool :\n{out}")

    def erase(self, *names: str) -> None:
        # Carte chiffrée (mode Development) : esptool refuse d'effacer tant que
        # --force n'est pas donné (garde-fou contre l'effacement du bootloader).
        # Les régions effacées ici sont des partitions de données du banc.
        force = ("--force",) if self.cfg.flash_encryption == "development" else ()
        for name in names:
            offset, size = getattr(self.cfg.partitions, name)
            self._esptool("erase_region", *force, hex(offset), hex(size), what=f"effacement de {name}")

    def reset_otadata(self, workdir: Path) -> None:
        """La carte repart sur ota_0 (bootstrap). Sans chiffrement de flash, un
        effacement suffit. Avec (mode Development), otadata est une partition
        chiffrée : effacée, le bootloader la lirait déchiffrée, donc illisible,
        et non vierge ; on y écrit l'équivalent d'ota_data_initial.bin (tout à
        0xFF) chiffré par le mode téléchargement (``--encrypt``)."""
        offset, size = self.cfg.partitions.otadata
        if self.cfg.flash_encryption != "development":
            self.erase("otadata")
            return
        blank = workdir / "otadata_initial.bin"
        if not blank.is_file():
            workdir.mkdir(parents=True, exist_ok=True)
            blank.write_bytes(b"\xff" * size)
        self._esptool("write_flash", "--encrypt", hex(offset), str(blank),
                      what="écriture chiffrée d'otadata vierge")

    def write_golden(self, image: Path) -> None:
        offset = self.cfg.partitions.nvs_creds[0]
        self._esptool("write_flash", hex(offset), str(image), what="écriture de l'image dorée")

    def write_blank_chip(self, images, golden: Path) -> None:
        """Puce vierge, ordre du lot : effacement complet, puis bootloader
        sécurisé, table de partitions et bootstrap écrits EN CLAIR, et image
        dorée dans nvs_creds. Les en-têtes d'image sont laissés tels que
        compilés. otadata reste vierge : le bootloader démarre ota_0."""
        self._esptool("erase_flash", what="effacement complet de la puce")
        self._esptool("write_flash", "--flash_mode", "keep", "--flash_freq", "keep",
                      "--flash_size", "keep",
                      "0x0", str(images.bootloader),
                      "0x10000", str(images.partition_table),
                      "0x20000", str(images.bootstrap),
                      hex(self.cfg.partitions.nvs_creds[0]), str(golden),
                      what="écriture en clair du bootloader sécurisé, de la table, du bootstrap "
                           "et de l'image dorée")

    def efuses(self) -> dict[str, dict]:
        """Relevé ``espefuse summary`` (JSON) : nom -> valeur brute et protections.
        Sert à prouver que le bootstrap n'écrit aucun eFuse (Change 10, §2.4)."""
        out = _run([sys.executable, "-m", "espefuse", "--chip", self.cfg.chip, "-p", self.cfg.port,
                    "--after", "no_reset", "summary", "--format", "json"], "relevé des eFuses")
        start = out.find("{")
        if start < 0:
            raise FlashError(f"relevé des eFuses illisible :\n{out[-800:]}")
        raw, _ = json.JSONDecoder().raw_decode(out[start:])
        return {name: {"raw": f.get("raw_value"), "readable": f.get("readable"),
                       "writeable": f.get("writeable")} for name, f in raw.items()}

    def is_blank(self, name: str, workdir: Path) -> bool:
        """Partition entièrement à 0xFF (jamais écrite ou effacée)."""
        data = self.read(name, workdir / f"{name}.bin")
        return data.count(0xFF) == len(data)

    def read(self, name: str, dest: Path) -> bytes:
        offset, size = getattr(self.cfg.partitions, name)
        self._esptool("read_flash", hex(offset), hex(size), str(dest), what=f"lecture de {name}")
        return dest.read_bytes()


def image_product(path: Path) -> str:
    """``esp_app_desc_t.project_name`` d'une image ESP-IDF : le produit qu'elle
    porte, donc le nom sous lequel le mock la sert (<produit>.bin)."""
    head = path.read_bytes()[:0x100]
    if not head or head[0] != 0xE9:
        raise FlashError(f"{path} n'est pas une image ESP-IDF (octet magique {head[:1].hex()})")
    # en-tête d'image (24 o) + en-tête de segment (8 o), puis le descripteur :
    # magic, secure_version, reserv1[2], version[32], project_name[32]
    return head[0x50:0x70].split(b"\0", 1)[0].decode("ascii")


def _run(cmd: list[str], what: str) -> str:
    proc = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
    if proc.returncode != 0:
        raise FlashError(f"{what} en échec (code {proc.returncode}) :\n"
                         f"{(proc.stdout + proc.stderr)[-1500:]}")
    return proc.stdout


def efuse_changes(before: dict[str, dict], after: dict[str, dict]) -> list[str]:
    """Différences entre deux relevés d'eFuses, une ligne par champ changé."""
    out = []
    for name in sorted(set(before) | set(after)):
        if before.get(name) != after.get(name):
            out.append(f"{name}: {before.get(name)} -> {after.get(name)}")
    return out


def flash_encryption_enabled(efuses: dict[str, dict]) -> bool:
    """Chiffrement de flash actif : nombre impair de bits à 1 dans
    SPI_BOOT_CRYPT_CNT (3 bits sur ESP32-S3 : activé, désactivé, réactivé)."""
    field = efuses.get("SPI_BOOT_CRYPT_CNT")
    if field is None or field.get("raw") is None:
        raise FlashError("SPI_BOOT_CRYPT_CNT absent du relevé des eFuses")
    raw = field["raw"]
    value = raw if isinstance(raw, int) else int(str(raw), 0)
    return bin(value).count("1") % 2 == 1
