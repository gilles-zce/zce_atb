#!/usr/bin/env bash
# Installe l'AP Wi-Fi pilotable du banc sur le SBC (Raspberry Pi 3+ / OS officiel).
#
# Le Wi-Fi intégré (wlan0) devient un point d'accès « Zce-Group » PONTÉ sur
# l'Ethernet (eth0) du LAN du banc : la prise obtient son adresse du LAN comme
# aujourd'hui et ses URIs backend ne changent pas. Le banc coupe/relance l'AP
# par `sudo systemctl stop|start hostapd` en SSH (zce_atb.drivers.wifi_ap).
#
# Usage (sur le Pi, en root) :
#   sudo SSID=Zce-Group COUNTRY=FR BENCH_USER=zce ./install_hostapd.sh
# Le mot de passe WPA2 est lu dans /etc/hostapd/zce.psk (une ligne), à créer
# AVANT : il ne transite ni par ce dépôt ni par la ligne de commande.
set -euo pipefail

SSID="${SSID:-Zce-Group}"
COUNTRY="${COUNTRY:-FR}"
BENCH_USER="${BENCH_USER:-zce}"
CHANNEL="${CHANNEL:-6}"
PSK_FILE=/etc/hostapd/zce.psk

[[ $EUID -eq 0 ]] || { echo "à lancer en root (sudo)"; exit 1; }
[[ -s $PSK_FILE ]] || { echo "créer $PSK_FILE (mot de passe WPA2 de $SSID, une ligne) puis relancer"; exit 1; }
chmod 600 "$PSK_FILE"

apt-get update -q
DEBIAN_FRONTEND=noninteractive apt-get install -y -q hostapd bridge-utils

# wlan0 n'est plus un client : wpa_supplicant et NetworkManager ne doivent pas le gérer.
rfkill unblock wlan || true
systemctl disable --now wpa_supplicant.service 2>/dev/null || true
if command -v nmcli >/dev/null 2>&1; then
  nmcli device set wlan0 managed no || true
fi

# Pont br0 = eth0 + wlan0 (hostapd ajoute wlan0 au pont lui-même via bridge=).
cat > /etc/systemd/network/10-br0.netdev <<'NETDEV'
[NetDev]
Name=br0
Kind=bridge
NETDEV
cat > /etc/systemd/network/20-br0-eth0.network <<'NET'
[Match]
Name=eth0
[Network]
Bridge=br0
NET
cat > /etc/systemd/network/30-br0.network <<'NET'
[Match]
Name=br0
[Network]
DHCP=yes
NET
systemctl enable --now systemd-networkd

cat > /etc/hostapd/hostapd.conf <<CONF
interface=wlan0
bridge=br0
driver=nl80211
country_code=$COUNTRY
ieee80211d=1
hw_mode=g
channel=$CHANNEL
ieee80211n=1
wmm_enabled=1
ssid=$SSID
auth_algs=1
wpa=2
wpa_key_mgmt=WPA-PSK
rsn_pairwise=CCMP
wpa_passphrase=$(head -n1 "$PSK_FILE")
CONF
chmod 600 /etc/hostapd/hostapd.conf
sed -i 's|^#\?DAEMON_CONF=.*|DAEMON_CONF="/etc/hostapd/hostapd.conf"|' /etc/default/hostapd
systemctl unmask hostapd
systemctl enable --now hostapd

# Le compte du banc pilote le service sans mot de passe, et rien d'autre.
id "$BENCH_USER" >/dev/null 2>&1 || useradd -m -s /bin/bash "$BENCH_USER"
cat > /etc/sudoers.d/zce-bench-hostapd <<SUDO
$BENCH_USER ALL=(root) NOPASSWD: /usr/bin/systemctl stop hostapd, /usr/bin/systemctl start hostapd, /usr/bin/systemctl restart hostapd
SUDO
chmod 440 /etc/sudoers.d/zce-bench-hostapd

systemctl is-active hostapd && echo "AP $SSID actif sur wlan0 (pont br0 <-> eth0)"
echo "Ensuite : copier la clé publique SSH du poste de banc dans ~$BENCH_USER/.ssh/authorized_keys,"
echo "puis dans station.yaml : wifi_ap.host = $(hostname).local, wifi_ap.user = $BENCH_USER."
