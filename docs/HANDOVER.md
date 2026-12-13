# Engineering Handover Guide — `wyze-bulbcam-gpl`

This document is the complete operational and engineering handover for **`wyze-bulbcam-gpl`** (`v1.0.0`, published at `https://github.com/siujacky/wyze_bulb_gpl_firmware`). Any embedded Linux engineer taking over this repository can use this guide to understand the hardware, safely flash/recover boards, rebuild from source, run automated and live tests, and ship new releases.

---

## 1. Target Hardware Profile (Wyze Bulb Cam)

| Subsystem | Verified Component / Specification |
|---|---|
| **SoC** | Ingenic **T41NQ** (Dual-Core XBurst2 MIPS32le @ ~1.1 GHz, 32 KiB L1I + 32 KiB L1D per core, 128 KiB L2 + 384 KiB NNA ORAM, 512-bit **MXUv3** SIMD per core, hardware AVPU H.264/H.265 + VPU1 JPEG + ISP) |
| **DRAM** | **128 MiB** (`mem=100M@0x0 rmem=20M@0x6400000 nmem=8M@0x7800000`) |
| **SPI NOR Flash** | **16 MiB Zbit `ZB25VQ128`** (JEDEC ID `0x5e4018`, 4 KiB/32 KiB erase blocks) on `sfc0` (`0x13440000`) |
| **Image Sensor** | **GalaxyCore `GC3003A`** (3MP native `2304×1296`, MIPI CSI, I2C0 `0x10050000` @ `0x37`, 100 kHz, reset `PA18`) |
| **Wi-Fi / BLE** | **AltoBeam `ATBM6062S`** Wi-Fi 6 + BLE combo on `msc1` (`0x13070000`, Port C **1.8 V** I/O domain `PAGPDCRS=0x8`, `wifi_bt_comb=1`, BLE-Comb FW) |
| **UART Console** | `ttyS1` (`0x10031000`), `115200 8N1` |
| **USB Port** | DWC2 OTG (`0x13500000`) configured **peripheral-only** with ConfigFS composite gadget: Virtual COM (`/dev/ttyGS0`) + removable Mass Storage (microSD or 20 MiB RAM drive); also supports BootROM USB DFU recovery |
| **Secure Boot / eFuse** | Retail bench units have **blank DDR/SCBOOT eFuses (`00000000 00000000`)** and boot standard unsigned GPL U-Boot + Linux freely. No Secure Boot bypass exists or is included. |

---

## 2. Verified GPIO, PWM & Peripheral Pinout

All pins below are hardware-verified on bench hardware and encoded in `board/wyze_bulbcam_t41nq_gc3003a_atbm6062s/thingino.json`, `.dtsi`, and `packages/thingino-bulbctl/files/wyze-bulb-ctl.c`:

| Function | Port / Pin | Linux GPIO | Active / Details |
|---|---|---|---|
| **Sensor Reset (`GC3003A`)** | `PA18` | `18` | Reset pulse handled by `sensor_gc3003a_t41.ko` |
| **Status LED Blue (`led_b`)** | `PB6` | `38` | `gpio-leds` in DTB |
| **Status LED Red (`led_r`)** | `PB7` | `39` | `gpio-leds` in DTB |
| **E26 White Bulb Dimmer** | **`PB16`** | **`48`** | **Stock T41 Hardware `PWM7` (`FUNC2`, `1 kHz` / `1,000,000 ns`, 1–100% duty, no separate enable GPIO, ON at 100% on boot)** |
| **IR-Cut Coil A (DAY)** | `PB17` | `49` | H-bridge `[49, 50]`, `100 ms` solenoid pulse (`IRCUT_PULSE_US=100000`) |
| **IR-Cut Coil B (NIGHT)** | `PB18` | `50` | H-bridge `[49, 50]`, polarity verified for true-color daytime |
| **microSD Power / Control** | `PB25` | `57` | `mmc_cd` / `mmc_en` on `msc0` (`0x13060000`); `PB27` (`59`) CD input, `PB29` (`61`) `mmc0_pwrseq` |
| **Reset / Setup Button** | `PB30` | `62` | `gpio-keys` input (`input0`) |
| **Speaker PA Enable** | `PB31` | `63` | `audio.ko spk_gpio=63 spk_level=1`; also used for siren & two-way talk |
| **Wi-Fi Power / Reset** | `PC8` | `72` | `ATBM6062S` power/reset enable (`gpio 72 = 1`) |
| **IR 850 nm Night LEDs** | `PC17` | `81` | Driven by `daynightd` on night mode |
| **Port C 1.8 V SDIO Domain** | `0x10010104` | `PAGPDCRS` | Bit 3 (`0x8`) **must** be set by `S08wyze-hw-io` before `msc1` SDIO probe (T41 GPIO port stride is `0x1000`) |
| **Sensor MCLK Drive (`PA15`)** | `0x10010138..a8` | `PAPDS*` | Stock `app_init.sh` sets `PA15` (`0x8000`) drive strength to 6.4 mA for GC3003A FPC clock integrity |

---

## 3. Memory Map & 16 MiB SPI NOR Partition Layout

### RAM Map (128 MiB Total)
| Region | Physical Address | Size | Consumer |
|---|---|---|---|
| **Linux System RAM** | `0x00000000` | `100 MiB` | Kernel, uClibc, `prudynt`, `uhttpd`, `mars-detect` (`~71.4 MiB` free at steady state) |
| **AVPU / ISP DMA (`rmem`)** | `0x06400000` | `20 MiB` | `open-tx-isp` + `openimp` DMA pool (`19.0 / 20.0 MiB` peak, `1.48 MiB` headroom) |
| **NNA Dedicated (`nmem`)** | `0x07800000` | `8 MiB` | `soc-nna.ko` mapped **`_CACHE_CACHABLE_WB_WA`** (2.5 MiB weights + 5.5 MiB dynamic tensor pool) |
| **NNA On-Chip SRAM (ORAM)** | `0x12620000` | `384 KiB` | Mapped `_CACHE_UNCACHED_ACCELERATED` (512 KiB total L2+ORAM minus 128 KiB L2) |

### 16 MiB SPI NOR Flash (`ZB25VQ128` — `sfc0_nor`)
> **GOLDEN SAFETY RULE:** **NEVER** overwrite `mtd0`, `mtd1`, or `mtd2` during routine development or OTA updates. Only flash `mtd3` (`kernel`) and/or `mtd4` (`rootfs`)!

| MTD | Name | Offset | Size | Max Bytes | Notes |
|---|---|---|---|---|---|
| `mtd0` | `boot` | `0x000000` | `320 KiB` | `327,680` | **PROTECTED** — Unsigned GPL U-Boot SPL + U-Boot (`ZB25VQ128` enabled) |
| `mtd1` | `env` | `0x050000` | `64 KiB` | `65,536` | **PROTECTED** — U-Boot environment (`/etc/fw_env.config`: `/dev/mtd1 0x0 0x10000`) |
| `mtd2` | `backup` | `0x060000` | `64 KiB` | `65,536` | **PROTECTED** — Factory/backup sector |
| `mtd3` | `kernel` | `0x070000` | `1,600 KiB` | `1,638,400` | Linux `uImage` + embedded DTB (`1,491,251 B` used, `143.7 KiB` free) |
| `mtd4` | `rootfs` | `0x200000` | `6,784 KiB` | `6,946,816` | SquashFS rootfs — **pinned `6,784 KiB` in Makefile** (`6,680,576 B` / `6,524 KiB` used, **`260 KiB` free** after disabling unused `mac80211.ko` & stripping legacy `/var/www/x/` CGIs) |
| `mtd5` | `data` | `0x8a0000` | `7,552 KiB` | `7,733,248` | JFFS2 `/overlay` persistent user config (`~1.0 MiB` used / `6.4 MiB` free) |
| `mtd6` | `all` | `0x000000` | `16,384 KiB` | `16,777,216` | Full NOR image (first-time flash / SPI backup only) |

Required U-Boot environment (matches `mtdparts` in kernel cmdline):
```sh
setenv mtdparts 'sfc0_nor:320k(boot),64k(env),64k(backup),1600k(kernel),6784k(rootfs),7552k(data),16384k@0(all)'
setenv data_addr 0x8a0000
setenv data_size 0x760000
saveenv
```

---

## 4. End-to-End Software Architecture

```mermaid
flowchart TB
    subgraph Kernel["Linux 4.4.94 (TAINT=4096, Zero Proprietary Modules)"]
        GC["sensor_gc3003a_t41.ko (GPLv2)"] --> ISP["open-tx-isp tx-isp-t41.ko (GPLv3, d5c20f833)"]
        AVPU["avpu.ko + helix"]
        NNA["soc-nna.ko (/dev/soc-nna, 8 MiB WB_WA nmem)"]
        WIFI["atbm6062s.ko (GPLv2, BLE-Comb, PS=off)"]
        USB["DWC2 Peripheral + ConfigFS (ttyGS0 + Mass Storage)"]
        PWM["ingenic-pwm (PWM7 PB16/GPIO48) + audio.ko (GPIO 63)"]
    end

    subgraph Media["Media & On-Device AI"]
        ISP --> OPENIMP["openimp libimp.so (MIT, 71b8052c4 + NAL pack split)"]
        AVPU --> OPENIMP
        OPENIMP --> PRUDYNT["prudynt-t (ch0 1080p, ch1 360p, VPU1 JPEG ch0/ch1, RTSP :554, fMP4, Audio Out FIFO)"]
        NNA --> MARS["mars-detect (Dual-Core MXUv3 FP32, ~112 ms, -p 40ms)"]
        PRUDYNT -- "prudyntctl snapshot -c 1" --> AICTL["wyze-ai-ctl (_feeder adaptive ~3 FPS live / AI_INTERVAL idle)"]
        AICTL -- "atomic frame.jpg" --> MARS
        MARS -- "atomic last.json (seq, ts_ms)" --> AICTL
        ISP -- "/proc/jz/isp/isp-m0" --> DN["daynightd + ircut (100 ms pulse)"]
    end

    subgraph Control["Web UI, API & Control Plane"]
        HTTPD["thingino-uhttpd (HTTP :80 + mbedTLS HTTPS :443)"]
        API["/var/www/x/api.cgi (40 OpenAPI 3.0.3 routes, Basic Auth + CSRF + Managed NVR Adopt + 405)"]
        UI["Apple HIG SPA (index.html, setup.html, docs.html, zero CDN)"]
        BULB["wyze-bulb-ctl / wyze-wifi-apply / usb-sdcard / wyze-app-flash"]
        FL["thingino-fusslink (UDCP v1, air-gapped default)"]

        HTTPD --> UI
        HTTPD --> API
        API -- "GET /api/ai/live (~45ms + live_viewer stamp)" --> AICTL
        API --> PRUDYNT
        API --> BULB
        API --> FL
    end
```

---

## 5. Pinned Upstream Revisions & Patch Inventory

### Pinned Upstream Commits (in `build_wyze_bulbcam_fw.sh`)
| Repo | Pinned Commit / Branch | Purpose |
|---|---|---|
| `themactep/thingino-firmware` | `ciao` branch | Buildroot 2026.11-rc1, GCC 16 uClibc, Linux 4.4.94, U-Boot `2027.01-rc3`, `prudynt-t` |
| `Lu-Fi/open-tx-isp` | `d5c20f833c9a3ce732763f4a11abd2e6e5b8f523` | T41 MXUv3 local TMO (`#1268`), HV flip LSC (`#1323`), IVDC ISR guard (`#1318`), `awb_dim=1`, `t41_rawinject=0` |
| `Lu-Fi/openimp` | `71b8052c4389285144bb2cc46f6ab81682224a3b` | T41 push-model AVPU encoder + VPU1 hardware JPEG over IVDC |

### Local Patches (`patches/`)
| Patch | Target Package | Why It Exists |
|---|---|---|
| `patches/openimp/0001-t41-split-annexb-nals-into-packs.patch` | `openimp` | Splits T40/T41 monolithic Annex-B frames (`SPS+PPS+IDR`) into per-NAL `IMPEncoderPack` entries matching stock IMP ABI so `prudynt-t` streams H.264/H.265 instead of returning `503 codec config unavailable`. Upstream PR copy in `patches/upstream_pr/`. |
| `patches/prudynt-t/0015-fmp4-wallclock-video-pts.patch` | `prudynt-t` | Locks fMP4 video sample duration to wall-clock monotonic delta so browser MSE never hits 4–6 s PTS drift pauses. |
| `patches/thingino-daynightd/patch_daynightd_t41.py` | `thingino-daynightd` | Parses T41 `/proc/jz/isp/isp-m0` (`EVLog2`, `AWBColorTemperature`) and enforces `IRCUT_PULSE_US=100000` (100 ms solenoid pulse). |
| `patches/thingino-uhttpd/0010-proc-pass-x-cctv-request-to-cgi.patch` | `thingino-uhttpd` | Exports `HTTP_X_CCTV_REQUEST` and `HTTP_X_API_KEY` to CGI scripts for strict CSRF enforcement. |
| `patches/thingino-onvif/0002-configurable-auth-passwordtext-and-disable.patch` | `thingino-onvif` | Adds `/etc/wyze-onvif-disabled` 404 gate, `/etc/onvif.json` `server.auth_required`/`username`/`password` overrides (with Prudynt fallback), WS-Security `PasswordText`, and HTTP Basic Auth fallback. |
| `patches/thingino-onvif/0003-set-ntp-and-ntp-utc-clock-sync.patch` | `thingino-onvif` | Implements ONVIF `tds:SetNTP` (validated `timectl set-ntp --source user` + background `S49ntpd` restart) and applies `UTCDateTime` even when `DateTimeType=NTP` for air-gapped NVR adoption (e.g. Linksys E8350 NVR `10.10.20.1`). |
| `patches/thingino-onvif/0004-managed-ip-lock-b64-bounds-and-auth-hardening.patch` | `thingino-onvif` | Enforces fail-closed `/etc/wyze-adopt.conf` `managed=1` NVR-IP-only `403 Forbidden` lock on `/onvif/*`, fixes `utils.c:b64_decode()` uninitialized `olen` & nonce overflow bounds, gates `events_service` `PRE_AUTH` on anonymous mode only, adds constant-time `ct_str_eq()` + masked password logs, and clamps `SetSystemDateAndTime` to `2020..2037` with leap-year validation. |
| `patches/wifi-atbm6062s/0001-sdio-add-atbm6062s-sdio-device-ids.patch` | `wifi-atbm6062s` | Adds all 7 AltoBeam/Broadcom SDIO VID:PID entries (`0x007a`/`0x02d0`) seen across Wyze Bulb Cam hardware revisions. |
| `patches/wifi-atbm6062s/0002-kbuild-cronus-24m-ble-sram-and-bounded-retry.patch` | `wifi-atbm6062s` | Enables Cronus 24 MHz DPLL, BLE SRAM download, and bounded 3× SDIO retry. |
| `patches/wifi-atbm6062s/patch_atbm_powersave.py` | `wifi-atbm6062s` | Disables ATBM6062S 802.11 power-save (`CONFIG_ATBM_DEFAULT_PM_OFF`) to prevent periodic 4–6 s streaming stalls. |
| `patches/ingenic-sdk/0004-sensor-t41-gc3003a-pa18-reset-and-valid-gpio-guard.patch` | `ingenic-sdk` | Sets `PA18` sensor reset and guards invalid `-1` GPIOs against kernel panics. |
| `patches/linux-4.4.94-t41/0003-usb-phy-ingenic-inno-unmask-clocks-on-reinit.patch` | `linux` 4.4.94 | Unmasks T41 INNO USB PHY clocks on peripheral re-initialization so ConfigFS gadget enumerates reliably after BootROM DFU. |
| `patches/linux-4.4.94-t41/0004-pwm-ingenic-t41-full-duty-pwmlvl.patch` | `linux` 4.4.94 | Fixes T41 `PWMLVL` (`0x30`) `init_level` + `finish_level` bits (`0x00800080` at 100% duty, `0x00000000` at `<100%`) so `PWM7` (`PB16`) reaches steady full brightness and dims smoothly 1–100%. |

---

## 6. Build, Test, Flash & Release Workflows

### Prerequisites (Linux or WSL Ubuntu 24.04)
- Standard Buildroot dependencies (`build-essential`, `python3`, `nodejs`, `git`, `bc`, `cpio`, `unzip`, `rsync`, `squashfs-tools`, `u-boot-tools`, `device-tree-compiler`, `qemu-mipsel-static`).
- Clone `https://github.com/themactep/thingino-firmware` (`ciao` branch) into `~/wyze-bulbcam-thingino` (or set `THINGINO_WORKTREE=/path/to/thingino`).
- For host E2E tests (`tests/test_apple_ui_api_e2e.py`): `libmbedtls-dev` (or set `MBEDTLS_DIR`).

### Step 1: Edit & Regenerate Web UI + Run 40-Route E2E Suite (~15 s)
```bash
python3 ./web/build_apple_webui.py
python3 ./tests/test_apple_ui_api_e2e.py
```
- `build_apple_webui.py` regenerates `web/{index,setup,docs}.html` + `openapi.json`, validates all inline JS with `node --check`, checks zero CDN/Bootstrap tokens, and mirrors into `packages/thingino-apple-webui/files/www/`.
- `test_apple_ui_api_e2e.py` natively compiles `wyze-bulb-ctl` and `thingino-fusslink`, runs all **40 OpenAPI routes** (including Fuss NVR `/api/adopt/info`, `/api/adopt`, `/api/unadopt`, `/api/debug`, `/api/auth`, NVR `/api/snapshot` alias, and RTSP `both` mode), Basic Auth `401`/`200`/clear, `/api/rtsp`, `/api/onvif`, CSRF/403/405/409/path-traversal/control-char/truncated-SquashFS/SSH-gate/portal-blocklist/factory-reset/webhook/AI-live security checks, and validates the JS/HTML invariants.

### Step 2: Full Reproducible Firmware Build + 7-Gate Verifier (~4 min incremental)
```bash
bash ./build_wyze_bulbcam_fw.sh
```
Outputs verified images to `release/` and runs `tools/verify_wyze_bulbcam_fw.py`:
- **Gate 1:** Valid `uImage`, `rootfs.squashfs <= 6,784 KiB` (with `> 100 KiB` free headroom), pinned `6784k(rootfs)` in `u-boot-env.bin`, 16 MiB NOR image, zero partition overlap.
- **Gate 2:** Valid MIPS32le ELFs (`wyze-bulb-ctl`, `thingino-fusslink`, `hostapd`, `mars-detect`).
- **Gate 3 & 4:** Zero proprietary Wyze binaries, zero Secure Boot bypasses, zero vendor cloud domains or hardcoded external DNS.
- **Gate 5 & 6:** Air-gapped `fusslink.enabled=false`, verified GPIO/PWM map (`mmc_cd`, `led_w`, etc.), zero CDN/Bootstrap inside packed SquashFS, valid OpenAPI 3.0.3.
- **Gate 6b:** Inspects packed `uImage` DTB + all `42` `.ko` kernel modules inside packed SquashFS (`0` unresolved symbols; unused `mac80211.ko` disabled), verifies stripped `/var/www/x/` (ONLY `api.cgi` & `legacy-url-recovery.cgi`), `pwm-ctrl` `t41)` pinmux, `S60uhttpd -c /dev/null`, `S30dropbear -F`, `wyze-app-flash` staged uClibc `/lib` bind-mount (no blind `flash_eraseall`), `thingino-button.conf` using `/usr/sbin/cctv-factory-reset` (no `firstboot`), `usb-sdcard` bootloader-safe flashing (no `sysupgrade -x`), and `wyze-ai-ctl` `START` clip trigger.
- **Gate 7:** Runs cross-compiled MIPS32le binaries under QEMU (`busybox awk` `json_esc()`, `wyze-bulb-ctl`, `thingino-fusslink` including nested-scope `"msg"` injection resistance, `mars-detect` malformed `.mars` + negative-dimension PPM safety, and patched `/var/www/onvif/onvif.cgi` including Linksys E8350 NVR WS-Security `PasswordDigest` adoption flow + 512-byte Basic Auth OOB guard + 127-char `SetNTP` guard) + zero-PII check.

### Latest Verified Release Artifacts (`release/SHA256SUMS`)
| Artifact | Size | SHA-256 |
|---|---|---|
| `thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s-bootfix.bin` | `16,777,216 B` (`16 MiB`) | `e6624b255961c0969634ffd2012445facc0bee31f69676b6266f88c75d1ab213` |
| `thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s.bin` | `16,777,216 B` (`16 MiB`) | `65dbe1edc28cf7fb1b6931a4395487e30473f088a7ffeff239148f6027024b5b` |
| `rootfs.squashfs` | `6,680,576 B` (`6,524 KiB`) | `0eaf7cdff245c141d5d5d416f717234dbd2d50369443eab25115816d0e7fe7e4` |
| `uImage` | `1,491,251 B` (`1,456.3 KiB`) | `06baf823a09a790d36f42922f4094c4f9a2c4277e00bac1050d1b820b0694315` |
| `u-boot-with-spl-lzma.bin` | `268,793 B` (`262.5 KiB`) | `0a0900cc19b54ed21479b2bf593a181e1e137f700fc316fa96cdac488cda0599` |
| `u-boot-env.bin` | `65,536 B` (`64 KiB`) | `dbb2d78a344851d1d5b4a792d9db9c539e164d5308388acaf603178592253cf5` |
| `tinydet.mars` | `814,384 B` (`795.3 KiB`) | `731f4e089f61497b13cb437d5c18b9d898608b297739a734deff5f7639d48046` |

### Step 3: Safe Flashing & Hardware Recovery
1. **Routine App/UI/AI Update (Bootloader Untouched — Recommended):**
   - **Over USB COM (`ttyGS0`):**
     ```bash
     python3 ./tools/usb_send.py <COM_PORT> ./release/rootfs.squashfs /tmp/rootfs.squashfs --flash-app
     ```
     Uploads at `~1,100 KiB/s`, verifies SHA-256 on camera, flashes `mtd4` only, and reboots cleanly.
   - **Over Web UI:** `System → Firmware Update` → upload `rootfs.squashfs` (or full `.bin`, from which `wyze-app-flash` strips `mtd0`/`mtd1`/`mtd2` automatically!) → type `FLASH`.
   - **Over microSD / 20 MiB USB RAM Drive:** `usb-sdcard flash auto`.
2. **First-Time Full-Flash or Unbrick Recovery:**
   - **USB BootROM DFU (`thingino-dfu` / Ingenic cloner)** via USB D+/D- test pads, **microSD `autoupdate-full.bin`**, or **external SPI programmer (XGecu T48)**: always flash **`thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s-bootfix.bin`** (auto-generated by `build_wyze_bulbcam_fw.sh` via `release/fuss-bootfix-tool/fix-boot-region.py`, combining the bench-proven `build5` `mtd0` bootloader with `vcc_mmc` PB29 + `ZB25VQ128` and our CRC-valid `6784k(rootfs)` `mtd1` env — zero manual UART `setenv`/`saveenv` required).
   - Keep a verified `rootfs.squashfs` rollback backup before testing experimental kernel/ISP changes.

### Step 4: Cutting a New GitHub Release
```bash
cd release
sha256sum thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s.bin rootfs.squashfs uImage \
          u-boot-with-spl-lzma.bin u-boot-env.bin tinydet.mars > SHA256SUMS
cd ..
git tag -a v1.1.0 -m "v1.1.0"
git push origin main --tags
gh release create v1.1.0 release/thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s.bin \
  release/rootfs.squashfs release/uImage release/u-boot-with-spl-lzma.bin \
  release/u-boot-env.bin release/SHA256SUMS --title "v1.1.0" --notes "..."
```

---

## 7. Operational Runbook & Quick Diagnostics (Over UART or USB `ttyGS0`)

```sh
# 1. Verify 100% open-source stack & memory headroom
cat /proc/sys/kernel/tainted           # Expected: 4096 (out-of-tree GPL only, zero bit 0x1)
cat /proc/t41_rawinject                # Expected: size=0 sensor=2304x1296
free                                   # Expected: ~66-72 MiB available
logread | grep -i 'rmem peak'          # Expected: <= 19.2 MiB / 20.0 MiB
dmesg | grep -iE 'oops|bug|panic|oom'  # Expected: empty

# 2. Check ISP telemetry, hardware JPEG & RTSP
grep -E 'Software Version|ISP Runing Mode|EVLog2|AWBColorTemperature' /proc/jz/isp/isp-m0
curl -sSI 'http://127.0.0.1/api/snapshot.jpg?stream=sd' | grep X-Snapshot-Source  # prudynt-ch1
curl -sSI 'http://127.0.0.1/api/snapshot.jpg?stream=hd' | grep X-Snapshot-Source  # prudynt-ch0

# 3. Check Dual-Core MXUv3 NNA AI & Real-Time Live Feed
curl -sS http://127.0.0.1/api/ai/live  # Expected: ~45 ms RTT, inference_ms ~115-200 ms, seq advancing
wyze-ai-ctl status
wyze-ai-ctl detect                     # Expected: ~275 ms end-to-end

# 4. Wi-Fi & Hardware Control
iwconfig wlan0                         # Verify Power Management:off
wyze-bulb-ctl status
usb-sdcard status
```

---

## 8. Roadmap & Ready-to-Wire Next Features

1. **Motion / AI Push Notifications with JPEG Snapshot Attachment (`v1.1.0` candidate):**
   - `curl 8.23.0` (mbedTLS `3.6.7`), `/etc/ssl/certs/ca-certificates.crt` (200 KiB), `/usr/bin/mosquitto_pub`, and Thingino's `/usr/sbin/send2{ntfy,telegram,pushover,gotify,mqtt,email,webhook}` are **already installed** inside the image (zero extra flash cost).
   - Wire an opt-in (air-gapped by default) **Push Notifications** card in `web/build_apple_webui.py` + `wyze-ai-ctl` to push snapshots on AI detection.
2. **Upstream PR Submission:**
   - Submit `patches/upstream_pr/0001-t40-t41-split-annexb-nals-into-IMPEncoderPack.patch` to `Lu-Fi/openimp` (`next` branch).
3. **High-Resolution / H.265 Soak Qualification:**
   - `/api/stream/config` already supports switching `stream0` to `2304×1296` (3MP) and `H265` (HEVC) with automatic `stream1.buffers=1` `rmem` budgeting; run long-duration thermal + `rmem` soak tests before changing the default from `1080p H.264`.
4. **Flash Headroom Watch (`mtd4`):**
   - `rootfs.squashfs` now sits at `6,524 / 6,784 KiB` (**`260 KiB` free**, pinned `ROOTFS_PARTITION_SIZE=6946816` in Thingino `Makefile` after disabling unused `CONFIG_MAC80211` and stripping 81 unused legacy Thingino CGIs). Before adding large new binaries or models, audit `/usr/bin` / `/usr/lib` or place optional models in `/mnt/mmcblk0p1/models/tinydet.mars` (`wyze-ai-ctl` already checks SD card fallback paths!).
5. **ONVIF, Watermark OSD, Status LED, Buttons & Fuss NVR Managed Adoption (Live-Verified):**
   - **Open-LAN -> Locked Lifecycle**: Fresh/unconfigured boots run Web UI, RTSP (`/ch0`, `/ch1`), and ONVIF open on local LAN (zero `"thingino"` default credentials); setting an Admin Password locks Web UI + RTSP (RFC 2617 MD5 Digest + Basic) + ONVIF (WS-Security + HTTP Basic `WWW-Authenticate: Basic realm="ONVIF"`), and clearing restores open LAN.
   - **1-Click Fuss NVR Managed Adoption**: Exposes `/api/adopt/info` (`platform: "wyze-bulbcam-t41nq"`, `capabilities: { ptz: false, floodlight: true, onvif: true, ... }`), `/api/adopt`, `/api/unadopt`, and `/api/debug`. On adoption, `/tmp/adopted-splash.html` is bind-mounted over `/var/www/index.html` (**0 bytes written to JFFS2 `/overlay`**, zero OTA shadowing, re-applied at boot by `S08wyze-hw-io`), SSH stays disabled, RTSP/ONVIF rotate to a 24-char NVR password, and both `api.cgi` + `onvif.cgi` fail closed (`403 Forbidden`) for any non-NVR IP.
   - **Bootloader-Safe Physical Reset & Flashing**: Button 1 (`PB30`/GPIO 62 -> `KEY_ENTER`) toggles the E26 bulb on short press, resets Wi-Fi at 5 s hold (`/usr/sbin/wlan reset && reboot`), and runs `/usr/sbin/cctv-factory-reset` at 20 s hold (NEVER `firstboot -f`, protecting `mtd1`/`mtd2`); `usb-sdcard` and `wyze-app-flash` strictly block `mtd0`–`mtd2` writes.
   - **Hardware Watermark (OSD) & Front LED**: `BR2_PACKAGE_PRUDYNT_T_OSD_FONT_8X8=y` enables full mixed-case ASCII hardware burn-in (`osd_enabled` + `osd_label` in `/api/config`, pushed live via `prudyntctl json`); `S08wyze-hw-io` boosts Port B drive strength (`PBPDS0`/`PBPDS1` `0xc0`) on `PB6`/`PB7` and `wyze-bulb-ctl led <auto|on|off|blue|red|purple>` writes `255` (`max_brightness`). `/usr/sbin/wyze-gpio-probe` is included to probe any additional front button live.
