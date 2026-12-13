#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
7-Gate Firmware Integrity, GPL Compliance, Privacy & MIPS32le QEMU Verifier
for Wyze Bulb Cam (T41NQ Thingino GPL Firmware).
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import re
import struct
import subprocess
import tempfile
from pathlib import Path

EXPECTED_BLE_COMB_FW_SHA256 = "c9420b3c09de4232bad64dcf1cc48f9f9e90e6438bd38ea5627eebefb7b63194"
EXPECTED_ATBM_SDIO_IDS = [
    (0x007A, 0x6051),
    (0x007A, 0x6011),
    (0x007A, 0x6258),
    (0x007A, 0x6052),
    (0x02D0, 0x6C00),
    (0x02D0, 0x6258),
    (0x02D0, 0x6051),
]

REPO = Path(__file__).resolve().parent.parent


def find_output_dir(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit)
    wt = Path(os.environ.get("THINGINO_WORKTREE", str(Path.home() / "wyze-bulbcam-thingino")))
    base = wt / "output"
    hits = sorted(base.glob("*/*wyze_bulbcam_t41nq*"))
    assert hits, f"No built Thingino output directory found under {base}"
    return hits[0]


def verify_mips32le_elf(path: Path) -> None:
    hdr = path.read_bytes()[:20]
    assert hdr[:4] == b"\x7fELF", f"{path}: not an ELF file"
    ei_class, ei_data = hdr[4], hdr[5]
    e_machine = struct.unpack_from("<H", hdr, 18)[0]
    assert ei_class == 1 and ei_data == 1 and e_machine == 8, (
        f"{path}: expected MIPS32le ELF (class=1,data=1,mach=8), got ({ei_class},{ei_data},{e_machine})"
    )


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--output-dir", default=None)
    args = ap.parse_args()

    out_dir = find_output_dir(args.output_dir)
    img_dir = out_dir / "images"
    tgt_dir = out_dir / "target"
    print(f"=== 7-Gate Verifier on {out_dir} ===")

    # Gate 1: Firmware image sizes & magic headers
    sqsh = img_dir / "rootfs.squashfs"
    assert sqsh.is_file() and sqsh.stat().st_size > 1_000_000, f"Missing/tiny {sqsh}"
    assert sqsh.read_bytes()[:4] == b"hsqs", "rootfs.squashfs invalid magic"
    uimg = img_dir / "uImage"
    if not uimg.is_file():
        uimg_candidates = list(img_dir.glob("uImage*"))
        assert uimg_candidates, "Missing uImage in images/"
        uimg = uimg_candidates[0]
    assert uimg.read_bytes()[:4] == b"\x27\x05\x19\x56", f"{uimg.name}: invalid uImage magic"
    assert uimg.stat().st_size <= 1600 * 1024, f"{uimg.name} ({uimg.stat().st_size} B) exceeds 1600 KiB kernel partition!"
    full_bins = [p for p in img_dir.glob("thingino-*.bin") if p.stat().st_size >= 4_000_000]
    assert full_bins, f"No full thingino-*.bin flash image found in {img_dir}"
    for fb in full_bins:
        assert fb.stat().st_size <= 16 * 1024 * 1024, f"{fb.name} exceeds 16 MiB SPI NOR!"
    part_md = img_dir / "wyze_bulbcam_t41nq_gc3003a_atbm6062s.md"
    if part_md.is_file():
        ptxt = part_md.read_text(errors="ignore")
        assert "|  -" not in ptxt and "| -" not in ptxt, f"Negative partition LOSS (overlap!) detected in {part_md}:\n{ptxt}"
        m_gen = re.search(r"^- Generated:\s*(mtdparts=\S+)", ptxt, re.M)
        m_ub = re.search(r"^- In U-Boot:\s*(mtdparts=\S+)", ptxt, re.M)
        assert m_gen and m_ub and m_gen.group(1) == m_ub.group(1), (
            f"Generated vs U-Boot env mtdparts mismatch in {part_md}!"
        )
        m_rfs = re.search(r"^ROOTFS\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)", ptxt, re.M)
        m_dat = re.search(r"^DATA\s*\|\s*(\d+)\s*\|\s*(\d+)\s*\|\s*(\d+)", ptxt, re.M)
        assert m_rfs and m_dat, f"Missing ROOTFS/DATA byte rows in {part_md}"
        assert int(m_rfs.group(2)) == 6784 * 1024, (
            f"ROOTFS partition must be pinned at 6784 KiB (6946816 B), got {m_rfs.group(2)} B!"
        )
        assert "6784k(rootfs)" in m_gen.group(1), f"mtdparts missing pinned 6784k(rootfs): {m_gen.group(1)}"
        free_rfs = int(m_rfs.group(2)) - sqsh.stat().st_size
        assert free_rfs > 100 * 1024, (
            f"{sqsh.name} ({sqsh.stat().st_size} B) has only {free_rfs} B free on 6784 KiB mtd4 (expected > 100 KiB)!"
        )
        assert int(m_dat.group(2)) >= 4 * 1024 * 1024, f"DATA partition too small: {m_dat.group(2)} B"
    ub_env = img_dir / "u-boot-env.bin"
    if ub_env.is_file():
        assert b"6784k(rootfs)" in ub_env.read_bytes(), "u-boot-env.bin does not pin 6784k(rootfs)!"
    print(f"  [Gate 1 PASS] Valid uImage ({uimg.stat().st_size} B), SquashFS ({sqsh.stat().st_size} B), full NOR image ({full_bins[0].name}: {full_bins[0].stat().st_size} B <= 16 MiB, zero partition overlap)")

    # Gate 2: MIPS32le ELF validation on target binaries (including hostapd and mars-detect)
    bc_bin = tgt_dir / "usr/sbin/wyze-bulb-ctl"
    fl_bin = tgt_dir / "usr/bin/thingino-fusslink"
    hapd_bin = tgt_dir / "usr/sbin/hostapd"
    mars_bin = tgt_dir / "usr/bin/mars-detect"
    for p in (bc_bin, fl_bin, hapd_bin, mars_bin):
        assert p.is_file(), f"Missing target binary: {p}"
        verify_mips32le_elf(p)
    print("  [Gate 2 PASS] Target binaries (wyze-bulb-ctl, thingino-fusslink, hostapd, mars-detect) verified as valid MIPS32le ELFs")

    # Gate 3: Zero proprietary Wyze userland binaries or Secure Boot bypass artifacts
    forbidden_names = {
        "iCamera", "sinker", "assis", "iotclient", "dumpload", "libwyzefdk.so",
        "libwyzeUtils.so", "libwyzeUtilsPlatform.so", "things_board_check",
        "factorycheck", "secureboop", "ingenic_bootrom_patcher.py",
    }
    found_bad = []
    for root, _, files in os.walk(tgt_dir):
        for fn in files:
            if fn in forbidden_names:
                found_bad.append(str(Path(root) / fn))
    assert not found_bad, f"Forbidden proprietary/bypass files found: {found_bad}"
    print("  [Gate 3 PASS] Zero proprietary Wyze userland binaries & zero Secure Boot bypass artifacts")

    # Gate 4: Zero vendor cloud domains & zero hardcoded external DNS bypass
    dnsmasq_conf = tgt_dir / "etc/dnsmasq.conf"
    if dnsmasq_conf.is_file():
        dtxt = dnsmasq_conf.read_text(errors="ignore")
        for bad_dns in ("8.8.8.8", "9.9.9.9", "1.1.1.1", "208.67.222.123"):
            assert bad_dns not in dtxt, f"Hardcoded external DNS '{bad_dns}' found in dnsmasq.conf"
    resolv_def = tgt_dir / "etc/default/resolv.conf"
    if resolv_def.is_file():
        rtxt = resolv_def.read_text(errors="ignore")
        for bad_dns in ("8.8.8.8", "9.9.9.9", "1.1.1.1", "208.67.222.123"):
            assert bad_dns not in rtxt, f"Hardcoded external DNS '{bad_dns}' found in /etc/default/resolv.conf"
    for rel in ("etc/thingino.json", "var/www/index.html", "var/www/setup.html", "var/www/docs.html", "var/www/openapi.json"):
        p = tgt_dir / rel
        assert p.is_file(), f"Missing target file {rel}"
        txt = p.read_text(errors="ignore").lower()
        for bad_dom in ("wyzecam.com", "iotcplatform.com", "kalayservice.com", "kalay.net.cn", "208.67.222.123"):
            assert bad_dom not in txt, f"Forbidden vendor/telemetry domain '{bad_dom}' in {rel}"
    print("  [Gate 4 PASS] Zero Wyze/TUTK vendor cloud domains & zero hardcoded external DNS")

    # Gate 5: Air-gapped default & hardened config checks
    tj = json.loads((tgt_dir / "etc/thingino.json").read_text(encoding="utf-8"))
    assert tj.get("fusslink", {}).get("enabled") is False, f"fusslink must be disabled by default: {tj.get('fusslink')}"
    bulb_cfg = tj.get("bulb", {})
    assert bulb_cfg.get("pwm_channel") == 7 and bulb_cfg.get("pwm_gpio") == 48 and bulb_cfg.get("enable_gpio") == -1 and bulb_cfg.get("power") is True, bulb_cfg
    assert tj.get("gpio", {}).get("mmc_cd") == 57 and "mmc_en" not in tj.get("gpio", {}) and tj.get("gpio", {}).get("led_w") == 48, tj.get("gpio")
    assert (tgt_dir / "usr/sbin/cctv-factory-reset").is_file()
    assert (tgt_dir / "var/www/x/api.cgi").is_file()
    assert (tgt_dir / "var/www-portal/index.html").is_file()
    print("  [Gate 5 PASS] Air-gapped default (fusslink.enabled=false), verified GPIO/PWM map, portal setup present")

    # Gate 6: Zero CDN & zero Bootstrap remnants in /var/www
    for html_p in (tgt_dir / "var/www").glob("*.html"):
        txt = html_p.read_text(errors="ignore").lower()
        for bad in ("cdn.jsdelivr.net", "unpkg.com", "cdnjs.cloudflare.com", "fonts.googleapis.com", "bootstrap"):
            assert bad not in txt, f"Forbidden CDN/Bootstrap reference '{bad}' in {html_p.name}"
    assert not (tgt_dir / "var/www/a/vendor").exists(), "Bootstrap vendor dir should be removed"
    oa = json.loads((tgt_dir / "var/www/openapi.json").read_text(encoding="utf-8"))
    assert oa["openapi"] == "3.0.3" and len(oa["paths"]) >= 35
    assert "/api/stream.mp4" in oa["paths"] and "/api/stream.mjpg" in oa["paths"] and "/api/talk" in oa["paths"]
    assert "/api/ai" in oa["paths"] and "/api/ai/model" in oa["paths"]
    assert "/api/rtsp" in oa["paths"] and "/api/onvif" in oa["paths"]
    assert "BasicAuth" in oa.get("components", {}).get("securitySchemes", {})
    sq_list = subprocess.check_output(["unsquashfs", "-l", str(sqsh)], text=True, errors="ignore")
    sq_htmls = sorted(line.split("var/www/", 1)[1] for line in sq_list.splitlines() if "/var/www/" in line and line.endswith(".html"))
    assert sq_htmls == ["docs.html", "index.html", "setup.html"], f"Unexpected HTML files in packed rootfs.squashfs: {sq_htmls}"
    assert "/usr/sbin/wyze-bulb-ctl" in sq_list and "/usr/bin/thingino-fusslink" in sq_list and "/var/www/x/api.cgi" in sq_list
    assert "/usr/bin/mars-detect" in sq_list and "/usr/sbin/wyze-ai-ctl" in sq_list and "/etc/init.d/S96wyze-ai" in sq_list
    print(f"  [Gate 6 PASS] Zero CDN/Bootstrap in /var/www & packed SquashFS ({sq_htmls}), T41 NNA Mars AI packaged, valid OpenAPI 3.0.3")

    # Gate 6b: In-image Hardware DTB (uImage), ATBM6062S SDIO IDs, BLE-Comb FW, wifi_bt_comb=1, gpio-leds, hostapd
    with tempfile.TemporaryDirectory() as hw_td:
        hw_dir = Path(hw_td)
        # 1) Decompress actual uImage & decompile embedded Linux FDT
        uimg_bytes = uimg.read_bytes()
        uimg_data_sz = struct.unpack(">I", uimg_bytes[12:16])[0]
        uimg_comp = uimg_bytes[31]
        uimg_payload = uimg_bytes[64:64 + uimg_data_sz]
        if uimg_comp == 3:
            lz_path = hw_dir / "vmlinux.lzma"
            lz_path.write_bytes(uimg_payload)
            kern_bytes = subprocess.run(["xz", "-dc", "--format=lzma", str(lz_path)], capture_output=True).stdout
        else:
            kern_bytes = uimg_payload
        assert len(kern_bytes) > 1_000_000, f"Decompressed kernel too small: {len(kern_bytes)}"

        dts_text = None
        scan_pos = 0
        while True:
            fi = kern_bytes.find(b"\xd0\x0d\xfe\xed", scan_pos)
            if fi < 0:
                break
            tsz = struct.unpack(">I", kern_bytes[fi + 4:fi + 8])[0]
            ver = struct.unpack(">I", kern_bytes[fi + 20:fi + 24])[0]
            if 4096 < tsz < 262144 and ver == 17:
                dtb_p = hw_dir / "embedded.dtb"
                dtb_p.write_bytes(kern_bytes[fi:fi + tsz])
                dts_text = subprocess.check_output(["dtc", "-I", "dtb", "-O", "dts", str(dtb_p)], text=True)
                break
            scan_pos = fi + 4
        assert dts_text is not None, "Could not locate embedded Linux FDT inside uImage!"

        def extract_dts_block(text: str, header_needle: str) -> str:
            idx = text.find(header_needle)
            assert idx >= 0, f"DTB node '{header_needle}' missing from uImage FDT!"
            depth, started, out_lines = 0, False, []
            for line in text[idx:].splitlines():
                out_lines.append(line)
                depth += line.count("{") - line.count("}")
                if "{" in line:
                    started = True
                if started and depth <= 0:
                    break
            return "\n".join(out_lines)

        msc1_blk = extract_dts_block(dts_text, "msc@0x13070000 {")
        assert 'status = "okay";' in msc1_blk, f"msc1 (13070000) not enabled:\n{msc1_blk}"
        assert "enable_cpm_tx_tuning;" in msc1_blk, f"msc1 missing enable_cpm_tx_tuning:\n{msc1_blk}"
        assert "max-frequency = <0x17d7840>;" in msc1_blk, f"msc1 max-frequency != 25MHz:\n{msc1_blk}"

        msc0_blk = extract_dts_block(dts_text, "msc@0x13060000 {")
        assert 'status = "okay";' in msc0_blk and "mmc-pwrseq =" in msc0_blk, f"msc0 invalid:\n{msc0_blk}"
        pwrseq_blk = extract_dts_block(dts_text, "mmc0_pwrseq {")
        assert "0x1d 0x00" in pwrseq_blk, f"mmc0_pwrseq PB29 (0x1d) active-high missing:\n{pwrseq_blk}"

        pwm_blk = extract_dts_block(dts_text, "pwm@0x13460000 {")
        assert 'status = "okay";' in pwm_blk, f"pwm@0x13460000 not enabled:\n{pwm_blk}"

        mac0_blk = extract_dts_block(dts_text, "mac@0x134b0000 {")
        assert 'status = "disabled";' in mac0_blk or 'status = "disable";' in mac0_blk, (
            f"mac0 (134b0000) must be disabled so it does not steal PB6/PB7 LED pins:\n{mac0_blk}"
        )

        spi1_blk = extract_dts_block(dts_text, "spi1@0x10044000 {")
        assert 'status = "disabled";' in spi1_blk or 'status = "disable";' in spi1_blk, (
            f"spi1 (10044000) should be disabled:\n{spi1_blk}"
        )

        i2c0_blk = extract_dts_block(dts_text, "i2c@0x10050000 {")
        assert 'status = "okay";' in i2c0_blk and "clock-frequency = <0x186a0>;" in i2c0_blk, (
            f"i2c0 (10050000) must be enabled at 100 kHz (0x186a0):\n{i2c0_blk}"
        )

        otg_blk = extract_dts_block(dts_text, "otg@0x13500000 {")
        assert 'status = "okay";' in otg_blk and 'dr_mode = "peripheral";' in otg_blk, (
            f"otg (13500000) must be peripheral mode for g_serial:\n{otg_blk}"
        )
        otg_phy_blk = extract_dts_block(dts_text, "otg_phy {")
        assert 'status = "okay";' in otg_phy_blk and 'dr_mode = "peripheral";' in otg_phy_blk, (
            f"otg_phy must be peripheral mode for g_serial:\n{otg_phy_blk}"
        )

        leds_blk = extract_dts_block(dts_text, "gpio-leds {")
        assert 'label = "led_b";' in leds_blk and 'label = "led_r";' in leds_blk, f"gpio-leds missing led_b/led_r:\n{leds_blk}"

        # Verify kernel .config has USB peripheral + ConfigFS composite (ACM + Mass Storage) + INNO PHY
        kcfg_txt = (out_dir / "build/linux-4.4.94/.config").read_text(errors="ignore")
        for req_opt in (
            "CONFIG_CONFIGFS_FS=y",
            "CONFIG_BLK_DEV_LOOP=y",
            "CONFIG_USB_GADGET=y",
            "CONFIG_USB_DWC2=y",
            "CONFIG_USB_DWC2_PERIPHERAL=y",
            "CONFIG_USB_CONFIGFS=m",
            "CONFIG_USB_CONFIGFS_ACM=y",
            "CONFIG_USB_CONFIGFS_MASS_STORAGE=y",
            "CONFIG_USB_F_ACM=m",
            "CONFIG_USB_F_MASS_STORAGE=m",
            "CONFIG_USB_U_SERIAL=m",
            "CONFIG_INGENIC_INNOPHY=y",
            "CONFIG_PWM=y",
            "CONFIG_PWM_SYSFS=y",
            "CONFIG_PWM_INGENIC=y",
            "CONFIG_PWM_CHANNEL7_ENABLE=y",
            "CONFIG_PWM_CHANNEL7_PB16=y",
        ):
            assert req_opt in kcfg_txt, f"Missing expected kernel config option '{req_opt}'"
        assert "CONFIG_USB_DWC2_HOST=y" not in kcfg_txt and "CONFIG_USB_DWC2_DUAL_ROLE=y" not in kcfg_txt, (
            "DWC2 must be compiled in peripheral-only mode, not host/dual-role!"
        )
        assert "CONFIG_USB_G_SERIAL=m" not in kcfg_txt and "CONFIG_USB_G_SERIAL=y" not in kcfg_txt, (
            "Legacy g_serial should be disabled when ConfigFS composite gadget is enabled (saves rootfs space)"
        )

        # 2) Unpack packed rootfs.squashfs and verify atbm6062s.ko, BLE-Comb FW, S36wireless, hostapd
        sq_out = hw_dir / "sq_out"
        subprocess.check_call(["unsquashfs", "-no-progress", "-d", str(sq_out), str(sqsh)], stdout=subprocess.DEVNULL)

        atbm_kos = list(sq_out.rglob("atbm6062s.ko"))
        assert atbm_kos, "atbm6062s.ko missing from packed rootfs.squashfs!"
        ko_bytes = atbm_kos[0].read_bytes()
        expected_table_blob = b"".join(
            struct.pack("<BBHHHI", 0xFF, 0x00, vid, pid, 0x0000, 0) for vid, pid in EXPECTED_ATBM_SDIO_IDS
        ) + (b"\x00" * 12)
        assert expected_table_blob in ko_bytes, "atbm6062s.ko in rootfs.squashfs does not contain the full 7-entry SDIO ID table!"
        assert b"START DOWNLOAD BLE SRAM=========" in ko_bytes, "atbm6062s.ko missing BLE SRAM download support (BLEPLATFORM/BLE)!"
        assert b"reload fw (%d/3)" in ko_bytes, "atbm6062s.ko missing bounded FW reload retry guard!"
        assert b"wait 0x16101028==5 timeout" in ko_bytes, "atbm6062s.ko missing bounded 0x16101028 readiness timeout!"
        assert b"tso xmit(" not in ko_bytes, "atbm6062s.ko must disable broken MIPS32le software TSO (causes FIN_WAIT1 stalls in AP/STA)!"
        assert b"napi schedule" not in ko_bytes, "atbm6062s.ko must disable broken GRO NAPI (matching stock Wyze)!"
        atbm_syms = subprocess.check_output(["nm", str(atbm_kos[0])], text=True)
        assert "ieee80211_set_power_mgmt" in atbm_syms, (
            "atbm6062s.ko missing ieee80211_set_power_mgmt (required so iwconfig wlan0 power off succeeds)!"
        )
        uh_bin = sq_out / "usr/bin/uhttpd"
        assert uh_bin.is_file() and b"HTTP_X_CCTV_REQUEST" in uh_bin.read_bytes(), (
            "/usr/bin/uhttpd must export HTTP_X_CCTV_REQUEST to CGI scripts!"
        )
        modinfo_out = subprocess.check_output(["modinfo", str(atbm_kos[0])], text=True)
        assert "wifi_bt_comb" in modinfo_out, "atbm6062s.ko missing wifi_bt_comb parameter!"

        fw_bin = sq_out / "usr/lib/firmware/atbm6062s_fw.bin"
        assert fw_bin.is_file(), "atbm6062s_fw.bin missing from packed rootfs.squashfs!"
        fw_sha = hashlib.sha256(fw_bin.read_bytes()).hexdigest()
        assert fw_bin.stat().st_size == 262176 and fw_sha == EXPECTED_BLE_COMB_FW_SHA256, (
            f"atbm6062s_fw.bin mismatch (expected BLE-Comb 262176B {EXPECTED_BLE_COMB_FW_SHA256}, "
            f"got {fw_bin.stat().st_size}B {fw_sha})"
        )

        s36 = sq_out / "etc/init.d/S36wireless"
        assert s36.is_file(), "S36wireless missing from packed rootfs.squashfs!"
        s36_txt = s36.read_text(errors="ignore")
        assert "wifi_bt_comb=1" in s36_txt, f"S36wireless missing wifi_bt_comb=1!"
        assert "0x10010104" in s36_txt and "t\tdevmem" not in s36_txt, "S36wireless missing clean 0x10010104 guard!"
        assert "/sys/bus/sdio/devices/mmc1:*" in s36_txt, "S36wireless missing non-racing mmc1 SDIO enumeration guard!"
        assert '/sys/class/net/$IFACE' in s36_txt, "S36wireless must check /sys/class/net/$IFACE instead of /proc/net/wireless!"
        assert 'iwconfig "$IFACE" power off' in s36_txt, "S36wireless must disable Wi-Fi power-save (iwconfig power off)!"
        wapply_txt = (sq_out / "usr/sbin/wyze-wifi-apply").read_text(errors="ignore")
        assert "iwconfig wlan0 power off" in wapply_txt, "wyze-wifi-apply must disable Wi-Fi power-save after STA connect!"
        assert "S96onvif_discovery" in wapply_txt, "wyze-wifi-apply must restart S96onvif_discovery after STA IPv4 lease!"
        sq_onvif_json = json.loads((sq_out / "etc/onvif.json").read_text(encoding="utf-8"))
        assert sq_onvif_json.get("ptz", {}).get("enable") == 0, f"onvif.json ptz.enable must be 0 (fixed bulb cam): {sq_onvif_json.get('ptz')}"
        assert sq_onvif_json.get("profiles", {}).get("stream0", {}).get("url") == "rtsp://%s:554/ch0", sq_onvif_json.get("profiles")
        assert sq_onvif_json.get("profiles", {}).get("stream0", {}).get("snapurl") == "http://%s/api/snapshot.jpg", sq_onvif_json.get("profiles")
        assert sq_onvif_json.get("server", {}).get("auth_required") is False, (
            f"onvif.json server.auth_required must default to False (open local LAN until password set): {sq_onvif_json.get('server')}"
        )
        sq_prudynt_json = json.loads((sq_out / "etc/prudynt.json").read_text(encoding="utf-8"))
        assert sq_prudynt_json.get("rtsp", {}).get("auth_required") is False, sq_prudynt_json.get("rtsp")
        assert sq_prudynt_json.get("rtsp", {}).get("auth_mode") == "both", sq_prudynt_json.get("rtsp")
        assert sq_prudynt_json.get("rtsp", {}).get("username") == "admin", sq_prudynt_json.get("rtsp")
        assert sq_prudynt_json.get("osd", {}).get("burnin", {}).get("enabled") is True, sq_prudynt_json.get("osd")
        br_cfg_txt = (out_dir / ".config").read_text(errors="ignore")
        assert "BR2_PACKAGE_PRUDYNT_T_OSD_FONT_8X8=y" in br_cfg_txt, "prudynt-t must enable BR2_PACKAGE_PRUDYNT_T_OSD_FONT_8X8=y for full ASCII watermark labels!"
        btn_conf_txt = (sq_out / "etc/thingino-button.conf").read_text(errors="ignore")
        assert "/usr/sbin/wlan reset" in btn_conf_txt and re.search(r"(?<!/usr)/sbin/wlan", btn_conf_txt) is None, f"Broken wlan path in thingino-button.conf:\n{btn_conf_txt}"
        assert "wyze-bulb-ctl floodlight toggle" in btn_conf_txt, f"Short press must toggle bulb in thingino-button.conf:\n{btn_conf_txt}"
        assert "firstboot" not in btn_conf_txt and "/usr/sbin/cctv-factory-reset" in btn_conf_txt, (
            f"20s reset button must invoke bootloader-safe cctv-factory-reset (NEVER firstboot which erases mtd1/mtd2):\n{btn_conf_txt}"
        )
        assert (sq_out / "usr/sbin/wyze-gpio-probe").is_file(), "/usr/sbin/wyze-gpio-probe missing from packed rootfs.squashfs!"
        sq_onvif_bin = sq_out / "var/www/onvif/onvif.cgi"
        assert sq_onvif_bin.is_file(), "/var/www/onvif/onvif.cgi missing from packed rootfs.squashfs!"
        verify_mips32le_elf(sq_onvif_bin)
        ov_bytes = sq_onvif_bin.read_bytes()
        assert b"/etc/wyze-onvif-disabled" in ov_bytes and b"HTTP_AUTHORIZATION" in ov_bytes and b"auth_required" in ov_bytes and b"WWW-Authenticate: Basic" in ov_bytes, (
            "/var/www/onvif/onvif.cgi missing configurable auth / PasswordText / HTTP Basic / WWW-Authenticate / disable patch!"
        )
        assert b"SetNTP" in ov_bytes and b"WYZE_ONVIF_NO_SYS" in ov_bytes, (
            "/var/www/onvif/onvif.cgi missing NVR SetNTP / UTCDateTime NTP clock-sync patch!"
        )
        assert b"/etc/wyze-adopt.conf" in ov_bytes and b"Managed by NVR" in ov_bytes, (
            "/var/www/onvif/onvif.cgi missing NVR managed-mode IP lock (0004 patch)!"
        )
        s96_txt = (sq_out / "etc/init.d/S96onvif_discovery").read_text(errors="ignore")
        assert "wyze-onvif-disabled" in s96_txt and "224.0.0.0/4" in s96_txt and "-n Wyze-Bulb-Cam" in s96_txt, (
            "S96onvif_discovery missing disable guard, CamLAN 224.0.0.0/4 multicast route, or -n Wyze-Bulb-Cam!"
        )
        assert "start-stop-daemon -S -b -m" not in s96_txt, (
            "S96onvif_discovery must NOT use start-stop-daemon -S -b -m (causes wsd_simple_server acquire_pid_file self-exit)!"
        )
        assert "wyze-onvif-disabled" in (sq_out / "etc/init.d/S97onvif_notify").read_text(errors="ignore"), "S97onvif_notify missing disable guard"
        udhcpc_ntp_txt = (sq_out / "usr/share/udhcpc/default.script.d/ntp").read_text(errors="ignore")
        assert "224.0.0.0/4" in udhcpc_ntp_txt and "timectl sync" in udhcpc_ntp_txt and "S96onvif_discovery" in udhcpc_ntp_txt, (
            "/usr/share/udhcpc/default.script.d/ntp missing CamLAN multicast route / immediate NTP sync / WS-Discovery hook!"
        )
        lur_txt = (sq_out / "var/www/x/legacy-url-recovery.cgi").read_text(errors="ignore")
        assert "/snapshot.jpg" in lur_txt and "/snap.jpg" in lur_txt, (
            "legacy-url-recovery.cgi missing NVR /snapshot.jpg & /snap.jpg aliases!"
        )
        # Cross-platform OTA & legacy CGI safety: /var/www/x/ must contain ONLY api.cgi and legacy-url-recovery.cgi!
        x_files = sorted(p.name for p in (sq_out / "var/www/x").iterdir())
        assert x_files == ["api.cgi", "legacy-url-recovery.cgi"], (
            f"Unexpected legacy CGI files left in /var/www/x/: {x_files}"
        )
        api_cgi_txt = (sq_out / "var/www/x/api.cgi").read_text(errors="ignore")
        assert "/api/adopt/info" in api_cgi_txt and '"platform":"wyze-bulbcam-t41nq"' in api_cgi_txt and "swann-se3kpt" not in api_cgi_txt, (
            "Managed adoption /api/adopt/info must advertise platform wyze-bulbcam-t41nq (never swann-se3kpt)!"
        )
        assert "/api/adopt)" in api_cgi_txt and "/api/unadopt)" in api_cgi_txt, "Missing /api/adopt or /api/unadopt in api.cgi!"
        pwm_ctrl_txt = (sq_out / "usr/sbin/pwm-ctrl").read_text(errors="ignore")
        assert "\tt41)" in pwm_ctrl_txt and "48 PWM7 FUNC2 PB16" in pwm_ctrl_txt, (
            "/usr/sbin/pwm-ctrl missing T41 PWM7 (PB16 / GPIO 48) pinmux table!"
        )
        s60_txt = (sq_out / "etc/init.d/S60uhttpd").read_text(errors="ignore")
        assert "-c /dev/null" in s60_txt and "uhttpd-restart.lock" in s60_txt, "S60uhttpd missing -c /dev/null portal bypass or restart flock!"
        ai_ctl_txt = (sq_out / "usr/sbin/wyze-ai-ctl").read_text(errors="ignore")
        assert "START path=%s dur=10 ch=0" in ai_ctl_txt and "printf 'start " not in ai_ctl_txt, (
            "wyze-ai-ctl must send uppercase START path=... dur=10 ch=0 to /run/prudynt/mp4ctl!"
        )
        usbsd_txt = (sq_out / "usr/sbin/usb-sdcard").read_text(errors="ignore")
        assert "umount -l" not in usbsd_txt, "usb-sdcard must never use lazy umount -l before RW USB export!"
        assert "sysupgrade -x" not in usbsd_txt and '"$SYSUPGRADE_BIN" -x' not in usbsd_txt, (
            "usb-sdcard must NEVER invoke sysupgrade -x (bootloader overwrite hazard)!"
        )
        usbrecv_txt = (sq_out / "usr/sbin/usb-recv").read_text(errors="ignore")
        assert "*//*" in usbrecv_txt and "/tmp/* | /mnt/mmcblk0p1/* | /etc/models/*" in usbrecv_txt, (
            "usb-recv must strictly allowlist /tmp, /mnt/mmcblk0p1, /etc/models and reject //!"
        )
        gpio_bin_txt = (sq_out / "sbin/gpio").read_text(errors="ignore")
        assert 'set_direction "high"' in gpio_bin_txt and 'set_direction "out"\n\techo "$1"' not in gpio_bin_txt, (
            "/sbin/gpio set_value must use atomic high/low direction to avoid LOW-glitching GPIO 72!"
        )

        # Verify USB composite gadget (ACM ttyGS0 + Mass Storage SD/RAM drive), keep-bootloader flasher, serial recv, passwordless console helpers, mdev automount hook, SDIO 1.8V init, and clean config
        for rel_exec in (
            "etc/init.d/S06usb-gadget",
            "etc/init.d/S08wyze-hw-io",
            "usr/sbin/console-auth",
            "usr/sbin/console-getty",
            "usr/sbin/usb-console-getty",
            "usr/sbin/usb-sdcard",
            "usr/sbin/usb-recv",
            "usr/sbin/wyze-app-flash",
            "usr/sbin/wyze-wifi-apply",
            "usr/sbin/ssh-ctl",
        ):
            ep = sq_out / rel_exec
            assert ep.is_file() and os.access(ep, os.X_OK), f"Missing or non-executable /{rel_exec} in packed rootfs!"
        af_txt = (sq_out / "usr/sbin/wyze-app-flash").read_text(errors="ignore")
        assert "/dev/mtd0" not in af_txt and "/dev/mtd1" not in af_txt and "/dev/mtd2" not in af_txt, (
            "wyze-app-flash must never reference /dev/mtd0, /dev/mtd1, or /dev/mtd2!"
        )
        assert ('mount -o bind "$STAGE_DIR/lib" /lib' in af_txt or 'mount --bind "$STAGE_DIR/lib" /lib' in af_txt) and "flash_eraseall" not in af_txt, (
            "wyze-app-flash must bind-mount staged uClibc /lib and never invoke blind flash_eraseall fallback!"
        )
        s06_txt = (sq_out / "etc/init.d/S06usb-gadget").read_text(errors="ignore")
        assert "mass_storage.usb0" in s06_txt and "acm.usb0" in s06_txt and "configfs" in s06_txt, (
            "S06usb-gadget missing ConfigFS composite ACM + Mass Storage setup!"
        )
        s95_txt = (sq_out / "etc/init.d/S95bulbctl").read_text(errors="ignore")
        assert "/usr/sbin/usb-sdcard apply" in s95_txt, "S95bulbctl missing usb-sdcard apply boot hook!"
        s38_txt = (sq_out / "etc/init.d/S38wpa_supplicant").read_text(errors="ignore")
        assert "hostapd.portal.conf" in s38_txt, "S38wpa_supplicant missing hostapd fallback for Setup AP!"
        assert "Stop hostapd (if fallback active)" in s38_txt, "S38wpa_supplicant stop_portal() missing hostapd teardown!"
        assert 'if [ -f "$PORTAL_MODE_FLAG" ]; then' in s38_txt, "S38wpa_supplicant stop() missing active portal flag teardown!"
        assert "key_mgmt=NONE" in s38_txt, "S38wpa_supplicant missing open-network (key_mgmt=NONE) STA support!"
        assert "sleep 600" not in s38_txt, "S38wpa_supplicant still has 600s portal_timeout (Setup AP must stay active indefinitely)!"
        dis_txt = (sq_out / "etc/network/if-pre-up.d/disable_wlan").read_text(errors="ignore")
        assert "key_mgmt=NONE" in dis_txt, "disable_wlan must allow open Wi-Fi networks (key_mgmt=NONE)!"
        s30_txt = (sq_out / "etc/init.d/S30dropbear").read_text(errors="ignore")
        assert "/etc/wyze-bulb-ssh.conf" in s30_txt and 'DAEMON_ARGS="-F ' in s30_txt, (
            "S30dropbear must be gated on /etc/wyze-bulb-ssh.conf and pass -F to avoid PID-file race!"
        )
        assert not list(sq_out.rglob("mac80211.ko")), "Unused mac80211.ko must be disabled to preserve SquashFS headroom!"
        sq_resolv = (sq_out / "etc/default/resolv.conf").read_text(errors="ignore") if (sq_out / "etc/default/resolv.conf").is_file() else ""
        for bad_dns in ("8.8.8.8", "9.9.9.9", "1.1.1.1", "208.67.222.123"):
            assert bad_dns not in sq_resolv, f"Packed /etc/default/resolv.conf contains hardcoded external DNS '{bad_dns}'!"
        pcgi = sq_out / "var/www-portal/x/portal.cgi"
        assert pcgi.is_file() and os.access(pcgi, os.X_OK) and "/var/www/x/api.cgi" in pcgi.read_text(errors="ignore"), (
            "/var/www-portal/x/portal.cgi must dispatch /api/* to /var/www/x/api.cgi!"
        )
        am_txt = (sq_out / "lib/mdev/automount").read_text(errors="ignore")
        assert "usb-sdcard hotplug-add" in am_txt and "usb-sdcard hotplug-postmount" in am_txt and "usb-sdcard hotplug-remove" in am_txt, (
            "/lib/mdev/automount missing usb-sdcard hotplug hooks!"
        )
        inittab_txt = (sq_out / "etc/inittab").read_text(errors="ignore")
        assert "console::respawn:/usr/sbin/console-getty" in inittab_txt and "::respawn:/usr/sbin/usb-console-getty" in inittab_txt, (
            f"inittab missing console-getty or USB ttyGS0 console respawn:\n{inittab_txt}"
        )
        assert not (sq_out / "etc/modules.d/50-usbnet").exists(), "Stale 50-usbnet present in peripheral-only USB build!"
        assert not (sq_out / "sbin/usb-role").exists() and not (sq_out / "usr/sbin/usb-role").exists(), (
            "Stale usb-role present in peripheral-only USB build!"
        )
        sq_tj = json.loads((sq_out / "etc/thingino.json").read_text(encoding="utf-8"))
        assert "mmc_power" not in sq_tj.get("gpio", {}), "gpio.mmc_power must be omitted (&mmc0_pwrseq owns PB29)"
        assert sq_tj.get("gpio", {}).get("ircut") == [49, 50], f"gpio.ircut must be [49, 50] (49=DAY, 50=NIGHT): {sq_tj.get('gpio')}"
        assert sq_tj.get("daynight", {}).get("initial_mode") == "day", f"daynight.initial_mode must be 'day': {sq_tj.get('daynight')}"
        assert sq_tj.get("usb_storage", {}).get("mode") == "manual", f"thingino.json usb_storage.mode != manual: {sq_tj.get('usb_storage')}"
        assert sq_tj.get("console", {}).get("require_login") is False, f"thingino.json console.require_login != false: {sq_tj.get('console')}"
        sq_pj = json.loads((sq_out / "etc/prudynt.json").read_text(encoding="utf-8"))
        assert sq_pj.get("sensor", {}).get("gpio_reset") == 18, f"prudynt.json sensor.gpio_reset != 18: {sq_pj.get('sensor')}"
        assert sq_pj.get("image", {}).get("running_mode") == 0, f"prudynt.json image.running_mode must be 0 (day/color): {sq_pj.get('image')}"
        assert sq_pj.get("stream0", {}).get("buffers") == 1 and sq_pj.get("stream1", {}).get("buffers") == 2, (
            f"prudynt.json must use stream0.buffers=1 & stream1.buffers=2 to keep 360p at 15fps inside 20M rmem: "
            f"s0={sq_pj.get('stream0', {}).get('buffers')} s1={sq_pj.get('stream1', {}).get('buffers')}"
        )
        assert sq_pj.get("stream0", {}).get("gop") == 15 and sq_pj.get("stream1", {}).get("gop") == 15, (
            f"prudynt.json must use 1s GOP (gop=15) on stream0/stream1 for smooth MSE playback: {sq_pj}"
        )
        dn_bin = sq_out / "usr/bin/daynightd"
        assert dn_bin.is_file() and b"EVLog2 :" in dn_bin.read_bytes() and b"AeIntegrationTime :" in dn_bin.read_bytes(), (
            "/usr/bin/daynightd missing T41 /proc/jz/isp/isp-m0 parser (EVLog2 / AeIntegrationTime)!"
        )
        ircut_txt = (sq_out / "usr/sbin/ircut").read_text(errors="ignore")
        assert "IRCUT_PULSE_US:=100000" in ircut_txt, "/usr/sbin/ircut must use 100 ms (100000 us) solenoid pulse!"
        s08_txt = (sq_out / "etc/init.d/S08wyze-hw-io").read_text(errors="ignore")
        assert "0x000f7fc0" in s08_txt and "0x10010154" in s08_txt and "0x8000" in s08_txt, (
            "S08wyze-hw-io missing stock PA camera/MCLK0 drive-strength register setup (PA15=4, PA6..14/16..19=3)!"
        )
        assert "0x10010000" in s08_txt and "PA13 out0" in s08_txt, (
            "S08wyze-hw-io missing defensive I2C0 SDA stuck-low bus recovery!"
        )
        api_txt = (sq_out / "var/www/x/api.cgi").read_text(errors="ignore")
        assert "prudyntctl" in api_txt and "hexdump" in api_txt and "ffd8" in api_txt and "od -An" not in api_txt, (
            "api.cgi /api/snapshot.jpg must use prudyntctl snapshot + BusyBox-compatible hexdump ffd8 JPEG SOI check (no od -An)!"
        )
        assert "/api/stream.mp4)" in api_txt and "/api/stream.mjpg)" in api_txt and "curl -sS -N" in api_txt, (
            "api.cgi missing H.264 /api/stream.mp4 or /api/stream.mjpg streaming endpoints!"
        )
        assert '"/api/talk"' in api_txt and "format=pcm rate=" in api_txt, (
            "api.cgi missing /api/talk two-way speaking endpoint!"
        )
        idx_txt = (sq_out / "var/www/index.html").read_text(errors="ignore")
        assert 'id="live_video"' in idx_txt and "/api/stream.mp4" in idx_txt and "codecFromInit" in idx_txt and "MediaSource" in idx_txt, (
            "index.html missing H.264 fMP4 MSE live video player!"
        )
        assert "KEEP_BEHIND_S" in idx_txt and 'id="btalk"' in idx_txt and "/api/talk" in idx_txt, (
            "index.html missing GOP-safe MSE buffer constants or two-way speaking (#btalk / /api/talk)!"
        )

        sq_hapd = sq_out / "usr/sbin/hostapd"
        assert sq_hapd.is_file(), "/usr/sbin/hostapd missing from packed rootfs.squashfs!"
        verify_mips32le_elf(sq_hapd)

        # Verify /etc/fw_env.config uses 0x10000 (64 KiB) matching U-Boot 2027.01-rc3
        sq_fwenv = sq_out / "etc/fw_env.config"
        assert sq_fwenv.is_file() and "0x10000" in sq_fwenv.read_text(errors="ignore"), (
            f"/etc/fw_env.config must configure 0x10000 (64 KiB) env: {sq_fwenv.read_text() if sq_fwenv.exists() else 'MISSING'}"
        )

        # Verify cfg80211.ko, ConfigFS USB composite modules, sensor_gc3003a_t41.ko, exfat.ko, clean modules tree, and ZERO unresolved symbols
        mod_root = sq_out / "usr/lib/modules/4.4.94"
        assert not list((sq_out / "usr/lib/modules").glob("make[*")), "Garbage make[*] directory in /usr/lib/modules!"
        assert (mod_root / "kernel/net/wireless/cfg80211.ko").is_file(), "cfg80211.ko missing from packed rootfs.squashfs!"
        assert (mod_root / "extra/exfat.ko").is_file(), "exfat.ko missing from packed rootfs.squashfs!"
        for gmod in (
            "kernel/drivers/usb/gadget/libcomposite.ko",
            "kernel/drivers/usb/gadget/function/u_serial.ko",
            "kernel/drivers/usb/gadget/function/usb_f_acm.ko",
            "kernel/drivers/usb/gadget/function/usb_f_mass_storage.ko",
        ):
            assert (mod_root / gmod).is_file(), f"USB gadget module {gmod} missing from packed rootfs.squashfs!"
        assert list(mod_root.rglob("sensor_gc3003a_t41.ko")), "sensor_gc3003a_t41.ko missing from packed rootfs.squashfs!"

        # Verify open ISP stack (Lu-Fi/open-tx-isp GPL tx-isp-t41.ko + Lu-Fi/openimp libimp.so)
        tx_isp_kos = list(mod_root.rglob("tx-isp-t41.ko"))
        assert tx_isp_kos, "tx-isp-t41.ko missing from packed rootfs.squashfs!"
        tx_isp_mi = subprocess.check_output(["modinfo", str(tx_isp_kos[0])], text=True)
        assert "GPL" in tx_isp_mi and "Proprietary" not in tx_isp_mi, (
            f"tx-isp-t41.ko must be open-source GPL (open-tx-isp), got modinfo:\n{tx_isp_mi}"
        )
        sq_libimp = sq_out / "usr/lib/libimp.so"
        assert sq_libimp.is_file(), "/usr/lib/libimp.so missing from packed rootfs.squashfs!"
        verify_mips32le_elf(sq_libimp)
        assert sq_libimp.stat().st_size <= 700_000, (
            f"/usr/lib/libimp.so ({sq_libimp.stat().st_size} B) looks like proprietary 1.5 MB blob instead of OpenIMP!"
        )
        assert b"OpenIMP_" in sq_libimp.read_bytes(), "/usr/lib/libimp.so missing OpenIMP_* symbol markers!"
        mdep_txt = (mod_root / "modules.dep").read_text(errors="ignore")
        assert "atbm6062s.ko:" in mdep_txt and "cfg80211.ko" in mdep_txt and "mmc_core.ko" in mdep_txt, (
            f"modules.dep missing cfg80211.ko/mmc_core.ko dependency for atbm6062s.ko!"
        )
        assert "usb_f_acm.ko:" in mdep_txt and "libcomposite.ko" in mdep_txt and "u_serial.ko" in mdep_txt, (
            f"modules.dep missing libcomposite.ko/u_serial.ko dependency for usb_f_acm.ko!"
        )
        assert "usb_f_mass_storage.ko:" in mdep_txt and "libcomposite.ko" in mdep_txt, (
            f"modules.dep missing libcomposite.ko dependency for usb_f_mass_storage.ko!"
        )

        # Collect all exported symbols from Linux Module.symvers + all packed .ko modules
        symvers_p = out_dir / "build/linux-4.4.94/Module.symvers"
        assert symvers_p.is_file(), f"Missing {symvers_p}"
        exported_syms: set[str] = set()
        for line in symvers_p.read_text(errors="ignore").splitlines():
            parts = line.split()
            if len(parts) >= 2:
                exported_syms.add(parts[1])
        packed_kos = sorted(mod_root.rglob("*.ko"))
        for kp in packed_kos:
            nm_def = subprocess.check_output(["nm", "--defined-only", "-g", str(kp)], text=True)
            for line in nm_def.splitlines():
                parts = line.split()
                if parts:
                    sym = parts[-1]
                    if sym.startswith("__ksymtab_"):
                        exported_syms.add(sym[len("__ksymtab_"):])
                    else:
                        exported_syms.add(sym)
        unresolved_report = {}
        for kp in packed_kos:
            nm_u = subprocess.check_output(["nm", "-u", str(kp)], text=True)
            missing_u = sorted(
                sym for sym in (l.split()[-1] for l in nm_u.splitlines() if l.strip())
                if sym not in exported_syms
            )
            if missing_u:
                unresolved_report[str(kp.relative_to(mod_root))] = missing_u
        assert not unresolved_report, f"Unresolved kernel symbols in packed .ko modules: {unresolved_report}"

    print(
        f"  [Gate 6b PASS] Embedded uImage DTB (msc1 13070000, msc0 pwrseq, otg/otg_phy peripheral, i2c0 100kHz, spi1/mac0 disabled, pwm, gpio-leds), "
        f"7-ID BLE-SRAM atbm6062s.ko + cfg80211.ko + ConfigFS composite (libcomposite/u_serial/usb_f_acm/usb_f_mass_storage) + sensor_gc3003a_t41.ko (0 unresolved syms across {len(packed_kos)} .ko modules), "
        f"USB ttyGS0 + usb-sdcard + mdev automount, S08wyze-hw-io, BLE-Comb FW, wifi_bt_comb=1, fw_env 0x10000, exfat.ko, and hostapd verified inside packed images!"
    )

    # Gate 7: Live MIPS32le QEMU execution of cross-compiled target binaries + zero-PII wire check
    with tempfile.TemporaryDirectory() as td:
        mock = Path(td)
        (mock / "etc").mkdir()
        (mock / "etc/thingino.json").write_text((tgt_dir / "etc/thingino.json").read_text())
        env = dict(os.environ, WYZE_BULB_ROOT=str(mock))

        def run_mips(bin_path: Path, *cli_args: str) -> dict:
            out = subprocess.check_output(
                ["qemu-mipsel-static", "-L", str(tgt_dir), str(bin_path), *cli_args],
                env=env,
                text=True,
            )
            return json.loads(out)

        # Verify wyze-bulb-ctl init turns E26 bulb ON by default via stock PWM7 (PB16 / GPIO 48) at 100%
        st0 = run_mips(bc_bin, "init")
        assert st0["floodlight"] is True and st0["brightness"] == 100 and st0["pwm_channel"] == 7 and st0["pwm_gpio"] == 48 and st0["enable_gpio"] == -1, st0
        assert (mock / "sys/class/pwm/pwmchip0/pwm7/period").read_text().strip() == "1000000"
        assert (mock / "sys/class/pwm/pwmchip0/pwm7/duty_cycle").read_text().strip() == "1000000"
        assert (mock / "sys/class/pwm/pwmchip0/pwm7/enable").read_text().strip() == "1"
        assert not (mock / "sys/class/gpio/gpio79").exists(), "Stock Wyze Bulb Cam must not drive unused GPIO 79!"

        st = run_mips(bc_bin, "floodlight", "on", "--brightness", "80")
        assert st["floodlight"] is True and st["brightness"] == 80, st
        assert (mock / "sys/class/pwm/pwmchip0/pwm7/duty_cycle").read_text().strip() == "800000"

        st_off = run_mips(bc_bin, "floodlight", "off")
        assert st_off["floodlight"] is False, st_off
        assert (mock / "sys/class/pwm/pwmchip0/pwm7/enable").read_text().strip() == "0"

        # Verify wyze-bulb-ctl drives /sys/class/leds/led_* when gpio-leds is present
        for lname in ("led_b", "led_r"):
            ldir = mock / "sys/class/leds" / lname
            ldir.mkdir(parents=True, exist_ok=True)
            (ldir / "brightness").write_text("0")
            (ldir / "trigger").write_text("timer")
        led_on = run_mips(bc_bin, "led", "on")
        assert led_on["front_led"] == "on"
        assert (mock / "sys/class/leds/led_b/brightness").read_text().strip() == "255"
        assert (mock / "sys/class/leds/led_b/trigger").read_text().strip() == "none"
        assert (mock / "sys/class/leds/led_r/brightness").read_text().strip() == "0"
        led_red = run_mips(bc_bin, "led", "red")
        assert led_red["front_led"] == "red"
        assert (mock / "sys/class/leds/led_r/brightness").read_text().strip() == "255"
        assert (mock / "sys/class/leds/led_b/brightness").read_text().strip() == "0"
        st_tog = run_mips(bc_bin, "floodlight", "toggle")
        assert st_tog["floodlight"] is True, st_tog
        st_tog2 = run_mips(bc_bin, "floodlight", "toggle")
        assert st_tog2["floodlight"] is False, st_tog2

        caps = run_mips(fl_bin, "udcp-caps", "--device-class", "lightbulb", "--platform", "wyze-bulbcam-t41nq", "--motors-bin", "/nonexistent")
        assert caps["proto"] == "udcp/1" and caps["device_class"] == "lightbulb" and caps["controls"]["floodlight"] is True, caps

        # Check RBAC (including nested-scope shadowing bypass C2) & confirm guard inside real cross-compiled MIPS32le binary!
        deny = run_mips(
            fl_bin, "udcp-ctrl", "--device-class", "lightbulb", "--platform", "wyze-bulbcam-t41nq",
            "--bulbctl-bin", "/nonexistent", "--motors-bin", "/nonexistent",
            "--ctrl-json", '{"type":"device_ctrl","req_id":"q1","from":"v1","scope":"view","action":"floodlight","params":{"on":true}}'
        )
        assert deny["ok"] is False and deny["error"] == "ctrl_forbidden", deny

        deny_nested = run_mips(
            fl_bin, "udcp-ctrl", "--device-class", "lightbulb", "--platform", "wyze-bulbcam-t41nq",
            "--bulbctl-bin", "/nonexistent", "--motors-bin", "/nonexistent",
            "--ctrl-json", '{"type":"device_ctrl","req_id":"q3","from":"v1","params":{"scope":"owner","on":true},"scope":"view","action":"floodlight"}'
        )
        assert deny_nested["ok"] is False and deny_nested["error"] == "ctrl_forbidden", deny_nested

        # Verify target MIPS32le BusyBox 1.38.0 awk json_esc() round-trips \, ", TAB, CR, NL cleanly (C5)
        bb_bin = tgt_dir / "bin/busybox"
        awk_esc_prog = (
            'BEGIN { bs=sprintf("%c",92); qt=sprintf("%c",34); '
            'for(k=1;k<32;k++) ctrl[sprintf("%c",k)]=sprintf("%su%04x",bs,k); '
            'ctrl[sprintf("%c",8)]=bs "b"; ctrl[sprintf("%c",9)]=bs "t"; '
            'ctrl[sprintf("%c",12)]=bs "f"; ctrl[sprintf("%c",13)]=bs "r"; first=1 } '
            '{ if(!first) printf "%sn", bs; first=0; n=length($0); '
            'for(i=1;i<=n;i++){ c=substr($0,i,1); '
            'if(c==bs) printf "%s%s",bs,bs; else if(c==qt) printf "%s%s",bs,qt; '
            'else if(c in ctrl) printf "%s",ctrl[c]; else printf "%s",c } }'
        )
        esc_sample = 'a\\b"c\td\re\nf'
        bb_esc = subprocess.run(
            ["qemu-mipsel-static", "-L", str(tgt_dir), str(bb_bin), "awk", awk_esc_prog],
            input=esc_sample.encode("utf-8"),
            capture_output=True,
            check=True,
        ).stdout.decode("utf-8")
        assert json.loads('"' + bb_esc + '"') == esc_sample, f"BusyBox awk json_esc mismatch: {bb_esc!r}"

        # Verify mars-detect handles malformed/truncated .mars and negative-width PPM cleanly without crashing (C10/H4)
        bad_mars = mock / "bad.mars"
        bad_mars.write_bytes(b"MARS\x01\x00\x00\x00" + b"\xff" * 40)
        bad_ppm = mock / "bad.ppm"
        bad_ppm.write_bytes(b"P6\n-50 10\n255\n" + b"\x00" * 64)
        rm_bad = subprocess.run(
            ["qemu-mipsel-static", "-L", str(tgt_dir), str(mars_bin), "-q", str(bad_mars), str(bad_ppm)],
            capture_output=True,
        )
        assert rm_bad.returncode > 0, f"mars-detect crashed or accepted malformed .mars/PPM (rc={rm_bad.returncode})"

        cfm = run_mips(
            fl_bin, "udcp-ctrl", "--device-class", "lightbulb", "--platform", "wyze-bulbcam-t41nq",
            "--bulbctl-bin", "/nonexistent", "--motors-bin", "/nonexistent",
            "--ctrl-json", '{"type":"device_ctrl","req_id":"q2","from":"o1","scope":"owner","action":"factory_reset","params":{"confirm":"NO"}}'
        )
        assert cfm["ok"] is False and cfm["error"] == "confirm_required", cfm

        # Live MIPS32le QEMU verification of patched /var/www/onvif/onvif.cgi:
        # 1) auth_required=true rejects unauthenticated GetProfiles & wrong password
        # 2) WS-Security PasswordText with custom server.username/password returns Profile_0 & Profile_1
        # 3) HTTP Basic Auth returns GetStreamUri rtsp://127.0.0.1:554/ch0
        # 4) auth_required=false allows anonymous GetProfiles
        onvif_bin = tgt_dir / "var/www/onvif/onvif.cgi"
        onvif_cwd = tgt_dir / "var/www/onvif"
        base_ov = json.loads((tgt_dir / "etc/onvif.json").read_text(encoding="utf-8"))
        base_ov["server"]["ifs"] = "lo"
        base_ov["server"]["auth_required"] = True
        base_ov["server"]["username"] = "onviftester"
        base_ov["server"]["password"] = "SecretOnvif99"
        ov_cfg_auth = mock / "onvif_auth.json"
        ov_cfg_auth.write_text(json.dumps(base_ov), encoding="utf-8")

        def run_onvif_mips(cfg_path: Path, service_name: str, soap_xml: str, basic_hdr: str | None = None, no_sys: bool = False) -> str:
            payload = soap_xml.encode("utf-8")
            oenv = dict(os.environ)
            oenv.update({
                "REQUEST_METHOD": "POST",
                "CONTENT_LENGTH": str(len(payload)),
                "CONTENT_TYPE": "application/soap+xml; charset=utf-8",
                "SCRIPT_NAME": f"/onvif/{service_name}",
            })
            if no_sys:
                oenv["WYZE_ONVIF_NO_SYS"] = "1"
            else:
                oenv.pop("WYZE_ONVIF_NO_SYS", None)
            if basic_hdr:
                oenv["HTTP_AUTHORIZATION"] = basic_hdr
            else:
                oenv.pop("HTTP_AUTHORIZATION", None)
            r = subprocess.run(
                ["qemu-mipsel-static", "-L", str(tgt_dir), "-0", f"/var/www/onvif/{service_name}", str(onvif_bin), "-c", str(cfg_path)],
                input=payload,
                cwd=str(onvif_cwd),
                env=oenv,
                capture_output=True,
                check=True,
            )
            return r.stdout.decode("utf-8", errors="replace")

        soap_get_profiles_anon = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:trt="http://www.onvif.org/ver10/media/wsdl">'
            '<s:Body><trt:GetProfiles/></s:Body></s:Envelope>'
        )
        soap_get_profiles_text = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:trt="http://www.onvif.org/ver10/media/wsdl">'
            '<s:Header><wsse:Security xmlns:wsse="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
            '<wsse:UsernameToken><wsse:Username>onviftester</wsse:Username>'
            '<wsse:Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordText">SecretOnvif99</wsse:Password>'
            '</wsse:UsernameToken></wsse:Security></s:Header>'
            '<s:Body><trt:GetProfiles/></s:Body></s:Envelope>'
        )
        soap_get_profiles_bad = soap_get_profiles_text.replace("SecretOnvif99", "WrongPassword")
        soap_get_stream = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:trt="http://www.onvif.org/ver10/media/wsdl" xmlns:tt="http://www.onvif.org/ver10/schema">'
            '<s:Body><trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream>'
            '<tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup>'
            '<trt:ProfileToken>Profile_0</trt:ProfileToken></trt:GetStreamUri></s:Body></s:Envelope>'
        )

        out_anon_deny = run_onvif_mips(ov_cfg_auth, "media_service", soap_get_profiles_anon)
        assert ("NotAuthorized" in out_anon_deny or "401" in out_anon_deny) and 'WWW-Authenticate: Basic realm="ONVIF"' in out_anon_deny, out_anon_deny
        out_bad_deny = run_onvif_mips(ov_cfg_auth, "media_service", soap_get_profiles_bad)
        assert ("NotAuthorized" in out_bad_deny or "401" in out_bad_deny) and 'WWW-Authenticate: Basic realm="ONVIF"' in out_bad_deny, out_bad_deny
        out_text_ok = run_onvif_mips(ov_cfg_auth, "media_service", soap_get_profiles_text)
        assert "Profile_0" in out_text_ok and "Profile_1" in out_text_ok and "Fault" not in out_text_ok, out_text_ok
        basic_ok = "Basic " + base64.b64encode(b"onviftester:SecretOnvif99").decode("ascii")
        out_basic_ok = run_onvif_mips(ov_cfg_auth, "media_service", soap_get_stream, basic_hdr=basic_ok)
        assert re.search(r"<tt:Uri>rtsp://[0-9.]+:554/ch0</tt:Uri>", out_basic_ok) and "rtsp://127.0.0.1" not in out_basic_ok and "Fault" not in out_basic_ok, out_basic_ok

        base_ov["server"]["auth_required"] = False
        ov_cfg_open = mock / "onvif_open.json"
        ov_cfg_open.write_text(json.dumps(base_ov), encoding="utf-8")
        out_open_ok = run_onvif_mips(ov_cfg_open, "media_service", soap_get_profiles_anon)
        assert "Profile_0" in out_open_ok and "Fault" not in out_open_ok, out_open_ok

        # 5) Exact Linksys E8350 NVR (cctv_nvr.uc) adoption flow:
        #    Verify open-LAN GetCapabilities/GetProfiles/GetStreamUri NEVER return 127.0.0.1,
        #    then verify build_wsse_header() default-xmlns PasswordDigest -> GetCapabilities -> GetProfiles ->
        #    GetStreamUri (ch0 + ch1) -> SetNTP (10.10.20.1 + injection block) -> SetSystemDateAndTime (NTP + UTCDateTime)
        soap_caps_anon = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
            '<s:Body><tds:GetCapabilities><tds:Category>Media</tds:Category></tds:GetCapabilities></s:Body></s:Envelope>'
        )
        out_caps_open = run_onvif_mips(ov_cfg_open, "device_service", soap_caps_anon)
        assert re.search(r"<[a-zA-Z0-9_-]*:?XAddr[^>]*>http://[0-9.]+/onvif/media_service</", out_caps_open) and "http://127.0.0.1" not in out_caps_open, out_caps_open
        def nvr_wsse_envelope(user: str, pw: str, body_xml: str) -> str:
            nonce_raw = b"0123456789abcdef"
            created = "2026-12-12T18:30:00Z"
            nonce_b64 = base64.b64encode(nonce_raw).decode("ascii")
            digest_b64 = base64.b64encode(hashlib.sha1(nonce_raw + created.encode("ascii") + pw.encode("utf-8")).digest()).decode("ascii")
            return (
                '<?xml version="1.0" encoding="utf-8"?>'
                '<s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope" '
                'xmlns:tds="http://www.onvif.org/ver10/device/wsdl" '
                'xmlns:trt="http://www.onvif.org/ver10/media/wsdl" '
                'xmlns:tt="http://www.onvif.org/ver10/schema">'
                '<s:Header><Security s:mustUnderstand="1" xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-secext-1.0.xsd">'
                f'<UsernameToken><Username>{user}</Username>'
                f'<Password Type="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-username-token-profile-1.0#PasswordDigest">{digest_b64}</Password>'
                f'<Nonce EncodingType="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-soap-message-security-1.0#Base64Binary">{nonce_b64}</Nonce>'
                f'<Created xmlns="http://docs.oasis-open.org/wss/2004/01/oasis-200401-wss-wssecurity-utility-1.0.xsd">{created}</Created>'
                '</UsernameToken></Security></s:Header>'
                f'<s:Body>{body_xml}</s:Body></s:Envelope>'
            )

        out_caps = run_onvif_mips(ov_cfg_auth, "device_service", nvr_wsse_envelope("onviftester", "SecretOnvif99", "<tds:GetCapabilities><tds:Category>Media</tds:Category></tds:GetCapabilities>"))
        assert re.search(r"<[a-zA-Z0-9_-]*:?Media[^>]*>.*?<[a-zA-Z0-9_-]*:?XAddr[^>]*>http://[0-9.]+/onvif/media_service</", out_caps, re.S) and "http://127.0.0.1" not in out_caps, out_caps
        out_profs = run_onvif_mips(ov_cfg_auth, "media_service", nvr_wsse_envelope("onviftester", "SecretOnvif99", "<trt:GetProfiles/>"))
        toks = re.findall(r'<[a-zA-Z0-9_-]*:?Profiles[^>]*token="([^"]+)"', out_profs)
        assert toks == ["Profile_0", "Profile_1"], (toks, out_profs)
        for tok, exp_ch in (("Profile_0", "ch0"), ("Profile_1", "ch1")):
            out_uri = run_onvif_mips(
                ov_cfg_auth, "media_service",
                nvr_wsse_envelope("onviftester", "SecretOnvif99",
                    f"<trt:GetStreamUri><trt:StreamSetup><tt:Stream>RTP-Unicast</tt:Stream><tt:Transport><tt:Protocol>RTSP</tt:Protocol></tt:Transport></trt:StreamSetup><trt:ProfileToken>{tok}</trt:ProfileToken></trt:GetStreamUri>"),
            )
            assert re.search(rf"<[a-zA-Z0-9_-]*:?Uri[^>]*>rtsp://[0-9.]+:554/{exp_ch}</", out_uri) and "rtsp://127.0.0.1" not in out_uri, (tok, out_uri)
        out_ntp = run_onvif_mips(
            ov_cfg_auth, "device_service",
            nvr_wsse_envelope("onviftester", "SecretOnvif99",
                "<tds:SetNTP><tds:FromDHCP>false</tds:FromDHCP><tds:NTPManual><tt:Type>IPv4</tt:Type><tt:IPv4Address>10.10.20.1</tt:IPv4Address></tds:NTPManual></tds:SetNTP>"),
            no_sys=True,
        )
        assert "SetNTPResponse" in out_ntp and "Fault" not in out_ntp, out_ntp
        # C1 regression: 512-byte oversized Authorization: Basic header must NEVER crash or OOB-write stack
        out_oob = run_onvif_mips(ov_cfg_auth, "media_service", soap_get_stream, basic_hdr="Basic " + ("A" * 512))
        assert "NotAuthorized" in out_oob or "401" in out_oob or "Fault" in out_oob, out_oob

        # H3 regression: 128-char DNS hostname in SetNTP must NOT truncate or fault
        long_host = ("a" * 60) + "." + ("b" * 60) + ".local"  # 127 chars
        out_ntp_long = run_onvif_mips(
            ov_cfg_auth, "device_service",
            nvr_wsse_envelope("onviftester", "SecretOnvif99",
                f"<tds:SetNTP><tds:FromDHCP>false</tds:FromDHCP><tds:NTPManual><tt:Type>DNS</tt:Type><tt:DNSname>{long_host}</tt:DNSname></tds:NTPManual></tds:SetNTP>"),
            no_sys=True,
        )
        assert "SetNTPResponse" in out_ntp_long and "Fault" not in out_ntp_long, out_ntp_long

        out_ntp_bad = run_onvif_mips(
            ov_cfg_auth, "device_service",
            nvr_wsse_envelope("onviftester", "SecretOnvif99",
                "<tds:SetNTP><tds:FromDHCP>false</tds:FromDHCP><tds:NTPManual><tt:Type>IPv4</tt:Type><tt:IPv4Address>10.10.20.1;id</tt:IPv4Address></tds:NTPManual></tds:SetNTP>"),
            no_sys=True,
        )
        assert "Fault" in out_ntp_bad and "InvalidIPv4Address" in out_ntp_bad, out_ntp_bad
        out_dt = run_onvif_mips(
            ov_cfg_auth, "device_service",
            nvr_wsse_envelope("onviftester", "SecretOnvif99",
                "<tds:SetSystemDateAndTime><tds:DateTimeType>NTP</tds:DateTimeType><tds:DaylightSavings>false</tds:DaylightSavings>"
                "<tds:TimeZone><tt:TZ>UTC0</tt:TZ></tds:TimeZone>"
                "<tds:UTCDateTime><tt:Time><tt:Hour>18</tt:Hour><tt:Minute>30</tt:Minute><tt:Second>0</tt:Second></tt:Time>"
                "<tt:Date><tt:Year>2026</tt:Year><tt:Month>12</tt:Month><tt:Day>12</tt:Day></tt:Date></tds:UTCDateTime></tds:SetSystemDateAndTime>"),
            no_sys=True,
        )
        assert "SetSystemDateAndTimeResponse" in out_dt and "Fault" not in out_dt, out_dt

        # Zero-PII check across serialized MIPS outputs
        wire = json.dumps([st, caps, deny, cfm])
        assert not re.search(r"\b([0-9a-f]{2}[:\-]){5}[0-9a-f]{2}\b", wire, re.I), "MAC address leaked in wire JSON!"
        for pii in ("192.168.", "10.0.", "wyzecam.com"):
            assert pii not in wire.lower(), f"PII/leak '{pii}' found in wire JSON!"

    print("  [Gate 7 PASS] Cross-compiled MIPS32le QEMU execution (wyze-bulb-ctl + thingino-fusslink UDCP v1 + Linksys E8350 NVR ONVIF WSSE/GetCapabilities/GetProfiles/GetStreamUri/SetNTP/SetSystemDateAndTime) & zero-PII verified!")
    print("=== ALL 7 VERIFICATION GATES PASSED (0 ERRORS) ===")


if __name__ == "__main__":
    main()
