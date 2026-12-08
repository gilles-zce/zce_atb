# Images produit de test

Images **jamais livrées**, pour faire tourner le firmware produit derrière le bootstrap v2
sur une carte dont le flash n'est pas chiffré. Le fragment est commun, deux essais s'en servent.

## Le fragment `sdkconfig.nvs_test`

Le bootstrap scelle `nvs_creds` avec la clé de `nvs_key`. Un produit sans chiffrement NVS
refuse alors d'ouvrir ses partitions (garde-fou de `storage.c`), et le chiffrement NVS du
produit exige normalement le chiffrement de flash. `sdkconfig.nvs_test` configure le
chiffrement de flash (mode Development) et le chiffrement NVS, mais coupe le contrôle au
démarrage (`CONFIG_SECURE_FLASH_CHECK_ENC_EN_IN_APP=n`). Derrière le bootloader non
sécurisé du bootstrap, rien n'est gravé et la clé de `nvs_key` est lue en clair (méthode de
`secure_firmware_delivery/docs/NVS_ENCRYPTION_VIRTUAL_TEST.md`).

Le fragment se copie dans le checkout ZCE_PLUG le temps du build (il n'y est pas suivi) :
un chemin extérieur au checkout dans `SDKCONFIG_DEFAULTS` n'est pas résolu, et le build
sort alors sans chiffrement NVS, sans erreur. Après le build, vérifier
`CONFIG_NVS_ENCRYPTION=y` dans le `sdkconfig` du répertoire de build.

**Ne servir que l'application** (`ZCE_PLUG_mqtt_n16r8.bin`), par le P6 du bootstrap. Le
`bootloader.bin` du même répertoire de build est configuré pour le chiffrement de flash :
flashé sur une carte, il chiffrerait le flash et graverait des eFuses au premier démarrage.

## Essai S2 : séquence START de production_bench

Image servie au P6 pour l'essai S2 du document « Validation sur cible — mode production et
calibration automatique ». Aucun patch : le produit reste en mode production (console usine
BLE, hors réseau) jusqu'au `calib_done` du banc.

```powershell
# environnement ESP-IDF 5.4.2 chargé, depuis le checkout ZCE_PLUG (main)
copy <zce_atb>\scripts\product_test_image\sdkconfig.nvs_test .
idf.py -B build_s2 "-DSDKCONFIG=build_s2/sdkconfig" "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.release;sdkconfig.n16r8;sdkconfig.mqtt;sdkconfig.nvs_test" build
```

Compilée le 2026-12-07 ; jouée sur carte le même jour (S2 PASS). Le profil release n'écrit
aucun journal sur le port série : le produit démarre, mais on ne voit rien.

### Variante avec journaux (essai S3)

Pour lire la console du produit (ouverture des partitions chiffrées, `Product UUID`,
`Identity valid for … more days` une fois l'unité sur le Wi-Fi), prendre le profil debug
**et** `sdkconfig.debug_nocli`, placé en dernier :

```powershell
copy <zce_atb>\scripts\product_test_image\sdkconfig.nvs_test .
copy <zce_atb>\scripts\product_test_image\sdkconfig.debug_nocli .
idf.py -B build_s3 "-DSDKCONFIG=build_s3/sdkconfig" "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.debug;sdkconfig.n16r8;sdkconfig.mqtt;sdkconfig.nvs_test;sdkconfig.debug_nocli" build
```

Sans `sdkconfig.debug_nocli`, `sdkconfig.debug` active `CONFIG_DEBUG_WITH_CLI` : une console
`zce-cli` reste annoncée en mode application, le contrôle de scellement de production_bench
sort en ZCE-E705 et l'appairage Wi-Fi est impossible (constaté le 2026-12-08). Supprimer
`build_s3/sdkconfig` avant de reconstruire avec une autre liste de fragments.

Jouée sur carte le 2026-12-08 (S3 PASS, identité lue : 364 jours).

## Test de renouvellement d'identité

Image utilisée par `test_product_renewal_with_server_not_after_format`
(`bootstrap.renewal_image`). En plus du fragment, elle doit rejoindre le Wi-Fi sans
appairage client : le produit ne prend son Wi-Fi que dans l'appairage SoftAP.
`patch_test_wifi_seed.py` ajoute, le temps du build, une reprise du Wi-Fi écrit par le claim
(`provision/wifi_ssid|wifi_pass`) quand aucun réseau client n'est connu. Le patch est retiré
après le build ; il ne doit jamais être committé.

Le harnais scelle ensuite le produit par la CLI BLE (`nvs_write_calib`, `calib_done`),
comme production_bench, sans quoi le produit reste en mode production, hors réseau.

```powershell
# environnement ESP-IDF 5.4.2 chargé, depuis le checkout ZCE_PLUG à tester
copy <zce_atb>\scripts\product_test_image\sdkconfig.nvs_test .
python <zce_atb>\scripts\product_test_image\patch_test_wifi_seed.py apply .
idf.py -B build_renewal "-DSDKCONFIG=build_renewal/sdkconfig" "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.debug;sdkconfig.nvs_test" build
python <zce_atb>\scripts\product_test_image\patch_test_wifi_seed.py revert .
```

Validé le 2026-12-04 avec ZCE_PLUG `fix/renewal-not-after-format` (d838a66) : identité de
10 jours émise par le mock, renouvelée en `+00:00`, stockée en `…Z`, 364 jours après
redémarrage.
