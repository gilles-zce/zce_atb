# SBC du banc — AP Wi-Fi pilotable (§5.4)

Raspberry Pi 3 ou supérieur, OS officiel Raspberry Pi OS, Ethernet sur le LAN
du banc. Le Wi-Fi intégré devient le point d'accès **Zce-Group** (même SSID et
mot de passe que l'AP actuel, qu'il remplace), **ponté** sur l'Ethernet : la
prise reste sur le sous-réseau du poste de banc, ses URIs backend ne changent
pas. Si le Wi-Fi intégré se révèle insuffisant (portée, mode AP instable),
un dongle USB en `wlan1` se substitue en changeant `interface=` dans
`/etc/hostapd/hostapd.conf`.

1. Créer `/etc/hostapd/zce.psk` (mot de passe WPA2, une ligne, `chmod 600`).
2. `sudo SSID=Zce-Group COUNTRY=FR BENCH_USER=zce ./install_hostapd.sh`
3. Copier la clé publique SSH du poste de banc dans
   `/home/zce/.ssh/authorized_keys` (connexion sans mot de passe, `BatchMode`).
4. Dans `station.yaml` du poste : `wifi_ap.host`, `wifi_ap.user`, et si besoin
   `wifi_ap.key`. Vérifier : `ssh zce@<host> systemctl is-active hostapd`.

Le banc n'exécute sur le Pi que `sudo systemctl stop|start|restart hostapd`
(règle sudoers dédiée) et `systemctl is-active hostapd`.

DHCP : par défaut, c'est le routeur du LAN du banc qui sert les adresses à
travers le pont. Si le Pi doit être lui-même la passerelle du LAN de banc,
ajouter `dnsmasq` sur `br0` (hors périmètre de ce script).
