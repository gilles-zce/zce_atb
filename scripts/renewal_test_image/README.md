# Image produit de test pour le renouvellement d'identité

Image **jamais livrée**, utilisée par `test_product_renewal_with_server_not_after_format`
(`bootstrap.renewal_image`). Elle lève les deux obstacles d'une carte de développement :

1. **Ouvrir `nvs_creds` scellée sans chiffrement de flash** : `sdkconfig.renewal_test`
   configure le chiffrement de flash (mode Development) et le chiffrement NVS, mais coupe
   le contrôle au démarrage (`CONFIG_SECURE_FLASH_CHECK_ENC_EN_IN_APP=n`). Derrière le
   bootloader non sécurisé du bootstrap, rien n'est gravé, la clé de `nvs_key` est lue en
   clair (méthode de `secure_firmware_delivery/docs/NVS_ENCRYPTION_VIRTUAL_TEST.md`).
2. **Rejoindre le Wi-Fi sans appairage client** : le produit ne prend son Wi-Fi que dans
   l'appairage SoftAP. `patch_test_wifi_seed.py` ajoute, le temps du build, une reprise du
   Wi-Fi écrit par le claim (`provision/wifi_ssid|wifi_pass`) quand aucun réseau client
   n'est connu. Le patch est retiré après le build ; il ne doit jamais être committé.

Le harnais scelle ensuite le produit par la CLI BLE (`nvs_write_calib`, `calib_done`),
comme production_bench, sans quoi le produit reste en mode production, hors réseau.

```powershell
# environnement ESP-IDF 5.4.2 chargé, depuis le checkout ZCE_PLUG à tester
copy <zce_atb>\scripts\renewal_test_image\sdkconfig.renewal_test .
python <zce_atb>\scripts\renewal_test_image\patch_test_wifi_seed.py apply .
idf.py -B build_renewal "-DSDKCONFIG=build_renewal/sdkconfig" "-DSDKCONFIG_DEFAULTS=sdkconfig.defaults;sdkconfig.debug;sdkconfig.renewal_test" build
python <zce_atb>\scripts\renewal_test_image\patch_test_wifi_seed.py revert .
```

Validé le 2026-12-04 avec ZCE_PLUG `fix/renewal-not-after-format` (d838a66) : identité de
10 jours émise par le mock, renouvelée en `+00:00`, stockée en `…Z`, 364 jours après
redémarrage.
