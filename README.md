# zce_atb — banc de test automatique WATTEL'GO / WATTEL'WALL

Automatisation du plan de non-régression fonctionnelle
(`ZCE_PLUG_MQTT/docs/functional_smoke_test_plan.md`) pour les trois produits
du dépôt fusionné (prise ZCE MQTT, Wattel EM, OCPP), conformément à la
spécification **WATTELGO-ATB-SPEC-1.1**.

Le banc est une **intégration de briques internes existantes** :

| Brique | Rôle ici |
|---|---|
| `production_bench` (dépendance Poetry par chemin) | liaison série (console de logs), **CLI usine sur BLE** (`zce-cli`, WATTELGO-TB-CLI-003), flash esptool |
| `em_mqtt` (`test_env/em_mqtt`, dépendance par chemin) | broker amqtt, observateur de topics (décodage trames + CRC8), serveur websocket de commandes |
| gateway mTLS `app_server.py` (:9444) | scénarios OTA (phase suivante) |
| `scripts/smoke_hcb.ps1` (dépôt firmware) | étage hors cible (§1) — le banc commence où il s'arrête |

## Prérequis

- Python **3.13** (contrainte commune production-bench / em-mqtt) + Poetry ;
- dépôts frères présents : `C:\workspace\production_bench` et
  `C:\workspace\test_env\em_mqtt` (chemins relatifs du `pyproject.toml`) ;
- une prise **provisionnée** (PKI de test, `prodid` + `provision/root_ca`),
  cf. plan de smoke test, préambule ;
- un adaptateur **Bluetooth** sur le poste : la CLI usine et le journal
  passent par BLE (service `zce-cli`) ; la console série (`log_port`) est
  **optionnelle** — tout s'observe par BLE et MQTT (`zce_atb.probes`), une
  prise fermée n'a pas de console ; si elle est présente, elle enrichit
  seulement les diagnostics (backtrace, chemin de reconnexion) ;
- port 1883 libre : **arrêter l'application em-mqtt (GUI)** pendant une
  passe pytest — le harnais fournit son propre broker/observateur/serveur
  de commandes — et penser au mosquitto WSL relayé par wslrelay. Le
  pre-flight refuse de démarrer sinon.

## Installation et première passe

```powershell
cd C:\workspace\zce_atb
poetry install
Copy-Item config\station.example.yaml config\station.yaml   # puis adapter
poetry run pytest -m tronc_commun                 # à chaque passe
poetry run pytest -m "tronc_commun or backend"    # + extension §8 (seconde instance em_mqtt, ports +10)
```

La configuration du poste peut aussi être pointée par `ZCE_ATB_CONFIG`.
Chaque passe écrit dans `log/` (non versionné) le log console s'il y en a
une, et trois fichiers de rapport horodatés : `…-results.json` (brut),
`…-report.html` (lisible seul) et `…-fiche.xlsx` (copie remplie du
modèle `docs/functional_smoke_test_plan.xlsx` du firmware, formules
conservées). `--zones "main/backend_mqtt"` renseigne les zones modifiées
de la fiche ; `report.copy_to_docs: true` dépose aussi la fiche dans
`docs/` du firmware sous le nom attendu par le plan.

## Structure

```
src/zce_atb/
  config.py      # YAML de poste -> dataclasses validées
  dut.py         # Dut : console de logs (mark/wait_for_log) + CLI usine BLE (reconnexion auto)
  harness.py     # BenchHarness : services em_mqtt en boucle asyncio dédiée
  preflight.py   # contrôles d'avant-session (port 1883, *IDN? phase 2)
  report.py      # phase 4 : résultats -> JSON, HTML, fiche xlsx remplie (statuts par cas du plan)
  drivers/       # actionneurs du banc (wifi_ap) ; pilotes ASR-2100 / NPA701 dans ../zce_instruments
  bootstrap/     # matrice du firmware bootstrap : console série + reset, esptool, factory-app, Docker
tests/
  conftest.py            # fixtures station / dut / harness / fresh_boot
  oracles.py     # flags relais de la télémétrie, codes du topic errors, journal
  instruments/
    test_asr2100.py      # premier contact ASR : IDN, refus détecté, garde-fou, 230 V/50 Hz, cycle sortie
  tronc_commun/
    test_boot.py         # §2 boot et intégrité de base
    test_connectivity.py # §3 identité, broker, serveur de commandes, CNX-10
    test_errors.py       # §5 chaîne d'erreurs : MEDIUM, HIGH latché, déblocage par reset
  extensions/
    test_backend.py      # §8 set_backend : migration A→B et retour, rejet tout-ou-rien
    test_persistence.py  # §6 coupure secteur par l'ASR : BOOT 01, journal conservé, retour nominal
    test_voltage.py      # §9 EM : suivi de tension vs NPA, déclenchements par seuils Tuya DP18 (ASR)
  bootstrap/
    test_phase1.py       # matrice bootstrap, lignes 1 (jusqu'à P3), 3, 4, 4b, 4c, 5, 10
    test_phase2.py       # lignes 1 complète, 2, 6, 6b, 7, 8, 9, 9b, 9c, 9d, 11 (mock enrichi)
    test_replay.py       # rejeu hors carte des consoles de la phase 1 manuelle
  drivers/wifi_ap.py   # AP pilotable : hostapd sur le SBC par SSH (§5.4) ; scripts/sbc/ pour le Pi
```

## Principes

- **Jamais de sleep fixe** : `dut.mark()` avant l'action, puis
  `dut.wait_for_log(pattern, since=mark)` / `harness.wait_for(kind, predicate)`
  avec des timeouts généreux (configuration de poste).
- **Échec explicite plutôt que faux négatif** : les pre-flights arrêtent la
  session si le banc est ambigu.
- **Marqueurs pytest** par section du plan : `tronc_commun`, `ota`,
  `backend`, `metrology`, `instruments`, `wifi` ; `plan("BOO-05", …)`
  relie chaque test aux cas de la fiche (un cas est OK si tous ses tests
  passent, NOK dès qu'un échoue, N/A si tous sont sautés, « Non testé »
  s'il n'a pas de test — CNX-09 OTA reste manuel).

## Matrice du firmware bootstrap

`poetry run pytest -m bootstrap` joue les lignes de
`firmware_bootstrap/docs/test_matrix_v2.md` sur une carte de développement
(port série du pont USB-UART) contre la pile `prod-proxy` de
`secure_firmware_delivery`, démarrée selon `validation_v2.md` (phase 1,
point 1). Section `bootstrap:` de la configuration de poste (voir
`station.example.yaml`) ; le mot de passe du Wi-Fi atelier reste local
(`station.yaml` non versionné ou `ZCE_ATB_FLOOR_PSK`).

Chaque test prépare l'état serveur **avant** de remettre la carte à zéro
(effacements et image dorée écrits sans reset, puis reset par RTS), lit la
console jusqu'aux marqueurs `ZCE_PROV` attendus, puis joue la reprise.
Deux manipulations passent par la base SQLite de la factory-app, sur un
banc de test seulement : oublier l'affectation de la MAC de la carte (une
MAC connue est servie en rejeu idempotent, même fenêtre fermée) et retirer
les uuid du pool (ligne 4, avec le mock arrêté). Après chaque test, les
conteneurs arrêtés sont relancés et le Wi-Fi atelier rétabli.

Contre le mock simple, le déroulé nominal s'arrête en
`P4|FAIL|cause=RELAY_CONNECT` (certificat client fixe) : c'est l'arrêt
attendu, et `test_phase2.py` est sauté. Le **mock enrichi**
(`secure_firmware_delivery`, branche `feat/mock-matrix-faults`,
`mock-upstream/mock_matrix.py`) est détecté en début de session : il signe la
CSR, répond l'uuid du claim, émet l'identité de production, sert les images
`payload_image` (produit du modèle armé) et `wrong_image` (ligne 9) copiées
par `docker cp`, et ses défauts injectables (`/mock/faults`, par `docker
exec`) produisent les lignes 6 à 11. La ligne 1 complète va jusqu'au boot du
firmware produit ; chaque remise à zéro efface aussi `otadata`, la carte
repart donc sur le bootstrap. Reste propre à une vraie autorité (séquestre
Vault, certificats step-ca) : une passe des lignes 1 et 2 en
`stack: authority`. Sorties : console archivée dans
`log/<stamp>-bootstrap-<MAC>.log`, rapport JSON et HTML de la passe.

**Carte chiffrée (ordre A, phase 3)** : `flash_encryption: development` pour
une carte sacrifiable dont le bootloader sécurisé a activé le chiffrement de
flash en mode Development, bootstrap flashé chiffré (`esptool write_flash
--encrypt`) avant la session. L'état est vérifié par `SPI_BOOT_CRYPT_CNT` en
début de session (refus si la carte ne correspond pas). Différences : `otadata`
est réécrite vierge et chiffrée au lieu d'être effacée ; la lecture brute de
`nvs_key` doit montrer une page ni vierge ni lisible (comparaison au séquestre
impossible) ; l'image dorée reste écrite en clair (`nvs_creds` n'est pas une
partition chiffrée par le flash, elle l'est par le chiffrement NVS). Le mode
Release ne se reflashe plus par le port série : hors harnais.

`test_replay.py` rejoue hors carte les consoles relevées à la main : il
vérifie les attentes du harnais sans banc.

## État (phase 1) et suite

Fait et **validé sur cible le 2026-10-20** (Wattel EM, 8 tests verts en
~2 min) : fixtures, pre-flight 1883, tests §2 (boot, cause de reset,
version) et §3 (identité, broker via télémétrie, availability, serveur de
commandes, reprise CNX-10 après redémarrage du serveur).

Enseignements de la mise au point, à connaître avant d'étendre :

- les dicts décodés par em_mqtt n'ont pas de champ `kind` — le harnais les
  étiquette lui-même (`_TaggingDecoder`) ;
- la session BLE tombe à chaque reboot : `reset()` est best-effort et la
  session est rouverte au prochain `cli()` ;
- le client websocket du firmware ne répond ni aux pings ni aux trames
  CLOSE : le serveur de commandes est construit avec `ping_interval=None`
  et `close_timeout=2`, et CNX-10 observe la reconnexion effective plutôt
  que l'événement transitoire (CLOSED ou DISCONNECTED selon le timing).

§5 chaîne d'erreurs **validé sur cible le 2026-10-20** (`test_errors.py` :
MEDIUM non latché, HIGH latché avec coupure et refus de `relay on`,
déblocage par `{"cmd":"reset"}` avec BOOT 03 et `errors` purgé ; §5.4 Wi-Fi
sauté jusqu'à l'AP pilotable) — 11 verts + 1 sauté en ~3 min 30.
Mécanique ajoutée : `dut.cli_admin()` (armement
`help admin_mode`, retombe à chaque boot), `dut.journal_list()` (parseur des
lignes de `journal list`), `dut.forget_cli()` après un reboot commandé par
websocket, et le module `oracles.py`.

§8 `set_backend` **validé sur cible le 2026-10-20** (`extensions/test_backend.py`,
marqueur `backend` : migration A→B par une seconde instance em_mqtt décalée
de +10 ports, retour par `backend reset`, rejet tout-ou-rien ; 2 verts en
~1 min 20). À savoir : `backend show` ne rapporte que l'état **effectif**
résolu au boot, jamais un override persisté non appliqué — la fixture
`backend_defaults` fait donc toujours `backend reset` (idempotent) avant et
après chaque test, pour ne jamais laisser la prise pointer sur B.

CNX-10 chemin **brutal** validé sur cible le 2026-10-20
(`restart_command_server(brutal=True)` : sockets abandonnés par
`transport.abort()`, listeners fermés sans `close_connections`, comme un
processus tué ; le test exige le chemin DISCONNECTED/ERROR et exclut CLOSED).

Reconnexion BLE durcie le même jour (flakiness WinRT après reboot : scan de
l'annonce avant connexion, `timeout=10` inférieur au garde-fou de
production_bench, client en échec déconnecté, fenêtre 90 s).

**Trouvaille firmware remontée par le banc** (2026-10-20, Wattel EM, 1 passe
sur 3) : sur défaut HIGH latché, la coupure du relais n'a pas été appliquée
par le MCU Tuya (DP16 resté à 1 pendant > 15 s) alors que `RELAY_OFF` était
journalisé — `tuya_link_set_relay` émet la trame 0x06 sans acquittement ni
réémission. `test_defaut_high_latche_coupe_la_charge` échoue alors avec un
message explicite ; ce n'est pas une flakiness du banc.

**Phase 2 entamée le 2026-10-20 — ASR-2100** : pilote validé sur
l'instrument (USB-CDC `ASRL4::INSTR`, 115200/LF, firmware 1.41 ; syntaxe
du manuel ASR-2000 confrontée à la cible ; une commande refusée lève via
`SYSTem:ERRor?`). Garde-fous de poste : `asr_max_voltage_v` (enveloppe) et
`asr_output_control` (pilotage de la sortie autorisé seulement quand la
prise est alimentée par l'ASR — sinon le cycle de sortie et le §6 sont
sautés). **Validé sur cible le 2026-11-19 : 6 verts** (5 tests ASR sortie
pilotée + §6 coupure secteur : BOOT 01, journal conservé, retour nominal).
Le §6 vérifie son câblage avant d'attendre un boot (sortie ASR OFF →
l'ASR mesure ~0 V et la console se tait en 3 s, sinon la prise n'est pas
sur l'ASR et le test le dit) et ancre la reprise sur la télémétrie broker
et le journal BLE : la console USB Serial/JTAG se ré-énumère à la remise
sous tension et perd ses premières lignes de boot, un motif de boot
précoce n'est pas un oracle fiable. Sur l'EM, VBUS n'est pas câblé sur ce
port : pas d'alimentation fantôme, la coupure est un POWERON franc.

**NPA701 et §4 télémétrie sous charge (2026-11-24)** : NPA en USB mode VCP
(`ASRL24`, pas de VISA éditeur), liste de fonctions programmée à l'ouverture,
`DATA?` en une lecture ; §4.1 relais/journal et §4.3 hors charge verts sur
GE, §4.2 compare V / I / |P| / PF / f de la trame au NPA. À savoir : la
borne COM du NPA est commune aux deux entrées (permuter A↔COM ne change
pas le signe de P, V sur COM supprime la mesure) et `CURRent:INVert` ne
change pas le signe de P dans `DATA?` (fw 01.002) — le test compare |P|.
Les deux pilotes rouvrent leur port USB sur erreur de transport (VCP du
NPA vu se ré-énumérer en cours de session).

**Trouvaille produit (2026-11-24, GE ZCE-GE-0955521df9bd4794a1)** : sous
1,07 A / 246 W mesurés au NPA, la métrologie STPM32 lit Irms 12–17 mA et
`delta energy 0` (tension juste à 229,9 V) — canal courant hors service,
§4.2 rouge à bon droit. À rapprocher des écarts matériels STPM32 en cours.

**Banc sans console, validé sur cible le 2026-11-24** (Wattel EM, 27 tests,
~8 min) : 25 verts, §5.4 sauté (AP pilotable), §5.2 rouge pour une raison
produit — sur défaut HIGH latché, la trame Tuya 0x06 d'ouverture du relais
(une seule, sans acquittement) se perd par intermittence et la charge
n'est pas coupée ; le test ne réessaie pas à la place du firmware, c'est
la coupure qu'il vérifie. Mécanique : `zce_atb/probes.py` (reboot =
silence puis reprise de la télémétrie + nouvelle connexion au serveur de
commandes ; `set_relay` réémet une commande de mise en état perdue),
serveur de commandes qui ferme les connexions précédentes à chaque
nouvelle (banc mono-prise, pas de ping : sinon des connexions zombies
captent les commandes), porte de session `bench_ready`, reconnexion BLE
et réouverture des ports USB des instruments sur erreur de transport,
§8 confirmé par `backend show` après reboot (le firmware n'acquitte pas
set_backend ; délai de persistance avant le reset).

**§9 EM écrit le 2026-11-25, à valider sur cible** (`extensions/test_voltage.py`,
marqueur `metrology`). Sur l'EM le firmware ignore le registre d'alarmes
Tuya (DP9) et ne publie jamais ERROR_METRO_* : le MCU coupe seul la charge
sur ses seuils DP17/DP18. Le banc lit et réécrit DP18 par
`get_configuration` / `set_configuration` (relecture obligatoire, pas de
spec Jiuji : indices 03 = surtension, 04 = sous-tension inférés des
octets observés et de l'exemple du firmware), fait suivre la tension ASR
par paliers 200/230/250 V contre le NPA, puis abaisse temporairement les
seuils (245 V / 215 V) et pousse l'ASR à 250 / 205 V : oracle = le relais
s'ouvre de lui-même. Seuils d'origine restaurés en fin de test et
vérifiés après reboot. Gate : `tuya_thresholds: true` dans station.yaml.

**§5.4 Wi-Fi écrit le 2026-11-25, à valider sur cible** (SBC Raspberry Pi
attendu fin décembre 2026) : `drivers/wifi_ap.py` coupe/relance `hostapd`
par SSH (`BatchMode`, sudoers dédié), `scripts/sbc/install_hostapd.sh`
installe l'AP « Zce-Group » ponté sur l'Ethernet du LAN du banc, section
`wifi_ap` de station.yaml, marqueur `wifi`. Le test coupe l'AP
`outage_s` (120 s > 3 essais avec backoff), puis vérifie la reprise sans
intervention, `ERROR_WIFI_CONN_LOST` reçu puis purgé sur `errors`, et au
journal (BLE) une seule paire WIFI_DISCONNECTED/WIFI_CONNECTED, ERROR
code 14 MEDIUM puis ERROR_CLEARED, sans BOOT.

À venir, dans l'ordre de la roadmap SPEC-1.1 §5 :

1. fin de phase 1 : ré-énumération USB Serial/JTAG (produit EM) — à
   éprouver par le §6 ;
2. phase 2 : NPA701 (manuel `doc/Remote_Control_SCPI…`), charge commutée,
   §4 télémétrie avec oracle métrologique, seuils tension par l'ASR ;
3. phase 3 : fixture CSMS OCPP (paquet `ocpp`), paramétrage produit/backend ;
4. phase 4 : poste banc dédié (SBC), nightly, archivage des rapports,
   génération de la fiche d'exécution xlsx depuis les résultats.

**Phase 4 rapport, écrite le 2026-11-25** (`report.py`, hooks dans
`conftest.py`, vérifiée à blanc contre le modèle réel) : à la fin de
chaque passe, `log/` reçoit les résultats JSON, un rapport HTML autonome
(en-tête du poste, tableau des tests avec durée et message d'échec,
sorties capturées, statuts par cas) et la fiche xlsx remplie par
openpyxl : « Fiche de validation » (produit, sérial, version lue par BLE,
profil, `west list`, SSID, testeur = utilisateur du poste, date, banc,
zones), « Plan de test » (statut G, notes H, testeur K par identifiant de
cas), « Anomalies » (une ligne « Ouverte » par cas NOK). Les formules de
synthèse du modèle sont conservées. Le rapport n'échoue jamais la
session : un modèle absent ou un `west` indisponible sont signalés en
observations. Portable : aucun chemin Windows en dur, le poste de banc
peut être sous Linux.
