# `wyze-bulbcam-gpl` — 100% Open-Source Thingino Firmware for Wyze Bulb Cam (Ingenic T41NQ)

Reproducible, 100% open-source (GPL-2.0 / GPL-3.0 / MIT) firmware built on **[Thingino Firmware](https://github.com/themactep/thingino-firmware)** (`ciao` branch) with the open-source **[`Lu-Fi/open-tx-isp`](https://github.com/Lu-Fi/open-tx-isp)** ISP kernel driver and **[`Lu-Fi/openimp`](https://github.com/Lu-Fi/openimp)** media runtime for the **Wyze Bulb Cam** (**Ingenic `T41NQ`** dual-core XBurst2 MIPS32le with 512-bit MXUv3 & NNA, 128 MiB DRAM, 16 MiB SPI NOR `ZB25VQ128`, **GalaxyCore `GC3003A`** 3MP sensor on `i2c0@0x37`, **AltoBeam `ATBM6062S`** Wi-Fi 6 / BLE on `msc1`, E26 white LED bulb PWM dimmer, two-way audio, and microSD).

Implements the **Unified Device Control Protocol v1 (`UDCP v1`)** (air-gapped/disabled by default) and replaces the default Thingino Bootstrap pages with a **zero-CDN Apple Human Interface Guidelines (Apple HIG) Web UI**.

> Pre-built firmware images (`thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s.bin`, `rootfs.squashfs`, `uImage`, and `SHA256SUMS`) are published under **[GitHub Releases](https://github.com/siujacky/wyze_bulb_gpl_firmware/releases)**.

## Documentation Index

| Document | Contents |
|---|---|
| **[Engineering Handover (`docs/HANDOVER.md`)](docs/HANDOVER.md)** | Hardware profile, verified GPIO/PWM pinout, RAM & 16 MiB SPI NOR map, architecture diagram, build/test/flash/release runbook, and roadmap |
| **[Lessons Learned (`docs/LESSONS_LEARNED.md`)](docs/LESSONS_LEARNED.md)** | Hardware bring-up & debugging playbook: Zbit flash, ATBM6062S 1.8 V SDIO, GC3003A IR-cut, OpenIMP NAL pack splitting, 7.0× MXUv3 NNA, and real-time UI boxes |
| **[GPL & License Compliance (`GPL_COMPLIANCE.md`)](GPL_COMPLIANCE.md)** | Complete SBOM, open-source component licenses, removed proprietary vendor binaries, and GPL §3 notice |
| **[Upstream PR Patches (`patches/upstream_pr/UPSTREAM_PATCHES.md`)](patches/upstream_pr/UPSTREAM_PATCHES.md)** | Clean upstream patches for `Lu-Fi/openimp` (`next`) and `Lu-Fi/open-tx-isp` |

---

## Hardware Secure Boot Notice

> **Clean Unsigned GPL Build (No Secure Boot Bypass):** This project builds a **100% clean, standard unsigned GPL Thingino image** and intentionally excludes any Secure Boot bypass tooling. Retail Wyze Bulb Cam units inspected on bench have blank DDR/SCBOOT eFuses (`00000000 00000000`) and boot unsigned Zbit `ZB25VQ128`-aware U-Boot + Linux freely; eFuse-locked units require OEM signing.

---

## Key Capabilities & Live-Verified Benchmarks

- **100% Open ISP & Media Stack (Zero Proprietary Kernel Taint):**
  - Replaces closed-source Ingenic vendor `tx-isp-t41.ko` and `libimp.so` (`1.53 MB`) with GPLv3 **`Lu-Fi/open-tx-isp`** (`d5c20f833`, T41 MXUv3 local TMO `#1268`, HV flip LSC `#1323`, IVDC ISR guard `#1318`, `awb_dim=1`, zero-prealloc `t41_rawinject`) and MIT **`Lu-Fi/openimp`** (`71b8052c4`, push-model encoder + VPU1 hardware JPEG over IVDC + our T41 Annex-B NAL pack-splitting patch for stock IMP ABI compatibility with `prudynt-t`).
  - Kernel runs with **`TAINT=4096`** (out-of-tree GPL modules only — **zero proprietary taint bit `0x1`**), **`71.4 MiB` free RAM**, `rmem` peak `19.0 / 20.0 MiB`, and **`0` `dmesg` errors**.
- **Zero Proprietary Wyze Userland Code:** Eliminates `iCamera`, `sinker`, `assis`, `iotclient`, `dumpload`, `libwyzefdk.so`, TUTK/Kalay SDK, hardcoded external DNS (`/etc/default/resolv.conf` emptied by default to use router DHCP DNS), and every Wyze/AWS/TUTK cloud endpoint.
- **7.0× Faster On-Device Dual-Core MXUv3 T41 NNA AI & Real-Time Bounding Boxes (`packages/thingino-nna-ai`):**
  - Runs the open-source Mars neural network runtime locally on the T41NQ Neural Network Accelerator (`8 MiB` WB_WA cached `nmem` + `384 KiB` ORAM + **dual-core 512-bit MXUv3 SIMD** with 8-pixel weight-stationary VPR accumulation and pipelined `VPR_MAXSW` ReLU) — zero cloud required.
  - **Live T41NQ benchmark (`tinydet.mars`, 179M FP32 MACs, `0.000` numerical diff):** Conv2D `762.25 ms` → **`108.48 ms`** (**7.0× faster**, `3.30 GFLOP/s` FP32), ReLU `10.89 ms` → **`4.24 ms`**, total inference **`116.3 ms`** (`Detect Now` end-to-end `275 ms`).
  - **Real-time Web UI bounding-box overlay:** Ultra-fast `GET /api/ai/live` (`~45 ms` RTT) automatically boosts the feeder to **~2–3 FPS live tracking** while `#live` is open (auto-throttling back to quiet `AI_INTERVAL` when closed), renders pixel-aligned `1600×900` `ResizeObserver` SVG boxes with a stagebar **AI Box** toggle, and supports **Auto Floodlight on Person**, rolling **AI Event Snapshots** (microSD or RAM ring), optional **10 s microSD MP4 Clips**, and an optional **Alert Webhook** (air-gapped blank by default).
- **Smooth Hardware H.264 / H.265 Live Preview, Configurable RTSP & ONVIF, Two-Way Talk & IR-Cut Day/Night:**
  - Dual-stream hardware AVPU encoding (`ch0` 1080p/720p/3MP + `ch1` 360p) + VPU1 hardware JPEG snapshots (`stream2` 1080p & `stream3` 360p, `/api/snapshot.jpg`, `/api/snapshot`, `/snapshot.jpg`), wall-clock-locked fMP4 (`/api/stream.mp4`) verified at **`0` stalls** during 20 s SD + 15 s HD simultaneous soak with live AI active, **configurable RTSP** (`/api/rtsp`: auth toggle, Digest / Digest+Basic / Basic mode, custom username/password, port, `ch0`/`ch1` paths), **configurable ONVIF** (`/api/onvif`: enable/disable, WS-Discovery with CamLAN `224.0.0.0/4` multicast route, Events/Notify, Media2 H.265, `SetNTP` + NTP-mode `SetSystemDateAndTime` clock sync, auth toggle, WS-Security `PasswordDigest` + `PasswordText` + HTTP Basic, shared or independent ONVIF credentials, full **Linksys E8350 NVR** pairing compatibility), and live codec/resolution/bitrate/ISP IQ controls (`/api/stream/config`).
  - **Two-Way Speaking (`/api/talk`):** Browser Web Audio API mic → 16 kHz mono s16le PCM → camera speaker PA (`GPIO 63`), with automatic playback ducking.
  - **True-Color GC3003A Day/Night (`daynightd` + `ircut`):** Native T41 `/proc/jz/isp/isp-m0` telemetry parser (`EVLog2`, `AWBColorTemperature`), corrected `[49, 50]` IR-cut H-bridge polarity with `100 ms` solenoid pulse, and automatic Day/Night switching.
- **Verified Wyze Bulb Cam Hardware Pinout (`wyze-bulb-ctl` + `.dtsi`):**
  - **E26 White Floodlight Bulb (ON at 100% by default on boot):** Disassembly-verified stock T41 hardware **`PWM7` (`PB16` / GPIO `48`, `FUNC2`, `1 kHz`, no separate enable GPIO)** via built-in `CONFIG_PWM_INGENIC` + `PWMLVL` full-duty fix (configurable `pwm` / `gpio` / `ttyS2` backend in `/etc/thingino.json`; turns ON within ~2 s of wall-switch power-on via `S08wyze-hw-io`).
  - **IR 850 nm LED & IR-Cut:** GPIO 81 (`PC17`) + coils GPIO 49 (`PB17`, DAY) & GPIO 50 (`PB18`, NIGHT).
  - **Status LEDs (`gpio-leds`):** `led_b` (`PB6` / GPIO 38) and `led_r` (`PB7` / GPIO 39).
  - **Speaker PA / Deterrent Siren:** GPIO 63 (`PB31`), bounded 1–60 s alarm tone.
  - **Wi-Fi 6 / BLE (`msc1`), Indefinite Setup AP (`hostapd`), Composite USB (`ttyGS0` + SD/RAM Drive) & Bootloader-Safe OTA:** ATBM6062S (`0x13070000`, Port C 1.8V `PAGPDCRS=0x8`, 7-entry SDIO IDs, BLE-Comb FW, `wifi_bt_comb=1`, power-save disabled); ConfigFS USB composite gadget (`S06usb-gadget`) exposing both Virtual COM (`/dev/ttyGS0`) and removable MicroSD / 20 MiB virtual RAM storage simultaneously; direct USB file push (`tools/usb_send.py` + `usb-recv`) and bootloader-safe updater (`wyze-app-flash`, never touches `mtd0`/`mtd1`/`mtd2`).
- **Zero-CDN Apple HIG Web UI & OpenAPI 3.0.3 (`packages/thingino-apple-webui`):**
  - Unified light/dark Apple HIG SPA (`index.html`), captive first-boot wizard (`setup.html`), interactive OpenAPI 3.0.3 explorer (`docs.html`), and `openapi.json` (**37 REST endpoints** under `/api/*`, configurable Admin username + password protecting Web UI, REST API, SSH, Fuss-Cam Cloud, and optionally syncing RTSP/ONVIF via HTTP Basic Auth with one-click Remove Password, strict HTTP `405` method enforcement & `X-CCTV-Request: 1` CSRF protection on all `POST`/`DELETE` calls, HTTP `403` password-first gate on `/api/fusscam*`, password-or-SSH-key gate on Dropbear SSH, stripped legacy `/var/www/x/` Thingino CGI surface reclaiming `116 KiB` free on pinned `6,784 KiB` `mtd4`, air-gapped `fusslink.enabled=false` default, reverse-proxy compatible behind NVR `/proxy/<mac>/`).
  - Serves over HTTP `:80` and mbedTLS HTTPS `:443` via `thingino-uhttpd`.

---

## Repository Layout

```text
wyze_bulb_gpl_firmware/
├── board/wyze_bulbcam_t41nq_gc3003a_atbm6062s/  # Thingino defconfig (ISP_OPEN=y), .dtsi, thingino.json, prudynt.json, uenv.txt
├── docs/
│   ├── HANDOVER.md                              # Complete engineering handover, pinout, memory/MTD map & release runbook
│   └── LESSONS_LEARNED.md                       # Hardware bring-up, OpenIMP, 7x MXUv3 NNA & real-time Web UI lessons learned
├── patches/
│   ├── openimp/                                 # MIT OpenIMP T40/T41 Annex-B NAL pack-splitting patch (stock IMP ABI)
│   ├── upstream_pr/                             # Upstream-ready PR patches & notes for Lu-Fi/openimp & Lu-Fi/open-tx-isp
│   ├── prudynt-t/                               # GPL-3.0 wall-clock fMP4 video PTS patch
│   ├── thingino-daynightd/                      # GPL-2.0 T41 isp-m0 parser + 100 ms ircut pulse patcher
│   ├── thingino-uhttpd/                         # ISC X-CCTV-Request CGI header forwarding patch
│   ├── thingino-onvif/                          # MIT ONVIF PasswordText/Basic auth, auth_required, custom creds, disable toggle & SetNTP/clock sync
│   ├── wifi-atbm6062s/                          # GPL-2.0 ATBM6062S 7-ID, Cronus 24MHz/BLE-SRAM, power-save-off patches
│   ├── ingenic-sdk/                             # GPL-3.0 GC3003A PA18 reset & invalid-GPIO guard patch
│   └── linux-4.4.94-t41/                        # GPL-2.0 T41 INNO USB PHY re-init & T41 PWM7 full-duty PWMLVL patches
├── packages/
│   ├── thingino-nna-ai/                         # GPL-3.0/MIT dual-core MXUv3 Mars NNA runtime, mars-detect, wyze-ai-ctl, events/webhooks
│   ├── thingino-bulbctl/                        # MIT C99 zero-shell bulb/IR/LED/siren CLI, USB gadget, usb-sdcard, wyze-app-flash
│   ├── thingino-fusslink/                       # MIT Thingino FussLink + UDCP v1 C99 SDK
│   └── thingino-apple-webui/                    # MIT zero-CDN Apple HIG SPA, 37-route /api/* CGI router, portal.cgi
├── web/
│   ├── build_apple_webui.py                     # Zero-CDN Apple HIG generator + Node JS syntax validator
│   └── index.html, setup.html, docs.html, openapi.json
├── tests/test_apple_ui_api_e2e.py               # 37-route HTTP/CGI + Basic Auth + RTSP/ONVIF + live AI/webhook + Stream/ISP + Wi-Fi/USB/OTA E2E suite
├── tools/
│   ├── verify_wyze_bulbcam_fw.py                # 7-gate GPL, OpenISP/OpenIMP, privacy, DNS, ELF, in-image DTB/module & QEMU verifier
│   └── usb_send.py                              # Host-side USB COM (ttyGS0) file push & bootloader-safe mtd4 flasher
├── build_wyze_bulbcam_fw.sh                     # End-to-end Thingino Buildroot build + 7-gate verification driver
├── GPL_COMPLIANCE.md                            # Complete SBOM & GPLv2/GPLv3/MIT compliance manifest
└── LICENSE
```

---

## Reproducible Build & Verification

Clone Thingino (`ciao` branch) into `~/wyze-bulbcam-thingino` (or set `THINGINO_WORKTREE=/path/to/thingino`), then run the build & 7-gate verification script on Linux / WSL (`Ubuntu-24.04`):

```bash
bash ./build_wyze_bulbcam_fw.sh
```

Run the 37-route API + Basic Auth + RTSP/ONVIF E2E suite:

```bash
python3 ./tests/test_apple_ui_api_e2e.py
```

Flash `rootfs.squashfs` over USB COM (`ttyGS0`) without touching the bootloader (`mtd0`/`mtd1`/`mtd2`):

```bash
python3 ./tools/usb_send.py <COM_PORT> ./release/rootfs.squashfs /tmp/rootfs.squashfs --flash-app
```

For first-time full 16 MiB SPI NOR flashing (BootROM DFU / `cloner` / T48 / microSD `autoupdate-full.bin`), use `./release/thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s-bootfix.bin` (auto-generated by `build_wyze_bulbcam_fw.sh` with the proven `build5` `mtd0` bootloader + CRC-valid `6784k(rootfs)` `mtd1` env — zero manual U-Boot `setenv` required).

---

## On-Device CLI Utilities

```sh
wyze-ai-ctl status | detect | events | clear-events | test-webhook  # T41 NNA AI runtime, event snapshots & webhook control
wyze-bulb-ctl status | floodlight on|off | brightness 1-100 | ir auto|on|off | siren on|off
wyze-wifi-apply status | scan | connect "<SSID>" "<PASS>"           # Wi-Fi STA/Portal & IPv4 manager
ssh-ctl status | on | off                                           # Dropbear SSH control (off at boot until password set)
console-auth status | on | off                                      # Toggle login prompt on UART & USB consoles
usb-sdcard status | mode off|manual|auto_rw|auto_ro | export rw|ro | ramdisk 20 | mount | flash [image|auto]
wyze-app-flash status | verify <img_path> | flash <img_path>        # Bootloader-safe mtd3/mtd4 updater (protects mtd0/mtd1/mtd2)
```
