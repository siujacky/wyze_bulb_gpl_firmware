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
                raw = s.read_bytes()
                if b"\x00" not in raw[:8192]:
                    raw = raw.replace(b"\r\n", b"\n")
                d.write_bytes(raw)
            else:
                shutil.copy2(s, d)
            if fn.endswith((".sh", ".cgi")) or fn.startswith("S") or fn in ("cctv-factory-reset", "console-auth", "console-getty", "usb-console-getty", "usb-sdcard", "usb-recv", "wyze-app-flash", "wyze-wifi-apply", "ssh-ctl", "wyze-ai-ctl", "wyze-gpio-probe"):
                d.chmod(0o755)

sync_tree(repo / "board/wyze_bulbcam_t41nq_gc3003a_atbm6062s", wt / "configs/cameras/wyze_bulbcam_t41nq_gc3003a_atbm6062s")
sync_tree(repo / "packages/thingino-bulbctl", wt / "package/thingino-bulbctl")
sync_tree(repo / "packages/thingino-fusslink", wt / "package/thingino-fusslink")
sync_tree(repo / "packages/thingino-nna-ai", wt / "package/thingino-nna-ai")
sync_tree(repo / "packages/thingino-apple-webui", wt / "package/thingino-apple-webui")

# Sync GPL-2.0 ATBM6062S SDIO device-ID patches & configure BLE-Comb FW + wifi_bt_comb=1
import subprocess

def sync_patches(src_dir: pathlib.Path, dst_dir: pathlib.Path):
    rel_dst = str(dst_dir.relative_to(wt))
    tracked = set()
    try:
        out = subprocess.check_output(
            ["git", "-C", str(wt), "ls-files", "--", rel_dst], text=True
        )
        for line in out.splitlines():
            tracked.add(pathlib.Path(line).name)
    except Exception:
        pass
    for old_p in dst_dir.glob("*.patch"):
        if old_p.name not in tracked:
            old_p.unlink()
    for p in sorted(src_dir.glob("*.patch")):
        (dst_dir / p.name).write_bytes(p.read_bytes().replace(b"\r\n", b"\n"))
        print(f"[OK] Synced patch {p.name} into {rel_dst}/")

atbm_pkg = wt / "package/wifi-atbm6062s"
sync_patches(repo / "patches/wifi-atbm6062s", atbm_pkg)
for py_p in sorted((repo / "patches/wifi-atbm6062s").glob("*.py")):
    dst_py = atbm_pkg / py_p.name
    dst_py.write_bytes(py_p.read_bytes().replace(b"\r\n", b"\n"))
    dst_py.chmod(0o755)
    print(f"[OK] Synced helper {py_p.name} into package/wifi-atbm6062s/")

# Sync GPL-3.0 GC3003A T41 PA18 reset & invalid-GPIO guard patch into package/ingenic-sdk/
sync_patches(repo / "patches/ingenic-sdk", wt / "package/ingenic-sdk")

# Sync GPL-2.0 T41 INNO USB PHY & PWM7 full-duty PWMLVL patches into package/all-patches/linux/4.4.94/soc/t41/
sync_patches(repo / "patches/linux-4.4.94-t41", wt / "package/all-patches/linux/4.4.94/soc/t41")

# Sync ISC thingino-uhttpd X-CCTV-Request CGI header patch into package/thingino-uhttpd/
sync_patches(repo / "patches/thingino-uhttpd", wt / "package/thingino-uhttpd")

# Sync MIT thingino-onvif configurable auth + SetNTP patches into package/thingino-onvif/
sync_patches(repo / "patches/thingino-onvif", wt / "package/thingino-onvif")

# Sync GPL-2.0 T41 daynightd ISP-m0 parser + 100 ms ircut pulse patch into package/thingino-daynightd/files/
subprocess.run(
    ["python3", str(repo / "patches/thingino-daynightd/patch_daynightd_t41.py"), str(wt / "package/thingino-daynightd/files")],
    check=True,
)

# Sync GPL-3.0 prudynt-t wall-clock fMP4 video PTS patch into package/prudynt-t/
sync_patches(repo / "patches/prudynt-t", wt / "package/prudynt-t")

# Reproduce T41 pinmux table in package/ingenic-pwm/files/pwm-ctrl (PB16 = GPIO 48 = PWM7 FUNC2)
pwm_ctrl = wt / "package/ingenic-pwm/files/pwm-ctrl"
assert pwm_ctrl.is_file(), f"Missing {pwm_ctrl}"
pc_txt = pwm_ctrl.read_text()
if "\tt41)\n" not in pc_txt:
    old_pc = '\t*)\n\t\techo "Unsupported SoC"\n\t\texit 1'
    new_pc = (
        '\tt41)\n'
        '\t\tpwm_table="\n'
        '\t\t40 PWM2 FUNC2 PB08\n'
        '\t\t41 PWM3 FUNC2 PB09\n'
        '\t\t45 PWM4 FUNC2 PB13\n'
        '\t\t46 PWM5 FUNC2 PB14\n'
        '\t\t47 PWM6 FUNC2 PB15\n'
        '\t\t48 PWM7 FUNC2 PB16\n'
        '\t\t49 PWM0 FUNC0 PB17\n'
        '\t\t50 PWM1 FUNC0 PB18\n'
        '\t\t79 PWM0 FUNC2 PC15\n'
        '\t\t80 PWM1 FUNC2 PC16\n'
        '\t\t81 PWM2 FUNC2 PC17\n'
        '\t\t82 PWM3 FUNC2 PC18\n'
        '\t\t"\n'
        '\t\t;;\n'
        + old_pc
    )
    assert old_pc in pc_txt, "pwm-ctrl Unsupported SoC anchor not found"
    pwm_ctrl.write_text(pc_txt.replace(old_pc, new_pc, 1))
    print("[OK] Patched package/ingenic-pwm/files/pwm-ctrl with T41 PWM pinmux table")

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
sync_patches(repo / "patches/openimp", oimp_pkg)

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
    "\t# Build kernel CFG80211 and crypto ciphers as modules (fits 1600k T41 NOR kernel).\n"
    "\t# Disable unused kernel MAC80211 (atbm6062s.ko uses internal mac80211; saves ~170 KiB SquashFS).\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CFG80211,m)\n"
    "\t$(call KCONFIG_ENABLE_OPT,CONFIG_CFG80211_WEXT)\n"
    "\t$(call KCONFIG_DISABLE_OPT,CONFIG_MAC80211)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CRYPTO_ARC4,m)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CRYPTO_CCM,m)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CRYPTO_CTR,m)\n"
    "\t$(call KCONFIG_SET_OPT,CONFIG_CRYPTO_GCM,m)\n"
)
if old_cfg80211 in atbm_txt:
    atbm_txt = atbm_txt.replace(old_cfg80211, new_cfg80211, 1)
    atbm_changed = True
elif "\t$(call KCONFIG_SET_OPT,CONFIG_MAC80211,m)\n" in atbm_txt:
    atbm_txt = atbm_txt.replace(
        "\t$(call KCONFIG_SET_OPT,CONFIG_MAC80211,m)\n",
        "\t$(call KCONFIG_DISABLE_OPT,CONFIG_MAC80211)\n",
        1,
    )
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

# Match master's 320 KiB U-Boot partition, 0x50000 env offset, and fixed 6784 KiB (6946816 B) rootfs partition
# so mtd4 headroom never dynamically shrinks across OTA upgrades (data stays fixed at 0x8a0000 / 7552 KiB).
mk = wt / "Makefile"
mk_txt = mk.read_text()
mk_changed = False
if "U_BOOT_SIZE_KB := 192\n" in mk_txt:
    mk_txt = mk_txt.replace(
        "U_BOOT_SIZE_KB := 192\n",
        "U_BOOT_SIZE_KB := $(if $(filter custom-fork,$(THINGINO_UBOOT_VERSION_TAG)),320,192)\n",
        1
    )
    mk_changed = True
    print("[OK] Set U_BOOT_SIZE_KB=320 for custom-fork T41 U-Boot")
assert "U_BOOT_SIZE_KB :=" in mk_txt and "320" in mk_txt, "Makefile U_BOOT_SIZE_KB patch missing"

old_rf_sz = "ROOTFS_PARTITION_SIZE = $(ROOTFS_BIN_SIZE_ALIGNED)\n"
new_rf_sz = "ROOTFS_PARTITION_SIZE = $(if $(filter wyze_bulbcam_t41nq_gc3003a_atbm6062s,$(CAMERA)),6946816,$(ROOTFS_BIN_SIZE_ALIGNED))\n"
if old_rf_sz in mk_txt:
    mk_txt = mk_txt.replace(old_rf_sz, new_rf_sz, 1)
    mk_changed = True
    print("[OK] Pinned ROOTFS_PARTITION_SIZE=6946816 (6784 KiB) for wyze_bulbcam_t41nq_gc3003a_atbm6062s")
assert "6946816" in mk_txt, "Makefile ROOTFS_PARTITION_SIZE 6784 KiB anchor not found"
if mk_changed:
    mk.write_text(mk_txt)

sfcnor = wt / "configs/uboot/layout/sfcnor.config"
sf_txt = sfcnor.read_text()
if "CONFIG_ENV_OFFSET=0x30000" in sf_txt:
    sfcnor.write_text(sf_txt.replace("CONFIG_ENV_OFFSET=0x30000", "CONFIG_ENV_OFFSET=0x50000", 1))
    print("[OK] Updated sfcnor.config CONFIG_ENV_OFFSET=0x50000 to match 320k boot partition")
assert "CONFIG_ENV_OFFSET=0x50000" in sfcnor.read_text(), "sfcnor.config CONFIG_ENV_OFFSET=0x50000 missing"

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
    # Strip ALL ~80 unused legacy Thingino CGIs in /var/www/x/ and legacy /var/www/a/ assets
    # (eliminates legacy ?token= attack surface and reclaims ~100 KiB on mtd4 SquashFS)
    rm -rf "${TARGET_DIR}/var/www/a" "${TARGET_DIR}/var/www/x" \
           "${TARGET_DIR}/var/www-portal/portal.min.css" "${TARGET_DIR}/var/www-portal/portal.min.js" \
           "${TARGET_DIR}/var/www-portal/logo.svg" "${TARGET_DIR}/var/www-portal/x/api.cgi"
    mkdir -p "${TARGET_DIR}/var/www/a" "${TARGET_DIR}/var/www/x"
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
BULB_SRC="${BR2_EXTERNAL_THINGINO_PATH:-$HOME/wyze-bulbcam-thingino}/package/thingino-bulbctl/files"
if [ -f "${BULB_SRC}/thingino-button.conf" ]; then
    install -D -m 0644 "${BULB_SRC}/thingino-button.conf" "${TARGET_DIR}/etc/thingino-button.conf"
fi
if [ -f "${TARGET_DIR}/etc/init.d/S60uhttpd" ]; then
    python3 - "${TARGET_DIR}/etc/init.d/S60uhttpd" <<'PYUH'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
old_p = '\t\techo "Starting uhttpd with args: $DAEMON_ARGS_HTTP"\n\t\t/usr/bin/$DAEMON $DAEMON_ARGS_HTTP 2>&1 &'
new_p = (
    '\t\tif ! grep -q "^auth_enabled=1$" /etc/wyze-bulb-auth.conf 2>/dev/null; then\n'
    '\t\t\tDAEMON_ARGS_HTTP="$DAEMON_ARGS_HTTP -c /dev/null"\n'
    '\t\tfi\n'
    + old_p
)
if "-c /dev/null" not in s:
    assert old_p in s, "S60uhttpd portal launch anchor not found"
    p.write_text(s.replace(old_p, new_p, 1))
PYUH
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
else:
    assert 'set_direction "high"' in s, "sbin/gpio set_value anchor not found"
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
assert "already enumerated" in s, "S36wireless MMC1 anchor not found"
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
assert 'iwconfig "$IFACE" power off' in s, "S36wireless power-save anchor not found"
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
assert "key_mgmt=NONE" in s and "hostapd.portal.conf" in s and "Stop hostapd (if fallback active)" in s, "S38wpa_supplicant patch anchor mismatch"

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
old_da = 'DAEMON_ARGS="-k -K 300 -R"'
new_da = 'DAEMON_ARGS="-F -k -K 300 -R"'
if old_da in s:
    s = s.replace(old_da, new_da, 1)
assert 'DAEMON_ARGS="-F ' in s, "S30dropbear -F flag missing"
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
    s = s.replace(old_st, new_st, 1)
assert "wyze-bulb-ssh.conf" in s, "S30dropbear start anchor not found"
p.write_text(s)
PYSSH
fi
# Serialize concurrent S60uhttpd restarts via flock so rapid password/adopt calls never race
if [ -f "${TARGET_DIR}/etc/init.d/S60uhttpd" ]; then
    python3 - "${TARGET_DIR}/etc/init.d/S60uhttpd" <<'PYUH'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
old_r = 'restart() {\n\tstop\n\tsleep 1\n\tstart\n}'
new_r = (
    'restart() {\n'
    '\tif command -v flock >/dev/null 2>&1 && [ "${UHTTPD_RESTART_LOCKED:-0}" != "1" ]; then\n'
    '\t\tUHTTPD_RESTART_LOCKED=1 flock -w 20 /run/uhttpd-restart.lock "$0" restart\n'
    '\t\treturn $?\n'
    '\tfi\n'
    '\tstop\n'
    '\tsleep 1\n'
    '\tstart\n'
    '}'
)
if old_r in s and "uhttpd-restart.lock" not in s:
    s = s.replace(old_r, new_r, 1)
    p.write_text(s)
assert "uhttpd-restart.lock" in p.read_text(), "S60uhttpd restart anchor not found"
PYUH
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
else:
    assert "usb-sdcard hotplug-add" in s, "mdev/automount case anchor not found"
PYAM
fi
if [ -f "${TARGET_DIR}/etc/onvif.json" ]; then
    python3 - "${TARGET_DIR}/etc/onvif.json" <<'PYONVIF'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1])
cfg = json.loads(p.read_text(encoding="utf-8"))
cfg.setdefault("ptz", {})["enable"] = 0
profs = cfg.setdefault("profiles", {})
if "stream0" in profs:
    profs["stream0"]["url"] = "rtsp://%s:554/ch0"
    profs["stream0"]["snapurl"] = "http://%s/api/snapshot.jpg"
if "stream1" in profs:
    profs["stream1"]["url"] = "rtsp://%s:554/ch1"
    profs["stream1"]["snapurl"] = "http://%s/api/snapshot.jpg"
srv = cfg.setdefault("server", {})
srv["auth_required"] = False
srv["username"] = ""
srv["password"] = ""
p.write_text(json.dumps(cfg, indent=2, sort_keys=True) + "\n", encoding="utf-8")
PYONVIF
fi
if [ -f "${TARGET_DIR}/etc/init.d/S96onvif_discovery" ]; then
    python3 - "${TARGET_DIR}/etc/init.d/S96onvif_discovery" <<'PYWSD'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
old_sd = 'start_daemon() {\n\tstart-stop-daemon -S -b -m -p "$PIDFILE" -x "$DAEMON" -- $@\n}'
new_sd = (
    'start_daemon() {\n'
    '\t# wsd_simple_server daemonizes itself and creates $PIDFILE atomically; avoid start-stop-daemon -b -m PID collision\n'
    '\tif [ -f "$PIDFILE" ]; then\n'
    '\t\t_wp=$(cat "$PIDFILE" 2>/dev/null)\n'
    '\t\tif [ -n "$_wp" ] && kill -0 "$_wp" 2>/dev/null; then\n'
    '\t\t\treturn 0\n'
    '\t\tfi\n'
    '\t\trm -f "$PIDFILE"\n'
    '\tfi\n'
    '\t"$DAEMON" "$@"\n'
    '}'
)
if old_sd in s:
    s = s.replace(old_sd, new_sd, 1)
old_gw = '\tif ! is_gateway_reachable; then\n\t\tlog -c 160 -e "Disabled" >&2\n\t\texit 1\n\tfi'
new_gw = (
    '\tif [ -f /etc/wyze-onvif-disabled ] || grep -q "^onvif_discovery=0$" /etc/wyze-bulb-ui.conf 2>/dev/null; then\n'
    '\t\tlog -c 15 "ONVIF WS-Discovery disabled by user configuration"\n'
    '\t\treturn 0\n'
    '\tfi\n'
    '\tif [ -z "$(ip -4 -o addr show | awk \'$2 != "lo" {print $2}\')" ]; then\n'
    '\t\tlog -c 160 -e "No IPv4 interface ready yet" >&2\n'
    '\t\texit 1\n'
    '\tfi'
)
if old_gw in s and "wyze-onvif-disabled" not in s:
    s = s.replace(old_gw, new_gw, 1)
old_wsd = '\t\tDAEMON_ARGS="-i $active_iface -x http://%s/onvif/device_service -n thingino -p $PIDFILE"'
new_wsd = (
    '\t\tip route replace 224.0.0.0/4 dev "$active_iface" 2>/dev/null || true\n'
    '\t\tDAEMON_ARGS="-i $active_iface -x http://%s/onvif/device_service -n Wyze-Bulb-Cam -p $PIDFILE"'
)
if old_wsd in s:
    s = s.replace(old_wsd, new_wsd, 1)
assert "wyze-onvif-disabled" in s and "224.0.0.0/4" in s and "start-stop-daemon -S -b -m" not in s, "S96onvif_discovery patch anchor mismatch"
p.write_text(s)
PYWSD
fi
if [ -f "${TARGET_DIR}/usr/share/udhcpc/default.script.d/ntp" ]; then
    cat > "${TARGET_DIR}/usr/share/udhcpc/default.script.d/ntp" <<'EOFUDHCPC'
#!/bin/sh

case "$1" in
	bound | renew)
		if [ -n "${interface:-}" ]; then
			ip route replace 224.0.0.0/4 dev "$interface" 2>/dev/null || true
		fi
		if [ -n "${ntpsrv:-}" ]; then
			timectl set-ntp --source dhcp "$ntpsrv"
			( timectl sync ) </dev/null >/dev/null 2>&1 &
		fi
		if [ "$1" = "bound" ] && [ -n "${interface:-}" ] && [ ! -f /run/portal_mode ] && [ ! -f /etc/wyze-onvif-disabled ]; then
			if ! grep -q '^onvif_discovery=0$' /etc/wyze-bulb-ui.conf 2>/dev/null; then
				if [ ! -f "/run/wsd_simple_server_${interface}.pid" ] && [ -x /etc/init.d/S96onvif_discovery ]; then
					( /etc/init.d/S96onvif_discovery start ) </dev/null >/dev/null 2>&1 &
				fi
			fi
		fi
		;;
	rebound)
		timectl sync
		;;
esac

exit 0
EOFUDHCPC
    chmod 0755 "${TARGET_DIR}/usr/share/udhcpc/default.script.d/ntp"
fi
if [ -f "${TARGET_DIR}/etc/init.d/S97onvif_notify" ]; then
    python3 - "${TARGET_DIR}/etc/init.d/S97onvif_notify" <<'PYNTF'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
old_st = '\tif [ -f "$PORTAL_MODE_FLAG" ]; then\n\t\techo "Disabled" >&2\n\t\texit 1\n\tfi'
new_st = (
    '\tif [ -f "$PORTAL_MODE_FLAG" ]; then\n'
    '\t\techo "Disabled" >&2\n'
    '\t\texit 1\n'
    '\tfi\n'
    '\tif [ -f /etc/wyze-onvif-disabled ] || grep -q "^onvif_events=0$" /etc/wyze-bulb-ui.conf 2>/dev/null; then\n'
    '\t\tlog -c 15 "ONVIF Notify disabled by user configuration"\n'
    '\t\treturn 0\n'
    '\tfi'
)
if old_st in s and "wyze-onvif-disabled" not in s:
    p.write_text(s.replace(old_st, new_st, 1))
PYNTF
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
OUT_DIR="$(find "$WORKTREE/output" -maxdepth 2 -type d -name "${CAMERA}*" 2>/dev/null | sort | head -n1 || true)"
if [ -n "$OUT_DIR" ] && [ -d "$OUT_DIR/build" ]; then
    rm -rf "$OUT_DIR/build/thingino-bulbctl" "$OUT_DIR/build/thingino-bulbctl-"* \
           "$OUT_DIR/build/thingino-fusslink" "$OUT_DIR/build/thingino-fusslink-"* \
           "$OUT_DIR/build/thingino-nna-ai" "$OUT_DIR/build/thingino-nna-ai-"* \
           "$OUT_DIR/build/thingino-apple-webui" "$OUT_DIR/build/thingino-apple-webui-"* \
           "$OUT_DIR/build/ingenic-pwm"*
    rm -rf "$OUT_DIR/build/wifi-atbm6062s-"* "$OUT_DIR/build/wifi-custom" "$OUT_DIR/build/wifi" \
           "$OUT_DIR/build/exfat-nofuse-"* "$OUT_DIR/build/ingenic-sdk-"* "$OUT_DIR/build/thingino-uhttpd-"* \
           "$OUT_DIR/build/thingino-onvif-"* \
           "$OUT_DIR/build/open-tx-isp-"* "$OUT_DIR/build/openimp-"* "$OUT_DIR/build/ingenic-lib-"* \
           "$OUT_DIR/build/ingenic-system-libs-neo-"* "$OUT_DIR/build/libaudioprocess-neo-"* \
           "$OUT_DIR/build/prudynt-t-"*
    rm -rf "$OUT_DIR/per-package/thingino-bulbctl" "$OUT_DIR/per-package/thingino-fusslink" "$OUT_DIR/per-package/thingino-nna-ai" "$OUT_DIR/per-package/thingino-apple-webui" "$OUT_DIR/per-package/thingino-uhttpd" \
           "$OUT_DIR/per-package/thingino-onvif" "$OUT_DIR/per-package/ingenic-pwm" \
           "$OUT_DIR/per-package/open-tx-isp" "$OUT_DIR/per-package/openimp" "$OUT_DIR/per-package/ingenic-lib" \
           "$OUT_DIR/per-package/ingenic-system-libs-neo" "$OUT_DIR/per-package/libaudioprocess-neo" "$OUT_DIR/per-package/prudynt-t"
    rm -f "$OUT_DIR/target/var/www/onvif/onvif.cgi" "$OUT_DIR/target/etc/onvif.json" \
          "$OUT_DIR/target/etc/init.d/S96onvif_discovery" "$OUT_DIR/target/etc/init.d/S97onvif_notify"
    rm -rf "$OUT_DIR/per-package/wifi-atbm6062s" "$OUT_DIR/per-package/wifi" "$OUT_DIR/per-package/exfat-nofuse" \
           "$OUT_DIR/per-package/ingenic-sdk" "$OUT_DIR/per-package/usbnet"
    rm -f "$OUT_DIR/target/usr/lib/libimp.so" "$OUT_DIR/target/usr/lib/libalog.so" \
          "$OUT_DIR/target/usr/lib/libsysutils.so" "$OUT_DIR/target/usr/lib/libaudioProcess.so" \
          "$OUT_DIR/target/usr/lib/modules/4.4.94/ingenic/tx-isp-t41.ko" \
          "$OUT_DIR/target/lib/modules/4.4.94/ingenic/tx-isp-t41.ko"
    # Re-install updated board thingino.json / prudynt.json, rebuild daynightd + prudynt-t, and drop stale host-USB artifacts
    rm -rf "$OUT_DIR/build/thingino-core"* "$OUT_DIR/build/thingino-daynightd"*
    rm -rf "$OUT_DIR/per-package/thingino-core" "$OUT_DIR/per-package/thingino-daynightd"
    rm -f "$OUT_DIR/build/thingino-system"*/.stamp_target_installed
    rm -f "$OUT_DIR/per-package/prudynt-t/target/usr/bin/prudynt" "$OUT_DIR/target/usr/bin/prudynt" \
          "$OUT_DIR/target/usr/bin/daynightd" "$OUT_DIR/target/usr/sbin/ircut" \
          "$OUT_DIR/target/usr/sbin/pwm-ctrl"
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
           "$OUT_DIR/target/usr/lib/modules/4.4.94/kernel/net/mac80211" \
           "$OUT_DIR/target/lib/modules/4.4.94/kernel/net/mac80211" \
           "$OUT_DIR"/per-package/*/target/usr/lib/modules/4.4.94/kernel/drivers/net/usb \
           "$OUT_DIR"/per-package/*/target/usr/lib/modules/4.4.94/kernel/drivers/usb \
           "$OUT_DIR"/per-package/*/target/usr/lib/modules/4.4.94/kernel/net/mac80211 \
           "$OUT_DIR"/per-package/*/target/lib/modules/4.4.94/kernel/net/mac80211
    rm -f "$OUT_DIR/target/usr/lib/firmware/atbm6062s_fw.bin" "$OUT_DIR/target/etc/init.d/S36wireless"
    rm -f "$OUT_DIR/target/lib/modules/4.4.94/extra/hal_apollo/atbm6062s.ko"
    rm -rf "$OUT_DIR/target/usr/lib/modules/make["* "$OUT_DIR/target/lib/modules/make["*
    # Force Thingino's Makefile to re-invoke Buildroot for uImage, rootfs.squashfs, and u-boot-env.bin
    rm -f "$OUT_DIR/images/uImage" "$OUT_DIR/images/rootfs.squashfs" "$OUT_DIR/images/u-boot-env.bin" "$OUT_DIR/images/thingino-"*.bin
    # Force linux kconfig fixups (USB peripheral + ConfigFS, cfg80211/mac80211/crypto=m), DTB re-injection, and uImage rebuild
    if [ -d "$OUT_DIR/build/linux-4.4.94" ]; then
        # Strip any leftover host-mode marmot-thingino-usb.dtsi include from earlier builds
        rm -f "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot-thingino-usb.dtsi"
        if [ -f "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot.dts" ]; then
            sed -i '/marmot-thingino-usb\.dtsi/d' "$OUT_DIR/build/linux-4.4.94/arch/mips/boot/dts/ingenic/marmot.dts"
        fi
        # Idempotently apply T41 INNO USB PHY re-init & T41 PWM7 full-duty PWMLVL patches to already-extracted linux tree
        if ! grep -q "Undo clock gating" "$OUT_DIR/build/linux-4.4.94/drivers/usb/phy/phy-ingenic-inno.c"; then
            patch -d "$OUT_DIR/build/linux-4.4.94" -p1 < "$WORKTREE/package/all-patches/linux/4.4.94/soc/t41/0003-usb-phy-ingenic-inno-unmask-clocks-on-reinit.patch"
        fi
        if ! grep -q "finish_level" "$OUT_DIR/build/linux-4.4.94/drivers/pwm/pwm-ingenic.c"; then
            patch -d "$OUT_DIR/build/linux-4.4.94" -p1 < "$WORKTREE/package/all-patches/linux/4.4.94/soc/t41/0004-pwm-ingenic-t41-full-duty-pwmlvl.patch"
        else
            python3 - "$OUT_DIR/build/linux-4.4.94/drivers/pwm/pwm-ingenic.c" <<'PYPWM'
import pathlib, sys
p = pathlib.Path(sys.argv[1])
s = p.read_text()
if "#include <linux/delay.h>" not in s:
    s = s.replace("#include <linux/clk.h>\n", "#include <linux/clk.h>\n#include <linux/delay.h>\n", 1)
old_w = "\t\twhile (readl(ingenic_pwm->io_base + PWMBUSYR) & (1 << pwm->hwpwm));"
new_w = "\t\tint wait = 10000;\n\t\twhile ((readl(ingenic_pwm->io_base + PWMBUSYR) & (1 << pwm->hwpwm)) && --wait > 0)\n\t\t\tudelay(1);"
if old_w in s:
    s = s.replace(old_w, new_w, 1)
s = s.replace("if (low == 0)\n", "if (low == 0 && high > 0)\n")
s = s.replace("(1 << pwm->hwpwm) | (1 << (pwm->hwpwm + 16))", "BIT(pwm->hwpwm) | BIT(pwm->hwpwm + 16)")
p.write_text(s)
PYPWM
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
OUT_DIR="$(find "$WORKTREE/output" -maxdepth 2 -type d -name "${CAMERA}*" | sort | head -n1)"
IMG_DIR="$OUT_DIR/images"
REL_DIR="$REPO/release"
mkdir -p "$REL_DIR"
find "$REL_DIR" -maxdepth 1 -type f -delete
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
if [ -f "$REL_DIR/fuss-bootfix-tool/fix-boot-region.py" ] && [ -f "$REL_DIR/fuss-bootfix-tool/build5/thingino-${CAMERA}.bin" ] && [ -f "$REL_DIR/thingino-${CAMERA}.bin" ]; then
    python3 "$REL_DIR/fuss-bootfix-tool/fix-boot-region.py" "$REL_DIR/thingino-${CAMERA}.bin"
else
    echo "WARNING: build5 bootfix donor absent; release/thingino-${CAMERA}.bin uses fresh U-Boot mtd0 (not bench-verified build5 donor)." >&2
fi
(cd "$REL_DIR" && sha256sum $(find . -maxdepth 1 -type f ! -name SHA256SUMS -printf '%f\n' | sort) > SHA256SUMS)
ls -lh "$REL_DIR"

echo "=== [5/5] Running HTTP/CGI E2E + 7-Gate GPL & MIPS32le QEMU Verification ==="
python3 "$REPO/tests/test_apple_ui_api_e2e.py"
python3 "$REPO/tools/verify_wyze_bulbcam_fw.py" --output-dir "$OUT_DIR"
echo "=== BUILD & VERIFICATION COMPLETE ==="
