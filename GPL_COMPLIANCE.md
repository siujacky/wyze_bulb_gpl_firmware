# GPL & Open-Source License Compliance (`wyze-bulbcam-gpl`)

`wyze-bulbcam-gpl` is built from open-source **Thingino Firmware** (`themactep/thingino-firmware`, `ciao` branch) with the open-source **`Lu-Fi/open-tx-isp`** ISP kernel driver and **`Lu-Fi/openimp`** media runtime. It contains **zero proprietary Wyze userland binaries**, **zero closed-source Ingenic ISP/IMP vendor binaries**, zero Wyze/TUTK cloud SDKs, zero Secure Boot bypass tools, and zero external CDN web dependencies.

## Software Bill of Materials (SBOM)

| Component | License | Origin / Build Method |
|---|---|---|
| **Linux Kernel (`4.4.94` Ingenic T41)** | GPL-2.0-only | Built from Thingino Ingenic XBurst2 kernel source (`t41.generic.config` + `wyze_bulbcam_t41nq_gc3003a_atbm6062s.dtsi` + `patches/linux-4.4.94-t41/0003-usb-phy-ingenic-inno-unmask-clocks-on-reinit.patch`; peripheral-only DWC2 + ConfigFS composite `usb_f_acm` `/dev/ttyGS0` + `usb_f_mass_storage`) |
| **U-Boot (`2027.01-rc3` Thingino custom fork, T41NQ SFC0 NOR)** | GPL-2.0-or-later | Built from Thingino `thingino-uboot` (`isvp_t41nq_sfcnor`, `CONFIG_SPI_FLASH_ZBIT=y`, 320 KiB boot / `0x50000` env), standard unsigned GPL build |
| **`open-tx-isp` (`tx-isp-t41.ko`, pinned `d5c20f833`)** | GPL-3.0 | Built from `Lu-Fi/open-tx-isp` (`BR2_PACKAGE_THINGINO_ISP_OPEN=y`) — clean-room open-source Ingenic T41 ISP kernel driver (zero proprietary kernel taint; `TAINT=4096` out-of-tree GPL only) |
| **`openimp` (`libimp.so`, pinned `71b8052c4`)** | MIT | Built from `Lu-Fi/openimp` + `patches/openimp/0001-t41-split-annexb-nals-into-packs.patch` — open-source Ingenic T41 AVPU/VPU1/OSD/Audio userspace library (`~473 KB` vs `1,534 KB` vendor) |
| **`ingenic-system-libs-neo` & `libaudioprocess-neo`** | MIT | Open-source replacement `libsysutils.so`, `libalog.so`, and `libaudioProcess.so` via Thingino `BR2_PACKAGE_THINGINO_ISP_OPEN=y` |
| **BusyBox** | GPL-2.0-only | Built from source via Thingino Buildroot |
| **uClibc-ng** | LGPL-2.1-or-later | Built from source via Thingino Buildroot external GCC 16 toolchain |
| **AltoBeam `atbm6062s.ko` Wi-Fi Driver** | GPL-2.0 | Built from `gtxaspec/atbm-wifi` (`atbm-606x`) + `patches/wifi-atbm6062s/` (7-entry SDIO IDs, Cronus 24 MHz DPLL, BLE SRAM download, power-save disabled, bounded 3× retry, BLE-Comb FW, `wifi_bt_comb=1`) |
| **GalaxyCore `gc3003a` Sensor Driver (`sensor_gc3003a_t41.ko`)** | GPL-2.0 | Built from Thingino `ingenic-sdk` (`-DSENSOR_PROC_OWNED_BY_ISP`) + `patches/ingenic-sdk/0004-sensor-t41-gc3003a-pa18-reset-and-valid-gpio-guard.patch` |
| **Ingenic PWM (`ingenic-pwm`)** | GPL-2.0 / MIT | Built from `gtxaspec/ingenic-pwm` + T41 pinmux patch |
| **wpa_supplicant / hostapd (`2.12`) / Dropbear SSH** | BSD-3-Clause / MIT | Built from source via Thingino Buildroot (`BR2_PACKAGE_HOSTAPD=y`, `nl80211`) |
| **mbedTLS (`3.6.x`)** | Apache-2.0 / GPL-2.0 | Built from source via Thingino Buildroot (used by `uhttpd` HTTPS & `thingino-fusslink`) |
| **`thingino-uhttpd`** | ISC | Built from OpenWrt `uhttpd` source + `patches/thingino-uhttpd/0010-proc-pass-x-cctv-request-to-cgi.patch` |
| **Prudynt-T Streamer, `thingino-daynightd` & `thingino-onvif`** | MIT / GPL-2.0 | Built from `themactep/prudynt-t` (+ `patches/prudynt-t/0015-fmp4-wallclock-video-pts.patch`), `thingino-daynightd` (+ `patches/thingino-daynightd/patch_daynightd_t41.py`), and `themactep/thingino-onvif`; links open-source `libimp.so` (`openimp`) |
| **`thingino-nna-ai` (`mars-detect`, `wyze-ai-ctl`, `S96wyze-ai`)** | GPL-3.0-or-later / MIT | Clean open-source Mars T41 NNA/MXUv3 inference runtime (native `/dev/soc-nna` `mmap()` on WB_WA cached `nmem` + ORAM, 7.0× faster dual-core MXUv3 8-pixel tiled Conv2D + `VPR_MAXSW` ReLU, Q16 integer resize, adaptive live-viewer ~3 FPS tracking, event snapshots/clips & optional LAN webhook; `packages/thingino-nna-ai/`) |
| **`wyze-bulb-ctl`, `wyze-wifi-apply`, `ssh-ctl`, `console-auth`, `usb-sdcard`, `usb-recv`, `wyze-app-flash` (`package/thingino-bulbctl`)** | MIT | Clean-room C99 zero-shell hardware controller, Wi-Fi STA/Portal & IPv4 manager, Dropbear SSH & console auth controllers, ConfigFS composite gadget, microSD/RAM-drive CLI, USB serial receiver, and bootloader-safe updater |
| **`thingino-fusslink` + `cctv_udcp.c`** | MIT | Thingino FussLink with `UDCP v1` C99 SDK (`packages/thingino-fusslink/`, air-gapped `enabled=false` default) |
| **`thingino-apple-webui`** | MIT | Zero-CDN Apple HIG SPA (`index.html`, `setup.html`, `docs.html`, `openapi.json`), 33-route `/api/*` CGI router (including ultra-fast `/api/ai/live`), and `cctv-factory-reset` |

## Removed Stock Proprietary Vendor Components (100% Excluded)
Verified absent by `tools/verify_wyze_bulbcam_fw.py` Gates 3, 4, and 6b:
- Closed-source Ingenic vendor `tx-isp-t41.ko` (`license=Proprietary`), closed-source vendor `libimp.so` (`1.53 MB`), `libsysutils.so`, `libalog.so`, and `libaudioProcess.so`
- `iCamera` (Wyze camera daemon + TUTK/Kalay P2P SDK + KVS)
- `sinker` & `sinker_checkCloud.sh` (cloud-controlled unsigned root process runner)
- `assis` (MD5-only OTA shell runner & diagnostic log packager)
- `iotclient`, `dumpload`, `ucoredmp`, `things_board_check`, `factorycheck`
- `libwyzefdk.so`, `libwyzeUtils.so`, `libwyzeUtilsPlatform.so`
- Hardcoded Google/Quad9/Cloudflare/OpenDNS resolvers (`8.8.8.8`, `8.8.4.4`, `9.9.9.9`, `1.1.1.1`, `208.67.222.123`, `208.67.220.123`) in `dnsmasq` and `/etc/default/resolv.conf`
- All `wyzecam.com`, `iotcplatform.com`, `kalayservice.com`, and `kalay.net.cn` cloud hooks

## Redistribution & GPL §3 Notice
All newly authored files in this repository (`wyze-bulb-ctl`, `thingino-apple-webui`, `build_apple_webui.py`, `cctv_udcp.c` integration, tests, and build scripts) are licensed under MIT, and `thingino-nna-ai` is licensed under GPL-3.0-or-later / MIT. The compiled Linux kernel, U-Boot bootloader, BusyBox, `open-tx-isp` (`tx-isp-t41.ko`), and GPL kernel modules (`atbm6062s.ko`, `sensor_gc3003a_t41.ko`, etc.) are distributed under their respective GPL licenses; full corresponding source code, patches, and Buildroot configuration are provided by the Thingino git worktree (`themactep/thingino-firmware`, `ciao` branch) together with the board, patch, and package overlays in this repository.
