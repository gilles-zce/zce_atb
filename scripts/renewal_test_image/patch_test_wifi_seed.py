"""TEST-ONLY patch for the renewal test image (never committed).

If no customer network is stored, seed one from the floor Wi-Fi the bootstrap
claim wrote in provision/wifi_ssid|wifi_pass, so the product reaches the
network and runs its identity renewal without a SoftAP pairing.
Usage: python patch_test_wifi_seed.py apply|revert <checkout ZCE_PLUG>
"""
import pathlib
import sys

p = pathlib.Path(r"C:\workspace\zce_plug_workspace\wt_not_after\main\main.c")
MARK = "/* ZCE_TEST_ONLY_WIFI_SEED */"
OLD = '''        wifi_network_t w_net[MAX_NETWORKS];
        ret = wifi_init_networks(w_net);
'''
NEW = '''        wifi_network_t w_net[MAX_NETWORKS];
        ret = wifi_init_networks(w_net);
        ''' + MARK + '''
        if (w_net[0].ssid[0] == '\\0') {
            wifi_network_t seed = {0};
            if (ESP_OK == provision_load("wifi_ssid", seed.ssid, sizeof(seed.ssid)) &&
                ESP_OK == provision_load("wifi_pass", seed.password, sizeof(seed.password)) &&
                seed.ssid[0] != '\\0') {
                ESP_LOGW(TAG, "TEST IMAGE: seeding Wi-Fi '%s' from the claim", seed.ssid);
                wifi_storage_update_or_add(&seed);
                ret = wifi_init_networks(w_net);
            }
        }
'''
INC_OLD = '#include "wifi_storage.h"\n'
INC_NEW = '#include "wifi_storage.h"\n#include "provision_store.h" ' + MARK + '\n'

s = p.read_bytes().decode("utf-8")
crlf = "\r\n" in s
s = s.replace("\r\n", "\n")
if sys.argv[1] == "apply":
    assert MARK not in s
    assert s.count(OLD) == 1 and s.count(INC_OLD) == 1
    s = s.replace(OLD, NEW).replace(INC_OLD, INC_NEW)
else:
    assert MARK in s
    s = s.replace(NEW, OLD).replace(INC_NEW, INC_OLD)
    assert MARK not in s
p.write_bytes((s.replace("\n", "\r\n") if crlf else s).encode("utf-8"))
print(sys.argv[1], "done")
