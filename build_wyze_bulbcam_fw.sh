#!/usr/bin/env bash
# SPDX-License-Identifier: MIT
# End-to-end reproducible Thingino GPL firmware build & verification driver
# for Wyze Bulb Cam (Ingenic T41NQ + GC3003A + ATBM6062S).
set -euo pipefail
export PATH="/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"

REPO="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
WORKTREE="${THINGINO_WORKTREE:-$HOME/wyze-bulbcam-thingino}"
CAMERA="wyze_bulbcam_t41nq_gc3003a_atbm6062s"

echo "=== [1/5] Generating zero-CDN Apple HIG Web UI & OpenAPI 3.0.3 ==="
python3 "$REPO/web/build_apple_webui.py"

echo "=== [2/5] Syncing board profile & packages into $WORKTREE (LF-normalized) ==="
REPO="$REPO" WORKTREE="$WORKTREE" python3 - <<'PY'
import os, pathlib, shutil

repo = pathlib.Path(os.environ["REPO"])
wt = pathlib.Path(os.environ["WORKTREE"])
text_ext = {".c", ".h", ".mk", ".in", ".sh", ".cgi", ".json", ".html", ".css", ".js", ".dtsi", ".dts", ".txt", ".md", ""}

def sync_tree(src: pathlib.Path, dst: pathlib.Path):
    if dst.exists():
        shutil.rmtree(dst)
    dst.mkdir(parents=True, exist_ok=True)
    for root, dirs, files in os.walk(src):
        rel = pathlib.Path(root).relative_to(src)
        (dst / rel).mkdir(parents=True, exist_ok=True)
        for fn in files:
            s = pathlib.Path(root) / fn
            d = dst / rel / fn
            if s.suffix.lower() in text_ext or fn.startswith("S") or fn.endswith("_defconfig"):
                raw = s.read_bytes().replace(b"\r\n", b"\n")
                d.write_bytes(raw)
            else:
                shutil.copy2(s, d)
            if fn.endswith((".sh", ".cgi")) or fn.startswith("S") or fn in ("cctv-factory-reset", "console-auth", "console-getty", "usb-console-getty", "usb-sdcard", "usb-recv", "wyze-app-flash", "wyze-wifi-apply", "ssh-ctl", "wyze-ai-ctl"):
                d.chmod(0o755)

sync_tree(repo / "board/wyze_bulbcam_t41nq_gc3003a_atbm6062s", wt / "configs/cameras/wyze_bulbcam_t41nq_gc3003a_atbm6062s")
sync_tree(repo / "packages/thingino-bulbctl", wt / "package/thingino-bulbctl")
sync_tree(repo / "packages/thingino-fusslink", wt / "package/thingino-fusslink")
sync_tree(repo / "packages/thingino-nna-ai", wt / "package/thingino-nna-ai")
sync_tree(repo / "packages/thingino-apple-webui", wt / "package/thingino-apple-webui")

# Sync GPL-2.0 ATBM6062S SDIO device-ID patches & configure BLE-Comb FW + wifi_bt_comb=1
atbm_pkg = wt / "package/wifi-atbm6062s"
for old_p in atbm_pkg.glob("*.patch"):
    old_p.unlink()
for p in sorted((repo / "patches/wifi-atbm6062s").glob("*.patch")):
    (atbm_pkg / p.name).write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    print(f"[OK] Synced patch {p.name} into package/wifi-atbm6062s/")
for py_p in sorted((repo / "patches/wifi-atbm6062s").glob("*.py")):
    dst_py = atbm_pkg / py_p.name
    dst_py.write_bytes(py_p.read_bytes().replace(b"\r\n", b"\n"))
    dst_py.chmod(0o755)
    print(f"[OK] Synced helper {py_p.name} into package/wifi-atbm6062s/")

# Sync GPL-3.0 GC3003A T41 PA18 reset & invalid-GPIO guard patch into package/ingenic-sdk/
sdk_pkg = wt / "package/ingenic-sdk"
for p in sorted((repo / "patches/ingenic-sdk").glob("*.patch")):
    (sdk_pkg / p.name).write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    print(f"[OK] Synced patch {p.name} into package/ingenic-sdk/")

# Sync GPL-2.0 T41 INNO USB PHY peripheral re-init patch into package/all-patches/linux/4.4.94/soc/t41/
t41_patch_dir = wt / "package/all-patches/linux/4.4.94/soc/t41"
for p in sorted((repo / "patches/linux-4.4.94-t41").glob("*.patch")):
    (t41_patch_dir / p.name).write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    print(f"[OK] Synced patch {p.name} into package/all-patches/linux/4.4.94/soc/t41/")

# Sync ISC thingino-uhttpd X-CCTV-Request CGI header patch into package/thingino-uhttpd/
uh_pkg = wt / "package/thingino-uhttpd"
for p in sorted((repo / "patches/thingino-uhttpd").glob("*.patch")):
    (uh_pkg / p.name).write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    print(f"[OK] Synced patch {p.name} into package/thingino-uhttpd/")

# Sync GPL-2.0 T41 daynightd ISP-m0 parser + 100 ms ircut pulse patch into package/thingino-daynightd/files/
import subprocess
subprocess.run(
    ["python3", str(repo / "patches/thingino-daynightd/patch_daynightd_t41.py"), str(wt / "package/thingino-daynightd/files")],
    check=True,
)

# Sync GPL-3.0 prudynt-t wall-clock fMP4 video PTS patch into package/prudynt-t/
pr_pkg = wt / "package/prudynt-t"
for p in sorted((repo / "patches/prudynt-t").glob("*.patch")):
    (pr_pkg / p.name).write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    print(f"[OK] Synced patch {p.name} into package/prudynt-t/")

# Pin Lu-Fi/openimp & Lu-Fi/open-tx-isp to verified 2026-12-12 next commits:
# - openimp 71b8052c4: T41 push-model encoder + VPU1 hardware JPEG over IVDC
# - open-tx-isp d5c20f833: T41 MXUv3 local TMO (#1268), HV flip LSC (#1323),
#   IVDC ISR guard (#1318), awb_dim=1 (#1303), rawinject prealloc=0 default
OPENIMP_PIN="71b8052c4389285144bb2cc46f6ab81682224a3b"
OPENTX_PIN="d5c20f833c9a3ce732763f4a11abd2e6e5b8f523"

oimp_pkg = wt / "package/openimp"
oimp_mk = oimp_pkg / "openimp.mk"
oimp_txt = oimp_mk.read_text()
import re as _re
oimp_txt_new = _re.sub(r'^OPENIMP_VERSION\s*=.*$', f'OPENIMP_VERSION = {OPENIMP_PIN}', oimp_txt, flags=_re.M)
if oimp_txt_new != oimp_txt:
    oimp_mk.write_text(oimp_txt_new)
    print(f"[OK] Pinned openimp -> {OPENIMP_PIN[:12]}")
oimp_hash = oimp_pkg / "openimp.hash"
if oimp_hash.exists():
    oimp_hash.unlink()
for old_p in oimp_pkg.glob("*.patch"):
    old_p.unlink()
for p in sorted((repo / "patches/openimp").glob("*.patch")):
    (oimp_pkg / p.name).write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
    print(f"[OK] Synced patch {p.name} into package/openimp/")

otx_pkg = wt / "package/open-tx-isp"
otx_mk = otx_pkg / "open-tx-isp.mk"
otx_txt = otx_mk.read_text()
otx_txt_new = _re.sub(r'^OPEN_TX_ISP_VERSION\s*=.*$', f'OPEN_TX_ISP_VERSION = {OPENTX_PIN}', otx_txt, flags=_re.M)
if otx_txt_new != otx_txt:
    otx_mk.write_text(otx_txt_new)
    print(f"[OK] Pinned open-tx-isp -> {OPENTX_PIN[:12]}")
otx_hash = otx_pkg / "open-tx-isp.hash"
if otx_hash.exists():
    otx_hash.unlink()
for old_p in otx_pkg.glob("*.patch"):
    old_p.unlink()
if (repo / "patches/open-tx-isp").exists():
    for p in sorted((repo / "patches/open-tx-isp").glob("*.patch")):
        (otx_pkg / p.name).write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
        print(f"[OK] Synced patch {p.name} into package/open-tx-isp/")

atbm_mk = atbm_pkg / "wifi-atbm6062s.mk"
atbm_txt = atbm_mk.read_text()
atbm_changed = False
if "ATBM6062S_MODULE_OPTS = atbm_printk_mask=0\n" in atbm_txt:
    atbm_txt = atbm_txt.replace(
        "ATBM6062S_MODULE_OPTS = atbm_printk_mask=0\n",
        "ATBM6062S_MODULE_OPTS = atbm_printk_mask=0 wifi_bt_comb=1\n",
        1,
    )
    atbm_changed = True
if "cronus_SDIO_NoBLE_SDIO_svn19514_24M_wifi6phy_DCDC.bin" in atbm_txt:
    atbm_txt = atbm_txt.replace(
        "cronus_SDIO_NoBLE_SDIO_svn19514_24M_wifi6phy_DCDC.bin",
        "cronus_SDIO_24M_SDIO_svn19514_WiFiBLEComb_DCDC.bin",
        1,
    )
    atbm_changed = True
old_cfg80211 = (
    "\t# Must disable kernel's CFG80211, driver provides its own.\n"
    "\t$(call KCONFIG_DISABLE_OPT,CONFIG_CFG80211)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_MAC80211,y)\n"
)
new_cfg80211 = (
    "\t# Build kernel CFG80211/MAC80211 and crypto ciphers as modules (fits 1600k T41 NOR kernel).\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CFG80211,m)\n"
    "\t$(call KCONFIG_ENABLE_OPT,CONFIG_CFG80211_WEXT)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_MAC80211,m)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CRYPTO_ARC4,m)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CRYPTO_CCM,m)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CRYPTO_CTR,m)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CRYPTO_GCM,m)\n"
)
if old_cfg80211 in atbm_txt:
    atbm_txt = atbm_txt.replace(old_cfg80211, new_cfg80211, 1)
    atbm_changed = True
old_copy_kbuild = "\tcp $(@D)/Kbuild.4.4 $(@D)/Kbuild\n"
new_copy_kbuild = (
    "\t# Disable broken MIPS32le software TSO/SG/GRO (matches stock Wyze atbm606x_wifi6_sdio.ko)\n"
    "\t$(SED) 's/^ccflags-y += -DCONFIG_ATBM_SUPPORT_\\(SG\\|TSO\\|GRO\\|GRO_AGGR\\)/#&/' $(@D)/hal_apollo/Makefile\n"
    "\tcp $(@D)/Kbuild.4.4 $(@D)/Kbuild\n"
)
if old_copy_kbuild in atbm_txt and "CONFIG_ATBM_SUPPORT_" not in atbm_txt:
    atbm_txt = atbm_txt.replace(old_copy_kbuild, new_copy_kbuild, 1)
    atbm_changed = True
if old_copy_kbuild in atbm_txt and "patch_atbm_powersave.py" not in atbm_txt:
    atbm_txt = atbm_txt.replace(
        old_copy_kbuild,
        "\t# Disable Wi-Fi STA power-save by default and expose cfg80211 set_power_mgmt\n"
        "\tpython3 $(WIFI_ATBM6062S_PKGDIR)/patch_atbm_powersave.py $(@D)\n"
        + old_copy_kbuild,
        1,
    )
    atbm_changed = True
if atbm_changed:
    atbm_mk.write_text(atbm_txt)
    print("[OK] Configured wifi-atbm6062s.mk for BLE-Comb FW, wifi_bt_comb=1, modular cfg80211/mac80211/crypto, and disabled broken TSO/SG/GRO")

# Fix /etc/fw_env.config to 0x10000 (64 KiB env) matching custom-fork U-Boot CONFIG_ENV_SIZE=0x10000
fw_env = wt / "overlay/etc/fw_env.config"
if fw_env.exists() and "0x8000" in fw_env.read_text():
    fw_env.write_text("/dev/mtd1 0x0 0x10000\n")
    print("[OK] Updated overlay/etc/fw_env.config to 0x10000 (64 KiB)")

# Fix exfat-nofuse.mk kernelrelease submake printing directory banner
exfat_mk = wt / "package/exfat-nofuse/exfat-nofuse.mk"
if exfat_mk.exists():
    ex_txt = exfat_mk.read_text()
    old_ex = '$(MAKE) -s -C $(LINUX_DIR) kernelrelease'
    new_ex = '$(MAKE) --no-print-directory -s -C $(LINUX_DIR) kernelrelease'
    if old_ex in ex_txt:
        exfat_mk.write_text(ex_txt.replace(old_ex, new_ex, 1))
        print("[OK] Fixed exfat-nofuse.mk --no-print-directory kernelrelease")

# Idempotently wire packages into Config.in
cfg_in = wt / "Config.in"
txt = cfg_in.read_text()
anchor = 'source "$BR2_EXTERNAL_THINGINO_PATH/package/thingino-webui/Config.in"'
additions = [
    'source "$BR2_EXTERNAL_THINGINO_PATH/package/thingino-apple-webui/Config.in"',
    'source "$BR2_EXTERNAL_THINGINO_PATH/package/thingino-bulbctl/Config.in"',
    'source "$BR2_EXTERNAL_THINGINO_PATH/package/thingino-fusslink/Config.in"',
    'source "$BR2_EXTERNAL_THINGINO_PATH/package/thingino-nna-ai/Config.in"',
]
missing = [a for a in additions if a not in txt]
if missing:
    assert anchor in txt, "Config.in webui anchor not found"
    txt = txt.replace(anchor, anchor + "\n" + "\n".join(missing), 1)
    cfg_in.write_text(txt)
    print("[OK] Registered packages in Config.in")

# Ensure thingino-webui.mk skips CDN/Bootstrap rewrite hooks when thingino-apple-webui replaces UI
wmk = wt / "package/thingino-webui/thingino-webui.mk"
wtxt = wmk.read_text()
old_hook = 'ROOTFS_PRE_CMD_HOOKS += THINGINO_WEBUI_OFFLINE_REWRITE'
if 'ifneq ($(BR2_PACKAGE_THINGINO_APPLE_WEBUI),y)\nROOTFS_PRE_CMD_HOOKS += THINGINO_WEBUI_OFFLINE_REWRITE' not in wtxt:
    wtxt = wtxt.replace(
        old_hook,
        'ifneq ($(BR2_PACKAGE_THINGINO_APPLE_WEBUI),y)\n' + old_hook + '\nendif',
        1
    )
    wtxt = wtxt.replace(
        'ifeq ($(BR2_PACKAGE_THINGINO_WEBUI),y)\nROOTFS_PRE_CMD_HOOKS += THINGINO_WEBUI_FINAL_ASSET_TAG\nendif',
        'ifeq ($(BR2_PACKAGE_THINGINO_WEBUI),y)\nifneq ($(BR2_PACKAGE_THINGINO_APPLE_WEBUI),y)\nROOTFS_PRE_CMD_HOOKS += THINGINO_WEBUI_FINAL_ASSET_TAG\nendif\nendif',
        1
    )
    wmk.write_text(wtxt)
    print("[OK] Guarded thingino-webui CDN hooks when thingino-apple-webui is active")

# Match master's 320 KiB U-Boot partition & 0x50000 env offset for custom-fork T41 U-Boot (zero overlap)
mk = wt / "Makefile"
mk_txt = mk.read_text()
if "U_BOOT_SIZE_KB := 192\n" in mk_txt:
    mk_txt = mk_txt.replace(
        "U_BOOT_SIZE_KB := 192\n",
        "U_BOOT_SIZE_KB := $(if $(filter custom-fork,$(THINGINO_UBOOT_VERSION_TAG)),320,192)\n",
        1
    )
    mk.write_text(mk_txt)
    print("[OK] Set U_BOOT_SIZE_KB=320 for custom-fork T41 U-Boot")

sfcnor = wt / "configs/uboot/layout/sfcnor.config"
sf_txt = sfcnor.read_text()
if "CONFIG_ENV_OFFSET=0x30000" in sf_txt:
    sfcnor.write_text(sf_txt.replace("CONFIG_ENV_OFFSET=0x30000", "CONFIG_ENV_OFFSET=0x50000", 1))
    print("[OK] Updated sfcnor.config CONFIG_ENV_OFFSET=0x50000 to match 320k boot partition")

# Run Apple HIG Web UI replacement & 64 KiB fw_env.config sync at the end of scripts/rootfs_script.sh
rsh = wt / "scripts/rootfs_script.sh"
rtxt = rsh.read_text()
marker = "# --- thingino-apple-webui post-build replacement ---"
hook = r"""
# --- thingino-apple-webui post-build replacement ---
if grep -q '^BR2_PACKAGE_THINGINO_APPLE_WEBUI=y' "${BR2_CONFIG:-/dev/null}" 2>/dev/null || [ -f "${TARGET_DIR}/var/www/openapi.json" ]; then
    rm -rf "${TARGET_DIR}"/usr/lib/modules/make\[* "${TARGET_DIR}"/lib/modules/make\[*
    printf '/dev/mtd1 0x0 0x10000\n' > "${TARGET_DIR}/etc/fw_env.config"
    rm -f "${TARGET_DIR}"/var/www/*.html "${TARGET_DIR}"/var/www/index.cgi
    rm -rf "${TARGET_DIR}/var/www/a" "${TARGET_DIR}/var/www-portal/portal.min.css" "${TARGET_DIR}/var/www-portal/portal.min.js" "${TARGET_DIR}/var/www-portal/logo.svg" "${TARGET_DIR}/var/www-portal/x/api.cgi"
    mkdir -p "${TARGET_DIR}/var/www/a"
    APPLE_SRC="${BR2_EXTERNAL_THINGINO_PATH:-$HOME/wyze-bulbcam-thingino}/package/thingino-apple-webui/files"
    install -D -m 0644 "${APPLE_SRC}/www/index.html" "${TARGET_DIR}/var/www/index.html"
    install -D -m 0644 "${APPLE_SRC}/www/setup.html" "${TARGET_DIR}/var/www/setup.html"
    install -D -m 0644 "${APPLE_SRC}/www/docs.html" "${TARGET_DIR}/var/www/docs.html"
    install -D -m 0644 "${APPLE_SRC}/www/openapi.json" "${TARGET_DIR}/var/www/openapi.json"
    install -D -m 0644 "${APPLE_SRC}/www/setup.html" "${TARGET_DIR}/var/www-portal/index.html"
    install -D -m 0755 "${APPLE_SRC}/www-portal/x/portal.cgi" "${TARGET_DIR}/var/www-portal/x/portal.cgi"
    install -D -m 0755 "${APPLE_SRC}/www/x/api.cgi" "${TARGET_DIR}/var/www/x/api.cgi"
    install -D -m 0755 "${APPLE_SRC}/www/x/legacy-url-recovery.cgi" "${TARGET_DIR}/var/www/x/legacy-url-recovery.cgi"
fi
# --- Wyze Bulb Cam serial consoles (UART + USB ttyGS0, passwordless by default; Web UI toggleable) & SDIO 1.8V guard ---
if [ -x "${TARGET_DIR}/usr/sbin/console-getty" ] && [ -f "${TARGET_DIR}/etc/inittab" ]; then
    sed -i 's|^console::respawn:.*|console::respawn:/usr/sbin/console-getty|' "${TARGET_DIR}/etc/inittab"
fi
if [ -x "${TARGET_DIR}/usr/sbin/usb-console-getty" ] && [ -f "${TARGET_DIR}/etc/inittab" ]; then
    if ! grep -q 'usb-console-getty' "${TARGET_DIR}/etc/inittab"; then
        sed -i '/^console::respawn:/a ::respawn:/usr/sbin/usb-console-getty' "${TARGET_DIR}/etc/inittab"
    fi
fi
if [ -f "${TARGET_DIR}/sbin/gpio" ]; then
    python3 - "${TARGET_DIR}/sbin/gpio" <<'PYGPIO'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
old_sv = 'set_value() {\n\tset_direction "out"\n\techo "$1" >"$gpiodir/gpio$pin/value"\n}'
new_sv = (
    'set_value() {\n'
    '\t# Use atomic sysfs direction ("high"/"low") so setting a pin high never\n'
    '\t# glitches it LOW first (which hardware-resets ATBM6062-S40 on GPIO 72).\n'
    '\tif [ "$1" = "1" ]; then\n'
    '\t\tset_direction "high"\n'
    '\telse\n'
    '\t\tset_direction "low"\n'
    '\tfi\n'
    '}'
)
if old_sv in s:
    p.write_text(s.replace(old_sv, new_sv, 1))
PYGPIO
fi
if [ -f "${TARGET_DIR}/etc/init.d/S36wireless" ]; then
    python3 - "${TARGET_DIR}/etc/init.d/S36wireless" <<'PYWI'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
# Clean any accidental older sed line
s = s.replace("t\tdevmem 0x10010104 32 0x8 >/dev/null 2>&1 || true\n", "")
old_mmc = '\t\techo "Send INSERT to MMC1"\n\t\tmmc 1\n'
new_mmc = (
    '\t\tdevmem 0x10010104 32 0x8 >/dev/null 2>&1 || true\n'
    '\t\tif [ -z "$(ls -A /sys/bus/sdio/devices/mmc1:* 2>/dev/null)" ]; then\n'
    '\t\t\techo "Send INSERT to MMC1"\n'
    '\t\t\tmmc 1\n'
    '\t\t\t_w=0\n'
    '\t\t\twhile [ -z "$(ls -A /sys/bus/sdio/devices/mmc1:* 2>/dev/null)" ] && [ "$_w" -lt 30 ]; do\n'
    '\t\t\t\tusleep 100000\n'
    '\t\t\t\t_w=$((_w + 1))\n'
    '\t\t\tdone\n'
    '\t\t\tsleep 1\n'
    '\t\telse\n'
    '\t\t\techo "MMC1 SDIO device already enumerated"\n'
    '\t\tfi\n'
)
if old_mmc in s and "already enumerated" not in s:
    s = s.replace(old_mmc, new_mmc, 1)
s = s.replace(
    'grep -q $IFACE /proc/net/wireless && break',
    '[ -d "/sys/class/net/$IFACE" ] && break',
)
old_ps_anchor = '\t# play /usr/share/sounds/wificonnected.opus\n'
new_ps_anchor = (
    '\t# Disable Wi-Fi power-save for low-latency H.264 streaming\n'
    '\tcommand -v iwconfig >/dev/null 2>&1 && iwconfig "$IFACE" power off >/dev/null 2>&1 || true\n'
    '\t# play /usr/share/sounds/wificonnected.opus\n'
)
if old_ps_anchor in s and 'iwconfig "$IFACE" power off' not in s:
    s = s.replace(old_ps_anchor, new_ps_anchor, 1)
p.write_text(s)
PYWI
fi
if [ -f "${TARGET_DIR}/etc/init.d/S38wpa_supplicant" ]; then
    python3 - "${TARGET_DIR}/etc/init.d/S38wpa_supplicant" <<'PYWPA'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()

# 1) Allow open Wi-Fi networks (ssid= + key_mgmt=NONE, no psk=) to enter STA client mode
old_open = "elif ! grep -q 'psk=' $CONFIG >/dev/null; then"
new_open = "elif ! grep -q 'psk=' $CONFIG >/dev/null && ! grep -q 'key_mgmt=NONE' $CONFIG >/dev/null; then"
if old_open in s:
    s = s.replace(old_open, new_open, 1)

# 2) Keep Setup AP active indefinitely until Wi-Fi is configured (disable 600s portal_timeout)
old_pt = (
    'portal_timeout() {\n'
    '\tsleep 600\n'
    '\t# Portal was already configured or already fell back; do nothing.\n'
    '\t[ -f "$PORTAL_MODE_FLAG" ] || return 0\n'
    '\tplay /usr/share/sounds/configurationportalisdown.opus\n'
    '\tif preset_available; then\n'
    '\t\tfallback_to_preset\n'
    '\telse\n'
    '\t\t$0 stop\n'
    '\tfi\n'
    '}'
)
new_pt = (
    'portal_timeout() {\n'
    '\t# Wyze Bulb Cam policy: keep Setup AP active indefinitely until Wi-Fi is configured.\n'
    '\treturn 0\n'
    '}'
)
if old_pt in s:
    s = s.replace(old_pt, new_pt, 1)
old_pt_call = '\tlog "Start timeout countdown"\n\tportal_timeout &'
new_pt_call = '\tlog "Setup AP stays active indefinitely until Wi-Fi is configured"'
if old_pt_call in s:
    s = s.replace(old_pt_call, new_pt_call, 1)

# 3) Fallback to hostapd if wpa_supplicant AP mode does not come up on ATBM6062S
old_fail = (
    '\tif ! ap_is_up; then\n'
    '\t\tlog -c 160 "ERROR: portal AP is not up; not starting DHCP/DNS" >&2\n'
    '\t\tlog "Portal AP config: $(tr \'\\n\' \' \' <"$PORTAL_CONF")"\n'
    '\t\tlog "Portal AP status: $(wpa_cli -p /run/wpa_supplicant -i "$IFACE" status 2>&1 | tr \'\\n\' \' \')"\n'
    '\t\tlog "wpa_supplicant processes: $(pgrep -x wpa_supplicant 2>/dev/null | wc -l)"\n'
    '\t\tplay /usr/share/sounds/configurationportalisdown.opus 2>/dev/null\n'
    '\t\tfallback_to_preset && return 0\n'
    '\t\treturn 1\n'
    '\tfi'
)
new_fail = (
    '\tif ! ap_is_up && [ -x /usr/sbin/hostapd ]; then\n'
    '\t\tlog -c 142 "wpa_supplicant AP not ready; falling back to hostapd for Setup AP"\n'
    '\t\tstart-stop-daemon -K -q -x $DAEMON_FULL 2>/dev/null || true\n'
    '\t\tsleep 1\n'
    '\t\tip link set $IFACE down 2>/dev/null || true\n'
    '\t\tmac_address=$(ip link show $IFACE 2>/dev/null | awk \'/ether/ {print $2}\')\n'
    '\t\tlast_two=$(echo "$mac_address" | awk -F: \'{print $(NF-1) $NF}\')\n'
    '\t\t[ -n "$last_two" ] || last_two="bulb"\n'
    '\t\tcat >/run/hostapd.portal.conf <<-HAPEOF\n'
    '\t\t\tinterface=$IFACE\n'
    '\t\t\tdriver=nl80211\n'
    '\t\t\tssid=THINGINO-${last_two}\n'
    '\t\t\thw_mode=g\n'
    '\t\t\tchannel=1\n'
    '\t\t\twmm_enabled=1\n'
    '\t\t\tauth_algs=1\n'
    '\t\tHAPEOF\n'
    '\t\t/usr/sbin/hostapd -B -P /run/hostapd.portal.pid /run/hostapd.portal.conf >/tmp/hostapd-portal.log 2>&1 || true\n'
    '\t\tsleep 2\n'
    '\t\tip address replace ${PORTAL_IP}/24 dev $IFACE 2>/dev/null || true\n'
    '\t\tip link set $IFACE up 2>/dev/null || true\n'
    '\t\tip route replace ${PORTAL_CNET}.0/24 dev $IFACE 2>/dev/null || true\n'
    '\tfi\n'
    '\tif ! ap_is_up && ! pgrep -x hostapd >/dev/null 2>&1; then\n'
    '\t\tlog -c 160 "ERROR: portal AP is not up; not starting DHCP/DNS" >&2\n'
    '\t\tlog "Portal AP config: $(tr \'\\n\' \' \' <"$PORTAL_CONF")"\n'
    '\t\tlog "Portal AP status: $(wpa_cli -p /run/wpa_supplicant -i "$IFACE" status 2>&1 | tr \'\\n\' \' \')"\n'
    '\t\tlog "wpa_supplicant processes: $(pgrep -x wpa_supplicant 2>/dev/null | wc -l)"\n'
    '\t\tplay /usr/share/sounds/configurationportalisdown.opus 2>/dev/null\n'
    '\t\tfallback_to_preset && return 0\n'
    '\t\treturn 1\n'
    '\tfi'
)
if old_fail in s and "hostapd.portal.conf" not in s:
    s = s.replace(old_fail, new_fail, 1)

# 4) Tear down hostapd cleanly inside stop_portal() (fixing sentinel so it always applies)
old_stop_portal = (
    '\tlog "Stop wpa_supplicant"\n'
    '\tstart-stop-daemon -K -q -x $DAEMON_FULL\n'
    '\n'
    '\tlog "Remove route ${PORTAL_CNET}.0/24 from $IFACE"\n'
    '\tip route delete ${PORTAL_CNET}.0/24 dev $IFACE\n'
    '\n'
    '\tlog "Remove IP address from $IFACE"\n'
    '\tip address delete dev $IFACE ${PORTAL_IP}/24'
)
new_stop_portal = (
    '\tlog "Stop hostapd (if fallback active)"\n'
    '\tstart-stop-daemon -K -q -x /usr/sbin/hostapd 2>/dev/null || true\n'
    '\trm -f /run/hostapd.portal.conf /run/hostapd.portal.pid\n'
    '\tlog "Stop wpa_supplicant"\n'
    '\tstart-stop-daemon -K -q -x $DAEMON_FULL 2>/dev/null || true\n'
    '\n'
    '\tlog "Remove route ${PORTAL_CNET}.0/24 from $IFACE"\n'
    '\tip route delete ${PORTAL_CNET}.0/24 dev $IFACE 2>/dev/null || true\n'
    '\n'
    '\tlog "Remove IP address from $IFACE"\n'
    '\tip address delete dev $IFACE ${PORTAL_IP}/24 2>/dev/null || true\n'
    '\tip addr flush dev $IFACE 2>/dev/null || true'
)
if old_stop_portal in s and "Stop hostapd (if fallback active)" not in s:
    s = s.replace(old_stop_portal, new_stop_portal, 1)

# 5) In stop(), always tear down active portal/AP flags even if CONFIG was already updated to STA mode
old_stop_case = (
    '\tcase "$mode" in\n'
    '\t\tportal) stop_portal ;;\n'
    '\t\tap) stop_access_point ;;\n'
    '\t\t*) stop_client ;;\n'
    '\tesac'
)
new_stop_case = (
    '\tif [ -f "$PORTAL_MODE_FLAG" ]; then\n'
    '\t\tstop_portal\n'
    '\tfi\n'
    '\tif [ -f "$WLANAP_MODE_FLAG" ]; then\n'
    '\t\tstop_access_point\n'
    '\tfi\n'
    '\tcase "$mode" in\n'
    '\t\tportal) [ -f "$PORTAL_MODE_FLAG" ] && stop_portal || true ;;\n'
    '\t\tap) [ -f "$WLANAP_MODE_FLAG" ] && stop_access_point || true ;;\n'
    '\t\t*) stop_client ;;\n'
    '\tesac'
)
if old_stop_case in s and 'if [ -f "$PORTAL_MODE_FLAG" ]; then' not in s:
    s = s.replace(old_stop_case, new_stop_case, 1)

p.write_text(s)
PYWPA
fi
if [ -f "${TARGET_DIR}/etc/network/if-pre-up.d/disable_wlan" ]; then
    python3 - "${TARGET_DIR}/etc/network/if-pre-up.d/disable_wlan" <<'PYDIS'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
old_np = "! grep -q 'psk=' /etc/wpa_supplicant.conf >/dev/null"
new_np = "! grep -q 'psk=' /etc/wpa_supplicant.conf >/dev/null && ! grep -q 'key_mgmt=NONE' /etc/wpa_supplicant.conf >/dev/null"
if old_np in s and "key_mgmt=NONE" not in s:
    p.write_text(s.replace(old_np, new_np, 1))
PYDIS
fi
# Zero hardcoded external DNS (8.8.8.8 / 9.9.9.9 / 1.1.1.1): use DHCP router DNS by default
mkdir -p "${TARGET_DIR}/etc/default"
printf '# DHCP-assigned router DNS is used by default (zero hardcoded external DNS)\n' > "${TARGET_DIR}/etc/default/resolv.conf"
# Gate Dropbear SSH on /etc/wyze-bulb-ssh.conf (disabled by default; enabled via Web UI, ssh-ctl on, or setting admin password)
if [ -f "${TARGET_DIR}/etc/init.d/S30dropbear" ]; then
    python3 - "${TARGET_DIR}/etc/init.d/S30dropbear" <<'PYSSH'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
old_st = 'start() {\n\tlog -c 15 "Starting dropbear sshd"\n'
new_st = (
    'start() {\n'
    '\tif ! grep -q \'^enabled=1$\' /etc/wyze-bulb-ssh.conf 2>/dev/null; then\n'
    '\t\tlog -c 15 "Dropbear SSH disabled (enable via Web UI, ssh-ctl on, or set admin password)"\n'
    '\t\treturn 0\n'
    '\tfi\n'
    '\tlog -c 15 "Starting dropbear sshd"\n'
)
if old_st in s and "wyze-bulb-ssh.conf" not in s:
    p.write_text(s.replace(old_st, new_st, 1))
PYSSH
fi
if [ -f "${TARGET_DIR}/lib/mdev/automount" ]; then
    python3 - "${TARGET_DIR}/lib/mdev/automount" <<'PYAM'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
old_case = (
    'case "$ACTION" in\n'
    '\tadd | "")\n'
    '\t\tdo_umount\n'
    '\t\tdo_mount\n'
    '\t\t;;\n'
    '\tremove)\n'
    '\t\tdo_umount\n'
    '\t\t;;\n'
    'esac'
)
new_case = (
    'case "$ACTION" in\n'
    '\tadd | "")\n'
    '\t\tif [ -x /usr/sbin/usb-sdcard ]; then\n'
    '\t\t\t/usr/sbin/usb-sdcard hotplug-add "$MDEV"\n'
    '\t\t\t_usb_rc=$?\n'
    '\t\t\t[ "$_usb_rc" -eq 10 ] && exit 0\n'
    '\t\tfi\n'
    '\t\tdo_umount\n'
    '\t\tdo_mount\n'
    '\t\tif [ -x /usr/sbin/usb-sdcard ]; then\n'
    '\t\t\t/usr/sbin/usb-sdcard hotplug-postmount "$MDEV" || true\n'
    '\t\tfi\n'
    '\t\t;;\n'
    '\tremove)\n'
    '\t\tif [ -x /usr/sbin/usb-sdcard ]; then\n'
    '\t\t\t/usr/sbin/usb-sdcard hotplug-remove "$MDEV" || true\n'
    '\t\tfi\n'
    '\t\tdo_umount\n'
    '\t\t;;\n'
    'esac'
)
if old_case in s and "usb-sdcard hotplug-add" not in s:
    p.write_text(s.replace(old_case, new_case, 1))
PYAM
fi
rm -f "${TARGET_DIR}/etc/modules.d/50-usbnet" "${TARGET_DIR}/sbin/usb-role" "${TARGET_DIR}/usr/sbin/usb-role"
rm -rf "${TARGET_DIR}/usr/lib/modules/4.4.94/kernel/drivers/net/usb"
"""
if marker in rtxt:
    rtxt = rtxt[:rtxt.index(marker)].rstrip() + "\n" + hook
else:
    rtxt = rtxt.rstrip() + "\n" + hook
rsh.write_text(rtxt)
print("[OK] Synced Apple HIG + 64 KiB fw_env.config hook in scripts/rootfs_script.sh")
PY

echo "=== [3/5] Building Thingino GPL Firmware (CAMERA=$CAMERA) ==="
cd "$WORKTREE"
if [ -z "${BR2_DL_DIR:-}" ]; then
    if [ -d "$HOME/t23/thingino-firmware/dl" ]; then
        export BR2_DL_DIR="$HOME/t23/thingino-firmware/dl"
    else
        export BR2_DL_DIR="$WORKTREE/dl"
    fi
fi
# Rebuild our local packages, ATBM6062S Wi-Fi driver/scripts, hostapd, and kernel DTB/uImage cleanly
OUT_DIR="$(find "$WORKTREE/output" -maxdepth 2 -type d -name "${CAMERA}*" 2>/dev/null | head -n1 || true)"
if [ -n "$OUT_DIR" ] && [ -d "$OUT_DIR/build" ]; then
    rm -rf "$OUT_DIR/build/thingino-bulbctl" "$OUT_DIR/build/thingino-bulbctl-"* \
           "$OUT_DIR/build/thingino-fusslink" "$OUT_DIR/build/thingino-fusslink-"* \
           "$OUT_DIR/build/thingino-nna-ai" "$OUT_DIR/build/thingino-nna-ai-"* \
           "$OUT_DIR/build/thingino-apple-webui" "$OUT_DIR/build/thingino-apple-webui-"*
    rm -rf "$OUT_DIR/build/wifi-atbm6062s-"* "$OUT_DIR/build/wifi-custom" "$OUT_DIR/build/wifi" \
           "$OUT_DIR/build/exfat-nofuse-"* "$OUT_DIR/build/ingenic-sdk-"* "$OUT_DIR/build/thingino-uhttpd-"* \
           "$OUT_DIR/build/open-tx-isp-"* "$OUT_DIR/build/openimp-"* "$OUT_DIR/build/ingenic-lib-"* \
           "$OUT_DIR/build/ingenic-system-libs-neo-"* "$OUT_DIR/build/libaudioprocess-neo-"* \
           "$OUT_DIR/build/prudynt-t-"*
    rm -rf "$OUT_DIR/per-package/thingino-bulbctl" "$OUT_DIR/per-package/thingino-fusslink" "$OUT_DIR/per-package/thingino-nna-ai" "$OUT_DIR/per-package/thingino-apple-webui" "$OUT_DIR/per-package/thingino-uhttpd" \
           "$OUT_DIR/per-package/open-tx-isp" "$OUT_DIR/per-package/openimp" "$OUT_DIR/per-package/ingenic-lib" \
           "$OUT_DIR/per-package/ingenic-system-libs-neo" "$OUT_DIR/per-package/libaudioprocess-neo" "$OUT_DIR/per-package/prudynt-t"
    rm -rf "$OUT_DIR/per-package/wifi-atbm6062s" "$OUT_DIR/per-package/wifi" "$OUT_DIR/per-package/exfat-nofuse" \
           "$OUT_DIR/per-package/ingenic-sdk" "$OUT_DIR/per-package/usbnet"
    rm -f "$OUT_DIR/target/usr/lib/libimp.so" "$OUT_DIR/target/usr/lib/libalog.so" \
          "$OUT_DIR/target/usr/lib/libsysutils.so" "$OUT_DIR/target/usr/lib/libaudioProcess.so" \
          "$OUT_DIR/target/usr/lib/modules/4.4.94/ingenic/tx-isp-t41.ko" \
          "$OUT_DIR/target/lib/modules/4.4.94/ingenic/tx-isp-t41.ko"
    # Re-install updated board thingino.json / prudynt.json, rebuild daynightd + prudynt-t, and drop stale host-USB artifacts
    rm -rf "$OUT_DIR/build/thingino-core"* "$OUT_DIR/build/thingino-daynightd"*
    rm -rf "$OUT_DIR/per-package/thingino-core" "$OUT_DIR/per-package/thingino-daynightd"
    for _pdir in "$OUT_DIR/build/prudynt-t-"*; do
        [ -d "$_pdir" ] || continue
        if [ -f "$_pdir/src/network/HTTPMJPEG.cpp" ] && ! grep -q "last_video_pts_ms" "$_pdir/src/network/HTTPMJPEG.cpp"; then
            patch -d "$_pdir" -p1 < "$WORKTREE/package/prudynt-t/0015-fmp4-wallclock-video-pts.patch"
        fi
        rm -f "$_pdir/.stamp_built" "$_pdir/.stamp_target_installed" \
              "$_pdir/bin/prudynt" "$_pdir/src/network/HTTPMJPEG.o"
        find "$_pdir" -name 'HTTPMJPEG.cpp.o' -o -name 'HTTPMJPEG.o' | xargs -r rm -f
    done
    rm -f "$OUT_DIR/build/thingino-system"*/.stamp_target_installed
    rm -f "$OUT_DIR/per-package/prudynt-t/target/usr/bin/prudynt" "$OUT_DIR/target/usr/bin/prudynt" \
          "$OUT_DIR/target/usr/bin/daynightd" "$OUT_DIR/target/usr/sbin/ircut"
    rm -f "$OUT_DIR"/per-package/*/target/usr/share/thingino-defaults/90-camera.json \
          "$OUT_DIR"/per-package/*/target/etc/thingino.json \
          "$OUT_DIR/target/etc/thingino.json" \
          "$OUT_DIR/target/usr/share/thingino-defaults/90-camera.json" \
          "$OUT_DIR/per-package/prudynt-t/target/etc/prudynt.json" \
          "$OUT_DIR/target/etc/prudynt.json" \
          "$OUT_DIR/per-package/thingino-system/target/sbin/usb-role" \
          "$OUT_DIR/per-package/thingino-system/target/usr/sbin/usb-role"
    rm -f "$OUT_DIR/target/etc/modules.d/50-usbnet" \
          "$OUT_DIR/target/sbin/usb-role" "$OUT_DIR/target/usr/sbin/usb-role"
    rm -rf "$OUT_DIR/target/usr/lib/modules/4.4.94/kernel/drivers/net/usb" \
           "$OUT_DIR/target/usr/lib/modules/4.4.94/kernel/drivers/usb" \
           "$OUT_DIR"/per-package/*/target/usr/lib/modules/4.4.94/kernel/drivers/net/usb \
           "$OUT_DIR"/per-package/*/target/usr/lib/modules/4.4.94/kernel/drivers/usb
    rm -f "$OUT_DIR/target/usr/lib/firmware/atbm6062s_fw.bin" "$OUT_DIR/target/etc/init.d/S36wireless"
    rm -f "$OUT_DIR/target/lib/modules/4.4.94/extra/hal_apollo/atbm6062s.ko"
    rm -rf "$OUT_DIR/target/usr/lib/modules/make["* "$OUT_DIR/target/lib/modules/make["*
    # Force Thingino's Makefile to re-invoke Buildroot for uImage & rootfs.squashfs
    rm -f "$OUT_DIR/images/uImage" "$OUT_DIR/images/rootfs.squashfs" "$OUT_DIR/images/thingino-"*.bin
    # Force linux kconfig fixups (USB peripheral + g_serial, cfg80211/mac80211/crypto=m), DTB re-injection, and uImage rebuild
    if [ -d "$OUT_DIR/build/linux-4.4.94" ]; then
        # Strip any leftover host-mode marmot-thingino-usb.dtsi include from earlier builds
        rm -f "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot-thingino-usb.dtsi"
        if [ -f "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot.dts" ]; then
            sed -i '/marmot-thingino-usb\.dtsi/d' "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot.dts"
        fi
        # Idempotently apply T41 INNO USB PHY re-init patch to already-extracted linux tree
        if ! grep -q "Undo clock gating" "$OUT_DIR/build/linux-4.4.94/drivers/usb/phy/phy-ingenic-inno.c"; then
            patch -d "$OUT_DIR/build/linux-4.4.94" -p1 < "$WORKTREE/package/all-patches/linux/4.4.94/soc/t41/0003-usb-phy-ingenic-inno-unmask-clocks-on-reinit.patch"
        fi
        rm -f "$OUT_DIR/build/linux-4.4.94/.stamp_dotconfig" \
              "$OUT_DIR/build/linux-4.4.94/.stamp_kconfig_fixup_done" \
              "$OUT_DIR/build/linux-4.4.94/.stamp_configured" \
              "$OUT_DIR/build/linux-4.4.94/.stamp_built" \
              "$OUT_DIR/build/linux-4.4.94/.stamp_images_installed" \
              "$OUT_DIR/build/linux-4.4.94/.stamp_target_installed" \
              "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot.dtb" \
              "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot.dtb.S" \
              "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot.dtb.o"
    fi
    if [ -d "$OUT_DIR/build/uboot-ingenic-t-series" ] && grep -q "CONFIG_ENV_OFFSET=0x30000" "$OUT_DIR/build/uboot-ingenic-t-series/.config" 2>/dev/null; then
        rm -rf "$OUT_DIR/build/uboot-ingenic-t-series"
    fi
fi
make WORKFLOW=1 PRISTINE=1 CAMERA="$CAMERA"

echo "=== [4/5] Exporting release images & SHA256SUMS ==="
OUT_DIR="$(find "$WORKTREE/output" -maxdepth 2 -type d -name "${CAMERA}*" | head -n1)"
IMG_DIR="$OUT_DIR/images"
REL_DIR="$REPO/release"
mkdir -p "$REL_DIR"
rm -f "$REL_DIR"/*.bin "$REL_DIR"/uImage "$REL_DIR"/rootfs.squashfs "$REL_DIR"/SHA256SUMS
for f in "$IMG_DIR"/*; do
    [ -f "$f" ] || continue
    case "$(basename "$f")" in
        *.bin|uImage*|rootfs.squashfs*|*.dtb)
            cp -f "$f" "$REL_DIR/"
            ;;
    esac
done
if [ -f "$REPO/packages/thingino-nna-ai/models/tinydet.mars" ]; then
    cp -f "$REPO/packages/thingino-nna-ai/models/tinydet.mars" "$REL_DIR/tinydet.mars"
fi
(cd "$REL_DIR" && sha256sum $(find . -maxdepth 1 -type f ! -name SHA256SUMS -printf '%f\n' | sort) > SHA256SUMS)
ls -lh "$REL_DIR"

echo "=== [5/5] Running HTTP/CGI E2E + 7-Gate GPL & MIPS32le QEMU Verification ==="
python3 "$REPO/tests/test_apple_ui_api_e2e.py"
python3 "$REPO/tools/verify_wyze_bulbcam_fw.py" --output-dir "$OUT_DIR"
echo "=== BUILD & VERIFICATION COMPLETE ==="
