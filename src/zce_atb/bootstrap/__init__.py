"""Matrice de test du firmware bootstrap (firmware_bootstrap/docs/test_matrix_v2.md).

Automatise les lignes de la matrice sur une carte de développement reliée
par son port série (UART du pont USB) et la pile ``prod-proxy`` de
``secure_firmware_delivery`` : la carte est remise à zéro, l'état serveur
préparé (armement, pool, Wi-Fi atelier, conteneurs), puis la console est
lue jusqu'au marqueur ``ZCE_PROV`` attendu.

Briques :

- :mod:`.config`   — section ``bootstrap:`` de la configuration de poste ;
- :mod:`.console`  — port série, reset par RTS, marqueurs, attentes ;
- :mod:`.flash`    — effacements, image NVS dorée, écriture sans reset ;
- :mod:`.station`  — API de gestion de la factory-app et conteneurs Docker ;
- :mod:`.board`    — opérations composées (carte neuve, reprise).
"""
