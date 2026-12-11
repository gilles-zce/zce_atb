"""Premier démarrage du bootloader sécurisé sur une puce VIERGE (phase 3,
firmware_bootstrap/docs/validation_v2.md §5.2), dans l'ordre du lot (ordre A) :
bootloader sécurisé et table du produit, bootstrap en ota_0 et image dorée
écrits en clair ; au premier reset le bootloader génère la clé, grave les
eFuses, chiffre le flash en place, redémarre, puis le bootstrap provisionne la
carte jusqu'au firmware produit, comme en ligne 1.

IRRÉVERSIBLE : une seule fois par carte. Le test ne se lance que par son
marqueur (``pytest -m first_boot``), jamais avec ``-m bootstrap``, et seulement
si ``bootstrap.first_boot`` est renseigné et la carte vraiment vierge
(``flash_encryption: none``, SPI_BOOT_CRYPT_CNT à zéro, bloc de clé libre).
Mode Development uniquement : la carte reste reflashable (``--encrypt``) et
rejoue ensuite la matrice avec ``flash_encryption: development``.

Les relevés (eFuses, lectures brutes) sont imprimés AVANT les assertions qui
les jugent : sur une carte qu'on ne peut pas rejouer, le constat prime.
"""

from __future__ import annotations

import time
from types import SimpleNamespace

import pytest

from zce_atb.bootstrap.flash import efuse_changes, flash_encryption_enabled

pytestmark = pytest.mark.first_boot

#: Chiffrement en place du bootstrap (~1 Mo), du journal et des partitions de clés.
ENCRYPT_TIMEOUT_S = 240

#: eFuses que le bootloader sécurisé du produit grave à son premier démarrage
#: (ESP-IDF 5.4, flash_encrypt.c et esp32s3/flash_encryption_secure_features.c,
#: avec la configuration de build_p3dev : AES-128, mode Development,
#: UART_BOOTLOADER_ALLOW_ENC=y, pas de Secure Boot, JTAG non conservé).
EXPECTED_BURNT = {
    "SPI_BOOT_CRYPT_CNT",      # 0b001 : chiffrement actif, 2 bascules restantes
    "KEY_PURPOSE_0",           # XTS_AES_128_KEY
    "BLOCK_KEY0",              # la clé, générée dans la puce
    "RD_DIS",                  # clé illisible par logiciel
    "WR_DIS",                  # clé et usage protégés en écriture
    "DIS_DOWNLOAD_ICACHE",
    "DIS_DOWNLOAD_DCACHE",
    "DIS_PAD_JTAG",             # HARD_DIS_JTAG dans ESP-IDF
    "DIS_USB_JTAG",
    "DIS_DIRECT_BOOT",
}
#: Ce qui doit rester intact en mode Development (le Release les grave).
MUST_STAY = ("DIS_DOWNLOAD_MANUAL_ENCRYPT", "DIS_DOWNLOAD_MODE", "ENABLE_SECURITY_DOWNLOAD",
             "SECURE_BOOT_EN")
KEY_PURPOSE_XTS_AES_128 = 4


#: Durée d'observation de la radio après la connexion Wi-Fi (émissions du claim).
POWER_HOLD_S = 10


def _power_check(bench, before: dict) -> None:
    """La carte tient-elle l'appel de courant de la radio ? Vu le 2026-12-11 :
    une carte du même modèle redémarrait en boucle (sous-tension) à la
    calibration RF. Une telle chute pendant le chiffrement en place serait
    irrécupérable, donc on la cherche AVANT, avec le bundle non sécurisé du
    banc : ni ce bootloader ni le bootstrap n'écrivent d'eFuse (vérifié par un
    relevé), et la fenêtre de claim reste fermée (refus 403, rien n'est lié)."""
    cfg, flasher = bench.cfg, bench.board.flasher
    bundle = cfg.first_boot.power_check_bundle
    images = SimpleNamespace(bootloader=bundle / "bootloader.bin",
                             partition_table=bundle / "partition-table.bin",
                             bootstrap=bundle / "firmware_bootstrap.bin")
    for image in vars(images).values():
        assert image.is_file(), f"image absente : {image}"
    assert b"flash_encrypt" not in images.bootloader.read_bytes(), (
        f"{images.bootloader} contient le chiffrement de flash : ce n'est pas le bundle non sécurisé")
    bench.station.forget_mac(bench.board.mac)
    bench.station.disarm()
    with bench.console.released():
        flasher.write_blank_chip(images, bench.board.golden)
    mark = bench.console.reset()
    bench.console.wait_text(r"wifi_connect: connected to ", bench.board.t.boot_s + 40, mark)
    bench.console.wait_marker("BOOT", "FAIL", bench.board.t.claim_s, mark, cause="CLAIM_REFUSED")
    time.sleep(POWER_HOLD_S)
    lines = [ln.text for ln in bench.console.lines(mark)]
    resets = [t for t in lines if "rst:0x" in t]
    brownouts = [t for t in lines if "Brownout" in t]
    print(f"contrôle d'alimentation : {len(resets)} démarrage(s), {len(brownouts)} sous-tension(s), "
          f"radio connectée")
    assert not brownouts, "sous-tension à l'allumage de la radio : carte ou alimentation à écarter"
    assert len(resets) == 1, f"{len(resets)} démarrages pendant le contrôle (1 attendu) : alimentation instable"
    with bench.console.released():
        after = flasher.efuses()
    changed = efuse_changes(before, after)
    assert not changed, "eFuses modifiés par le contrôle d'alimentation :\n" + "\n".join(changed)


def _raw(efuses: dict, name: str) -> int:
    raw = efuses[name]["raw"]
    return raw if isinstance(raw, int) else int(str(raw), 0)


@pytest.mark.matrix("1 (puce vierge)")
def test_row1_first_secure_boot_on_blank_chip(bench):
    cfg = bench.cfg
    if cfg.first_boot is None:
        pytest.skip("bootstrap.first_boot non renseigné (bootloader, partition_table, bootstrap)")
    if cfg.flash_encryption != "none":
        pytest.skip("premier démarrage : bootstrap.flash_encryption doit valoir none (puce vierge)")
    product = bench.require_product()
    flasher, work = bench.board.flasher, bench.workdir
    for image in (cfg.first_boot.bootloader, cfg.first_boot.partition_table, cfg.first_boot.bootstrap):
        assert image.is_file(), f"image absente : {image}"

    # -- garde-fous : la puce doit être vierge, rien n'est écrit sinon -------------------
    with bench.console.released():
        before = flasher.efuses()
    preloaded = cfg.first_boot.preloaded_key
    assert not flash_encryption_enabled(before), "SPI_BOOT_CRYPT_CNT déjà gravé : carte non vierge"
    if preloaded:
        # Répétition : clé et eFuses de sécurité déjà gravés par un premier
        # démarrage interrompu ; le bootloader exige une clé protégée.
        assert _raw(before, "KEY_PURPOSE_0") == KEY_PURPOSE_XTS_AES_128, (
            "first_boot.preloaded_key annoncé, mais le bloc 0 ne porte pas de clé XTS_AES_128")
        assert not before["BLOCK_KEY0"]["readable"] and not before["BLOCK_KEY0"]["writeable"], (
            "clé du bloc 0 non protégée : le bootloader la refuserait")
    else:
        assert _raw(before, "KEY_PURPOSE_0") == 0, (
            "bloc de clé 0 déjà attribué : carte non vierge (first_boot.preloaded_key pour une répétition)")
    for name in MUST_STAY:
        assert _raw(before, name) == 0, f"{name} déjà gravé : carte non vierge"

    # -- la carte tient-elle la radio ? Obligatoire sur puce vierge, avant l'irréversible --
    if not preloaded:
        assert cfg.first_boot.power_check_bundle is not None, (
            "first_boot.power_check_bundle obligatoire sur puce vierge (contrôle d'alimentation)")
    if cfg.first_boot.power_check_bundle is not None:
        _power_check(bench, before)

    # -- état serveur prêt, puis écriture en clair dans l'ordre du lot --------------------
    bench.station.forget_mac(bench.board.mac)
    bench.station.arm()
    since = bench.station.now()
    with bench.console.released():
        flasher.write_blank_chip(cfg.first_boot, bench.board.golden)
    mark = bench.console.reset()

    # -- premier démarrage : clé, eFuses, chiffrement en place, redémarrage ---------------
    bench.console.wait_text(r"Using pre-loaded flash encryption key in efuse" if preloaded
                            else r"Generating new flash encryption key", 30, mark)
    bench.console.wait_text(r"bootloader encrypted successfully", ENCRYPT_TIMEOUT_S, mark)
    bench.console.wait_text(r"partition table encrypted and loaded successfully", ENCRYPT_TIMEOUT_S, mark)
    done = bench.console.wait_text(r"Flash encryption completed", ENCRYPT_TIMEOUT_S, mark)
    bench.console.wait_text(r"flash encryption is enabled \(\d plaintext flashes left\)", 30, mark)
    print(f"chiffrement en place terminé : « {done.text.strip()} »")

    # -- le bootstrap enchaîne sur le flash chiffré : ligne 1 -----------------------------
    bench.board.expect_boot(mark)
    claim = bench.board.expect_claim(mark)
    bench.board.expect_through_p3(mark)
    bench.board.expect_stage_b(mark)
    bench.console.wait_text(r"nvs_key=written", bench.board.t.stage_s, mark)
    until = bench.board.expect_identity(mark)
    product_boot = bench.board.expect_stage_c(mark, product)
    product_check = bench.board.observe_product(product_boot)
    claims = len(bench.station.claim_requests(since))

    # -- relevés, imprimés avant d'être jugés ---------------------------------------------
    with bench.console.released():
        after = flasher.efuses()
        key_page = flasher.read("nvs_key", work / "nvs_key.bin")
        creds = flasher.read("nvs_creds", work / "nvs_creds.bin")
    changes = efuse_changes(before, after)
    changed = {line.split(":", 1)[0] for line in changes}
    print(f"{claim.serial} -> {product}, identité jusqu'au {until} ; {product_check}")
    print(f"eFuses changés par le premier démarrage ({len(changed)}) :\n" + "\n".join(changes))

    assert claims == 1, f"{claims} claims côté proxy, 1 attendu"
    assert flash_encryption_enabled(after), "SPI_BOOT_CRYPT_CNT non gravé après le premier démarrage"
    assert _raw(after, "SPI_BOOT_CRYPT_CNT") == 0b001, "compteur de chiffrement différent de 0b001"
    assert _raw(after, "KEY_PURPOSE_0") == KEY_PURPOSE_XTS_AES_128, "usage du bloc 0 différent de XTS_AES_128_KEY"
    for name in MUST_STAY:
        assert _raw(after, name) == 0, f"{name} gravé : ce n'est plus le mode Development"
    assert after["SPI_BOOT_CRYPT_CNT"]["writeable"], "compteur protégé en écriture : plus de reflashage"
    expected = {"SPI_BOOT_CRYPT_CNT"} if preloaded else EXPECTED_BURNT
    missing, extra = expected - changed, changed - expected
    assert not missing, f"eFuses attendus non gravés : {sorted(missing)}"
    assert not extra, f"eFuses changés hors de la liste attendue : {sorted(extra)}"
    assert key_page.count(0xFF) != len(key_page), "nvs_key vierge après P5"
    assert b"provision" not in creds and b"BEGIN CERTIFICATE" not in creds, "nvs_creds lisible en clair"
