"""Matrice bootstrap, phase 2 contre le mock enrichi (mock_matrix.py).

Le mock enrichi signe la CSR (P4 aboutit), répond l'uuid du claim, émet
l'identité de production et sert l'image produit ; ses défauts injectables
(``/mock/faults``) produisent les cas d'erreur. Ce qui reste propre à une
vraie autorité (séquestre Vault réel, certificats step-ca) se valide par une
passe courte des lignes 1 et 2 contre ``local-server`` : ``stack: authority``.

Tests sautés sans mock enrichi, et ceux qui vont jusqu'au firmware produit
sans ``payload_image``.
"""

from __future__ import annotations

import datetime
import hashlib
import re
import zlib

import pytest

from zce_atb.bootstrap.flash import efuse_changes, image_product

pytestmark = pytest.mark.bootstrap

UNTIL = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z$")


def _armed_fresh(bench):
    """MAC inconnue, fenêtre armée, carte neuve : renvoie (repère, instant UTC)."""
    bench.station.forget_mac(bench.board.mac)
    bench.station.arm()
    since = bench.station.now()
    return bench.board.fresh(), since


def _until_p3(bench, mark):
    bench.board.expect_boot(mark)
    claim = bench.board.expect_claim(mark)
    bench.board.expect_through_p3(mark)
    return claim


def _mock_key(uuid: str) -> bytes:
    return hashlib.sha512(b"zce-mock-kms|" + uuid.encode()).digest()


def _assert_unsealed(bench) -> None:
    """Critères « avant Stage B » : nvs_key vierge, nvs_creds encore en clair."""
    flasher, work = bench.board.flasher, bench.workdir
    with bench.console.released():
        assert flasher.is_blank("nvs_key", work), "nvs_key écrite alors que P5 n'a pas commencé"
        creds = flasher.read("nvs_creds", work / "nvs_creds.bin")
    assert b"provision" in creds, "nvs_creds n'est plus en clair"


@pytest.mark.matrix("1")
def test_row1_full_to_product(bench):
    """Une carte neuve va jusqu'au firmware produit. Contrôles : la clé posée
    est celle du séquestre, nvs_creds est illisible en brut, aucun eFuse n'a
    changé (Change 10 : le bootstrap n'en écrit aucun, §2.4), et côté produit :
    image sécurisée (payload_secure) -> il ouvre nvs_creds et juge son identité
    valide ~1 an (§4.3 point 3, phase 3 : le chiffrement NVS du produit exige le
    chiffrement de flash) ; image non sécurisée -> son garde-fou refuse
    d'ouvrir les partitions en clair."""
    product = bench.require_product()
    flasher, work = bench.board.flasher, bench.workdir
    with bench.console.released():
        efuses_before = flasher.efuses()
    mark, since = _armed_fresh(bench)
    claim = _until_p3(bench, mark)
    bench.board.expect_stage_b(mark)
    until = bench.board.expect_identity(mark)
    assert UNTIL.match(until), f"until={until} : format prodid normalisé attendu (…Z)"
    product_boot = bench.board.expect_stage_c(mark, product)
    if not bench.matrix_mock:
        product_check = bench.board.observe_product(product_boot)
    elif bench.cfg.payload_secure:
        # Identité lue (unité déjà scellée et appairée) ou mode production (cas
        # d'une carte neuve) ; le refus du garde-fou serait une image non sécurisée.
        product_check = bench.board.observe_product(product_boot)
        assert product_check.startswith("image sécurisée"), product_check
    else:
        bench.board.expect_product_refuses_clear(product_boot)
        product_check = "image produit non chiffrée : garde-fou du produit vérifié (refus en clair)"
    assert len(bench.station.claim_requests(since)) == 1

    with bench.console.released():
        key_page = flasher.read("nvs_key", work / "nvs_key.bin")
        creds = flasher.read("nvs_creds", work / "nvs_creds.bin")
        efuses_after = flasher.efuses()
    if bench.cfg.flash_encryption == "development":
        # nvs_key est chiffrée par le flash : la lecture brute ne doit montrer
        # ni une page vierge ni la clé en clair (comparaison impossible).
        assert key_page.count(0xFF) != len(key_page), "nvs_key vierge après P5"
        assert _mock_key(claim.uuid) not in key_page, "clé NVS lisible en clair sur une carte chiffrée"
    elif not bench.matrix_mock:
        # Autorité réelle : la clé séquestrée nous est inconnue. On vérifie la
        # forme de la page (clé de 64 octets non triviale, CRC32 IDF valide).
        key = key_page[:64]
        assert key not in (b"\xff" * 64, b"\x00" * 64), "nvs_key vierge après P5"
        crc = zlib.crc32(key, 0xFFFFFFFF).to_bytes(4, "little")
        assert key_page[64:68] == crc, "CRC32 de la page nvs_key invalide"
    else:
        assert key_page[:64] == _mock_key(claim.uuid), "nvs_key ne porte pas la clé séquestrée de l'uuid"
    assert b"provision" not in creds and b"BEGIN CERTIFICATE" not in creds, "nvs_creds lisible en clair"
    changed = efuse_changes(efuses_before, efuses_after)
    assert not changed, "eFuses modifiés pendant le provisioning :\n" + "\n".join(changed)
    print(f"{claim.serial} -> {product}, identité jusqu'au {until} ; {product_check} ; "
          f"{len(efuses_after)} eFuses inchangés")


@pytest.mark.matrix("2")
def test_row2_reboot_during_download(bench):
    """Reset pendant le téléchargement : reprise sans second claim, ni second
    /provision-secrets, ni seconde identité ; le payload se termine."""
    product = bench.require_product()
    mark, since = _armed_fresh(bench)
    claim = _until_p3(bench, mark)
    bench.board.expect_stage_b(mark)
    bench.board.expect_identity(mark)
    bench.console.wait_marker("P6", "START", bench.board.t.stage_s, mark)
    cut = bench.board.reboot()

    bench.board.expect_boot(cut, serial=claim.serial)
    assert bench.board.expect_provisioned(cut) == claim
    bench.console.wait_text(r"device already enrolled", bench.board.t.stage_s, cut)
    bench.board.expect_stage_b_skipped(cut)
    bench.console.wait_text(r"production identity already issued", bench.board.t.stage_s, cut)
    bench.board.expect_stage_c(cut, product)
    assert len(bench.station.claim_requests(since)) == 1
    if bench.matrix_mock:   # contre l'autorité, ces journaux sont chez elle (§8)
        assert len(bench.mock.log_lines(since, "provision-secrets CN=")) == 1
        assert len(bench.mock.log_lines(since, "identity/issue CN=")) == 1


@pytest.mark.matrix("6")
def test_row6_expired_ott_reclaims_once(bench):
    """Carte éteinte au-delà du TTL du jeton entre le claim et l'enrôlement :
    un seul re-claim, pas de P2|FAIL au premier refus."""
    bench.require_matrix_mock()
    ttl = bench.cfg.timeouts.ott_ttl_s
    bench.mock.set(ott_ttl_s=ttl)
    mark, since = _armed_fresh(bench)
    bench.board.expect_boot(mark)
    claim = bench.board.expect_claim(mark)
    cut = bench.console.hold_reset(ttl + 5)
    early = [ln.text for ln in bench.console.lines(mark)[: cut - mark] if "enrolling against" in ln.text]
    assert not early, f"reset trop tardif, l'enrôlement avait commencé : {early}"

    bench.board.expect_boot(cut, serial=claim.serial)
    bench.console.wait_text(r"the OTT is spent or expired", bench.board.t.stage_s, cut)
    bench.console.wait_text(r"re-claiming for a fresh OTT \(one attempt\)", 10, cut)
    bench.console.wait_marker("P2", "PROGRESS", bench.board.t.claim_s, cut, reclaim="start")
    bench.console.wait_text(r"re-claim: fresh OTT persisted", bench.board.t.claim_s, cut)
    bench.console.wait_marker("P2", "PROGRESS", 10, cut, reclaim="ok")
    bench.board.expect_through_p3(cut)
    p2_fails = [m for m in bench.console.markers(cut) if m.step == "P2" and m.event == "FAIL"]
    assert not p2_fails, p2_fails
    assert len(bench.station.claim_requests(since)) == 2, "claim initial + un seul re-claim attendus"


@pytest.mark.matrix("6b")
def test_row6b_reclaim_refused_twice(bench):
    """L'autorité refuse le serial : second enrôlement refusé, arrêt explicite."""
    bench.require_matrix_mock()
    bench.mock.set(reject_enroll=True)
    mark, since = _armed_fresh(bench)
    bench.board.expect_boot(mark)
    bench.board.expect_claim(mark)
    bench.console.wait_marker("P2", "PROGRESS", bench.board.t.stage_s, mark, reclaim="start")
    m = bench.console.wait_marker("P2", "FAIL", bench.board.t.stage_s, mark)
    assert m.detail == {"cause": "OTT_REJECTED", "reclaim": "rejected_twice"}, m.detail_raw
    bench.board.expect_halt(mark, "enrollment rejected twice")
    assert len(bench.station.claim_requests(since)) == 2


@pytest.mark.matrix("7")
def test_row7_identity_unreachable_after_seal(bench):
    """/identity/issue coupé après le scellement : 5 tentatives, arrêt ; au
    reboot, nvs_creds s'ouvre chiffrée, Stage B sauté, B2 aboutit."""
    bench.require_matrix_mock()
    bench.mock.set(identity="drop")
    mark, since = _armed_fresh(bench)
    _until_p3(bench, mark)
    bench.board.expect_stage_b(mark)

    def ended(ln):
        return ln.marker is not None and ln.marker.step == "P5" and \
            ln.marker.detail.get("prodid") == "fail"
    m = bench.console.wait(ended, bench.board.t.identity_s, mark, "P5|PROGRESS|prodid=fail").marker
    assert m.detail.get("cause") == "IDENTITY_UNREACHABLE", m.detail_raw
    attempts = [ln for ln in bench.console.lines(mark) if "requesting production identity" in ln.text]
    assert len(attempts) == 5, [a.text for a in attempts]
    bench.board.expect_halt(mark, "identity issue unreachable", "already in place")

    bench.mock.set(identity="ok")
    cut = bench.board.reboot()
    bench.console.wait_text(r"nvs_creds open \(encrypted with the escrowed NVS key", bench.board.t.boot_s, cut)
    bench.console.wait_text(r"device already enrolled", bench.board.t.stage_s, cut)
    bench.board.expect_stage_b_skipped(cut)
    bench.board.expect_identity(cut)
    if bench.product:
        bench.board.expect_stage_c(cut, bench.product)
    assert len(bench.station.claim_requests(since)) == 1
    assert len(bench.mock.log_lines(since, "provision-secrets CN=")) == 1


@pytest.mark.matrix("8")
def test_row8_cross_provisioned_secrets(bench):
    """uuid étranger au serial : refus avant toute écriture de clé."""
    bench.require_matrix_mock()
    bench.mock.set(uuid_mismatch=True)
    mark, _ = _armed_fresh(bench)
    _until_p3(bench, mark)
    m = bench.console.wait_outcome("P4", bench.board.t.stage_s, mark)
    assert (m.step, m.event, m.detail.get("cause")) == ("P4", "FAIL", "UUID_MISMATCH"), m.detail_raw
    bench.board.expect_halt(mark, "KMS uuid does not embed this serial's uuid prefix")
    assert not any(x.step == "P5" for x in bench.console.markers(mark)), "P5 atteint"
    _assert_unsealed(bench)


@pytest.mark.matrix("9")
def test_row9_wrong_product_image(bench):
    """Image d'un autre produit : refus du garde produit, ota_1 effacée ;
    reprise au Stage C une fois la bonne image servie."""
    bench.require_matrix_mock()
    if bench.cfg.wrong_image is None:
        pytest.skip("bootstrap.wrong_image non renseigné (ex. firmware_bootstrap.bin)")
    bench.mock.set(payload_file="wrong_product.bin")
    mark, since = _armed_fresh(bench)
    claim = _until_p3(bench, mark)
    bench.board.expect_stage_b(mark)
    bench.board.expect_identity(mark)
    bench.board.expect_payload_refused(mark, r"product mismatch: image is '")
    with bench.console.released():
        assert bench.board.flasher.is_blank("ota_1", bench.workdir), "ota_1 non effacée après refus"

    if bench.product:
        bench.mock.set(payload_file=None)
        cut = bench.board.reboot()
        bench.board.expect_boot(cut, serial=claim.serial)
        bench.board.expect_stage_b_skipped(cut)
        bench.console.wait_text(r"production identity already issued", bench.board.t.stage_s, cut)
        bench.board.expect_stage_c(cut, bench.product)
        assert len(bench.station.claim_requests(since)) == 1


@pytest.mark.matrix("9b")
def test_row9b_pre_v2_key_document(bench):
    """409 sur /provision-secrets : arrêt KEY_INVALID sans rien écrire ;
    reprise au Stage B une fois le document re-clé."""
    bench.require_matrix_mock()
    bench.mock.set(secrets_status=409)
    mark, _ = _armed_fresh(bench)
    claim = _until_p3(bench, mark)
    bench.console.wait_text(r"authority refused \(HTTP 409\)", bench.board.t.stage_s, mark)
    m = bench.console.wait_outcome("P4", bench.board.t.stage_s, mark)
    assert (m.step, m.event, m.detail) == ("P4", "FAIL", {"cause": "KEY_INVALID", "http": "409"}), \
        m.detail_raw
    bench.board.expect_halt(mark, "no usable NVS key from the authority (HTTP 409)")
    _assert_unsealed(bench)

    bench.mock.set(secrets_status=None)
    cut = bench.board.reboot()
    bench.board.expect_boot(cut, serial=claim.serial)
    bench.console.wait_text(r"device already enrolled", bench.board.t.stage_s, cut)
    bench.board.expect_stage_b(cut)


@pytest.mark.matrix("9c")
def test_row9c_power_loss_during_seal(bench):
    """Reset entre la pose de la clé et P5|OK : au reboot, le scellement se
    termine (depuis la sauvegarde, ou directement), sans second claim ni
    second enrôlement. Jouable contre l'autorité (aucune faute injectée) : le
    décompte des enrôlements est alors dans ses journaux, pas ici."""
    if bench.cfg.stack == "mock":
        bench.require_matrix_mock()
    mark, since = _armed_fresh(bench)
    claim = _until_p3(bench, mark)
    bench.console.wait_text(r"NVS key laid down in nvs_key", bench.board.t.stage_s, mark)
    cut = bench.board.reboot()
    sealed_before = any(ln.marker is not None and ln.marker.step == "P5" and ln.marker.event == "OK"
                        for ln in bench.console.lines(mark)[: cut - mark])
    if sealed_before:
        pytest.xfail("le scellement a fini avant le reset (fenêtre ~130 ms) : rejouer")

    bench.board.expect_boot(cut, serial=claim.serial)
    resume = r"interrupted seal of nvs_creds - resuming from backup|NVS key present but nvs_creds still clear"
    path = bench.console.wait_text(resume + r"|nvs_creds open \(encrypted", bench.board.t.boot_s, cut)
    if not re.search(resume, path.text):
        # P5|OK n'était pas encore lu au moment du reset, mais le scellement
        # avait fini (~130 ms après la pose de la clé sur carte chiffrée).
        pytest.xfail("le scellement a fini avant le reset : nvs_creds déjà scellée au reboot, rejouer")
    bench.console.wait_text(r"nvs_creds open \(encrypted", bench.board.t.boot_s, cut)
    bench.board.expect_stage_b_skipped(cut)
    bench.board.expect_identity(cut)
    assert len(bench.station.claim_requests(since)) == 1
    if bench.matrix_mock:
        assert len(bench.mock.log_lines(since, "enrolled ")) == 1
    print(f"reprise observée : {path.text.split(': ', 1)[-1]}")


@pytest.mark.matrix("9d")
def test_row9d_pre_encrypted_payload_refused(bench):
    """Payload annoncé chiffré (XTS) : refus explicite, ota_1 effacée ;
    reprise au Stage C une fois le serveur corrigé."""
    bench.require_matrix_mock()
    bench.mock.set(payload_encryption="aes-xts")
    mark, _ = _armed_fresh(bench)
    claim = _until_p3(bench, mark)
    bench.board.expect_stage_b(mark)
    bench.board.expect_identity(mark)
    bench.board.expect_payload_refused(mark, r"payload announced as X-Encryption 'aes-xts'")
    with bench.console.released():
        assert bench.board.flasher.is_blank("ota_1", bench.workdir), "ota_1 non effacée après refus"

    if bench.product:
        bench.mock.set(payload_encryption=None)
        cut = bench.board.reboot()
        bench.board.expect_boot(cut, serial=claim.serial)
        bench.board.expect_stage_c(cut, bench.product)


@pytest.mark.matrix("11")
def test_row11_gateway_certificate_without_the_name(bench):
    """Certificat de passerelle sans gateway.factory.zce-group.com : -0x2700,
    rien d'écrit ; reprise au Stage B avec le bon certificat."""
    bench.require_matrix_mock()
    bench.mock.set(server_cert="wrong_name")
    mark, _ = _armed_fresh(bench)
    claim = _until_p3(bench, mark)
    m = bench.console.wait_outcome("P4", bench.board.t.stage_s, mark)
    assert (m.step, m.event, m.detail.get("cause")) == ("P4", "FAIL", "RELAY_CONNECT"), m.detail_raw
    assert any("-0x2700" in ln.text for ln in bench.console.lines(mark)), "erreur -0x2700 absente"
    bench.console.wait_text(r"expected authority certificate name: gateway\.factory\.zce-group\.com", 5, mark)
    _assert_unsealed(bench)

    bench.mock.set(server_cert="ok")
    cut = bench.board.reboot()
    bench.board.expect_boot(cut, serial=claim.serial)
    bench.board.expect_stage_b(cut)


@pytest.mark.matrix("renouvellement")
def test_product_renewal_with_server_not_after_format(bench):
    """Bout en bout du renouvellement (correctif not_after du produit) : le
    mock émet une identité de 10 jours ; le produit, image de test qui ouvre
    nvs_creds scellée, entre dans sa fenêtre (30 jours), renouvelle auprès de
    <gateway_url>/identity/renew, reçoit not_after au format du serveur réel
    (+00:00), le stocke normalisé (Z), redémarre et juge l'identité valide
    ~1 an. Avant le correctif : « Renewal response unusable »."""
    bench.require_matrix_mock()
    image = bench.cfg.renewal_image
    if image is None:
        pytest.skip("bootstrap.renewal_image non renseigné (image produit de test, NVS chiffrée)")
    product = image_product(image)
    bench.mock.upload(image, f"{product}.bin")
    try:
        bench.mock.set(identity_days=10)
        mark, since = _armed_fresh(bench)
        claim = _until_p3(bench, mark)
        bench.board.expect_stage_b(mark)
        until = bench.board.expect_identity(mark)
        product_boot = bench.board.expect_stage_c(mark, product)
        bench.console.wait_text(r"Production mode: factory console", bench.board.t.product_boot_s,
                                product_boot)
        sealed = bench.board.seal_product(f"{datetime.date.today():%Y%m%d}", stpm32="tuya" not in product)
        before, stored, after = bench.board.expect_product_renewal(product_boot)
    finally:
        if bench.cfg.payload_image is not None and bench.product is not None:
            bench.mock.upload(bench.cfg.payload_image, f"{bench.product}.bin")
    assert before <= 10, f"identité initiale à {before} jours, 10 attendus"
    assert UNTIL.match(stored), f"not_after stocké « {stored} » : forme normalisée …Z attendue"
    assert 360 <= after <= 366, f"identité renouvelée valable {after} jours"
    renewals = bench.mock.log_lines(since, "identity/renew CN=")
    assert len(renewals) == 1, renewals
    print(f"{claim.serial} : scellé ({sealed[-1]}) ; identité émise jusqu'au {until} ({before} j), "
          f"renouvelée jusqu'au {stored}, {after} j selon le produit")
