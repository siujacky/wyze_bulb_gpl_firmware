# Engineering Lessons Learned — Wyze Bulb Cam (`Ingenic T41NQ`)

This playbook captures every hard-won hardware, bootloader, kernel, ISP/IMP, NNA SIMD, and Web UI lesson discovered and verified on bench hardware while building **`wyze-bulbcam-gpl`** from raw SPI dump to `v1.0.0`.

---

## 1. Bootloader, SPI NOR Flash & eFuse Myths

### Lesson 1.1 — There Is No "eFuse Bypass" (Verify Hardware Facts Directly)
- **Symptom / Trap:** Early guesswork suggested patching SPL init-tables to "bypass eFuse" on T41NQ.
- **Ground Truth on Hardware:** Retail Wyze Bulb Cam T41NQ dies have blank DDR/SCBOOT eFuses (`00000000 00000000`). Stock U-Boot SPL reads `0`, falls back to built-in DDR defaults, and boots unsigned GPL images freely. If Secure Boot OTP *were* burned on a unit, no software compile flag could bypass it.
- **Rule:** Never invent undocumented SPL patches. Verify flash ID, DDR init, and UART output directly.

### Lesson 1.2 — Zbit `ZB25VQ128` (`0x5e4018`) Is a Silent Boot Kill-Switch
- **Symptom:** Standard U-Boot builds without `CONFIG_SPI_FLASH_ZBIT=y` die silently with **zero UART output** on the Wyze Bulb Cam.
- **Root Cause:** The board uses a **Zbit `ZB25VQ128`** 16 MiB SPI NOR chip (JEDEC ID `5e 40 18`). Without manufacturer ID `0x5e` support in SPL + U-Boot + Linux `ingenic-sfc`, SPI reads fail immediately.
- **Fix:** Ensure `CONFIG_SPI_FLASH_ZBIT=y` in U-Boot (`isvp_t41nq_sfcnor`) and keep `mtd0`/`mtd1`/`mtd2` completely protected during routine `rootfs.squashfs` (`mtd4`) updates.

### Lesson 1.3 — `mtdparts` & U-Boot Environment Offset Must Match Exactly
- **Symptom:** Kernel booted but panicked with `VFS: Unable to mount root fs on unknown-block(31,4)` (`squashfs` mount failure) and `fw_env` reported `Bad CRC`.
- **Root Cause:** U-Boot `sfcnor.config` defaulted `CONFIG_ENV_OFFSET=0x30000`, whereas the 320 KiB boot partition places `env` at `0x50000` (64 KiB). Meanwhile, an older saved `mtdparts` had `6272k(rootfs)` instead of `6784k(rootfs)`, truncating the SquashFS superblock/footer.
- **Fix:** Align `CONFIG_ENV_OFFSET=0x50000`, `/etc/fw_env.config` (`/dev/mtd1 0x0 0x10000`), and `mtdparts=sfc0_nor:320k(boot),64k(env),64k(backup),1600k(kernel),6784k(rootfs),7552k(data),16384k@0(all)` in both U-Boot and build verification Gate 1 (`rootfs.squashfs <= 6,784 KiB`).

---

## 2. Wi-Fi 6 (`ATBM6062S`) & Streaming Stability

### Lesson 2.1 — Missing `msc1` DT Node + Port C 1.8 V Domain Prevent `wlan0` Completely
- **Symptom:** `atbm6062s.ko` loaded or timed out with zero SDIO card detected on `MMC1`.
- **Root Causes (all three required):**
  1. The T41 DTB omitted the `msc@13070000` (`msc1`) SDIO host node.
  2. AltoBeam `ATBM6062S` SDIO runs at **1.8 V** on Port C — register `PAGPDCRS` (`0x10010104`, bit 3 = `0x8`) must be configured early (`S08wyze-hw-io`) before `msc1` probes.
  3. The upstream driver's 2-entry SDIO ID table missed Wyze Bulb Cam's chip revision VID:PID; expanding to all 7 AltoBeam/Broadcom SDIO IDs (`0x007a`/`0x02d0`) + Cronus 24 MHz DPLL + BLE-Comb FW + `wifi_bt_comb=1` brought `wlan0` up reliably.

### Lesson 2.2 — Wi-Fi Power-Save Causes Periodic 4–6 Second Video Freezes
- **Symptom:** Live H.264 video played cleanly for 4–6 seconds, paused, then burst-recovered repeatedly.
- **Root Cause:** Two independent bugs combined:
  1. `atbm6062s.ko` defaulted to 802.11 Power Management ON, putting the radio to sleep between DTIM beacons during continuous TCP streaming (`patch_atbm_powersave.py` disables PM by default -> `Power Management: off`).
  2. `prudynt-t`'s fMP4 muxer computed video sample duration from raw encoder timestamps instead of wall-clock delta, causing browser MSE buffers to stall/drift (`0015-fmp4-wallclock-video-pts.patch`), and aggressive `SourceBuffer.remove()` pruned active GOP frames before playhead (`KEEP_BEHIND_S` + `MIN_TRIM_CHUNK_S` batched trimming fixed MSE cleanly).
- **Result:** Continuous 20 s SD + 15 s HD fMP4 soak verified at **`0` stalls** and steady `~30 moof/s`.

---

## 3. Image Sensor (`GC3003A`), True Color & IR-Cut

### Lesson 3.1 — White/Blank Video & Kernel Panic on Invalid Sensor GPIOs
- **Symptom:** Video output was solid white or crashed during sensor probe.
- **Root Cause:** `GC3003A` on Wyze Bulb Cam requires reset on `PA18` and `i2c0@0x37` at `100 kHz`; unconfigured power/reset GPIOs (`-1`) triggered invalid GPIO requests in `sensor_gc3003a_t41.ko`.
- **Fix:** `0004-sensor-t41-gc3003a-pa18-reset-and-valid-gpio-guard.patch` + explicit `i2c0` `100 kHz` in `.dtsi`.

### Lesson 3.2 — Stuck Black-and-White Image on Boot
- **Symptom:** Camera booted with crisp video, but completely B/W (night mode / IR-cut filter stuck).
- **Root Cause:**
  1. `daynightd` lacked a T41 `/proc/jz/isp/isp-m0` telemetry parser (`EVLog2`, `AWBColorTemperature`).
  2. IR-cut H-bridge polarity on `[49, 50]` was inverted and the default solenoid pulse width was too short to reliably throw the Wyze Bulb Cam mechanical filter.
- **Fix:** `patches/thingino-daynightd/patch_daynightd_t41.py` adds T41 `isp-m0` parsing, corrects `[49, 50]` DAY/NIGHT polarity, and sets `IRCUT_PULSE_US=100000` (`100 ms`).

### Lesson 3.3 — Verify Stock E26 Light-Bulb PWM by Disassembly (Don't Assume `PWM1` or T31 `0x100` GPIO Stride!)
- **Symptom / Trap:** Early board configs guessed `PWM1` (`PC16` / GPIO `80`) + enable `GPIO 79` (`PC15`) and misread stock `app_init.sh`'s `devmem 0x10010138/148/154/1a8 32 0x8000` as `PB15` (`GPIO 47`) using older T31 `0x100` port offsets.
- **Disassembly Ground Truth (Stock `/system/bin/iCamera` + `drivers/pinctrl/pinctrl-ingenic.h`):**
  1. On **Ingenic T41**, `PxOFFSET = 0x1000` (Port A = `0x10010000`, Port B = `0x10011000`, Port C = `0x10012000`, `GPIOZ` shadow = `0x10017000`). The four `app_init.sh` `devmem 0x10010138/148/154/1a8 32 0x8000` writes configure **Port A pin 15 (`PA15` = `cim0-vic-mclk-pa`, camera sensor MCLK drive strength `PAPDS0..3`)**, NOT `PB15`!
  2. Stock `iCamera` (`bulblight.c` → `LightGradienTask` → `pwm_init`/`pwm_modify_duty`/`pwm_control`) controls the E26 main white LED **solely via T41 hardware `PWM7` on `PB16` (Linux GPIO `48`, `FUNC2`, `1 kHz`)** with **no separate enable GPIO** (`GPIO 79` / `PC15` and `GPIO 60` / `PB28` are initialized low once in `gpio_all_init` and never written again).
  3. On T41 PWM (`0x13460000`), `PWMLVL` (`0x30`) encodes both `init_level` (bits `[15:0]`) and `finish_level` (bits `[31:16]`). Stock `pwm-ingenic.c` only toggled bit `[7]` and forgot to clear it when dimming back down from 100%; `0004-pwm-ingenic-t41-full-duty-pwmlvl.patch` aligns `PWMLVL` to stock (`0x00800080` at 100% duty, `0x00000000` at `<100%`).
- **Fix:** Enabled `CONFIG_PWM_INGENIC=y`, `CONFIG_PWM_CHANNEL7_ENABLE=y`, and `CONFIG_PWM_CHANNEL7_PB16=y` in `thingino-bulbctl.mk`, switched defaults to `PWM7` (`PB16` / GPIO `48`, `enable_gpio: -1`, `power: true` ON on boot), and added automatic one-time JFFS2 overlay migration in `S08wyze-hw-io` so upgraded `v1.0.0` units seamlessly switch to `PWM7` and light up within ~2 seconds of power-on.

### Lesson 3.4 — Never Pre-Export `spk_en` (`GPIO 63`) Before `audio.ko` Loads (`codec_probe` NULL Dereference)
- **Symptom:** Running `wyze-bulb-ctl init` in `S08wyze-hw-io` (before `S11modules`) turned the E26 white bulb ON cleanly, then caused an instant kernel Oops cascade (`Oops[#1..4]`, `BadVA: 00000024` inside `modprobe audio`, `BadVA: 0000004c` in `audio-in`, `Fixing recursive fault but reboot is needed!`), wedging the system in a ~65 s hardware watchdog reboot loop.
- **Root Cause (Verified on `COM65` UART + `ingenic-sdk/common/audio/t41/oss3/inner_codecs/codec.c`):** `wyze-bulb-ctl init` exported GPIO 63 (`PB31` / `spk_en`) via `/sys/class/gpio/export` in `S08`. Three seconds later, `S11modules` loaded `audio.ko spk_gpio=63 spk_level=1`, whose `codec_probe()` called `gpio_request(63, "gpio_spk_en")`, got `-EBUSY`, freed `g_codec_dev = NULL`, and returned `-EPERM` — leaving `audio_dsp` to dereference `NULL + 0x24`!
- **Fix:** Removed `gpio_set(cfg.spk_en, 0)` from `wyze-bulb-ctl init` (U-Boot already holds `PB31` low via `spk_mute_63` gpio-hog until `audio.ko` claims it) and gated `cmd_siren()`'s raw GPIO PA toggle to only run when `/dev/dsp` is absent. Added an E2E regression check asserting `/sys/class/gpio/gpio63` is never exported by `wyze-bulb-ctl init`.

---

## 4. USB Peripheral Composite Gadget (`ttyGS0` + Mass Storage)

### Lesson 4.1 — T41 INNO USB PHY Clocks Stay Masked After BootROM DFU
- **Symptom:** After switching DWC2 from host-only (`CONFIG_USB_DWC2_HOST=y`) to peripheral mode, the USB port was dead to the host PC once Linux booted.
- **Root Cause:** The T41 INNO USB PHY left clocks masked on peripheral re-initialization (`0003-usb-phy-ingenic-inno-unmask-clocks-on-reinit.patch` unmasks them cleanly).
- **Lesson:** Combining `usb_f_acm` (`/dev/ttyGS0`) + `usb_f_mass_storage` in a single ConfigFS composite gadget (`S06usb-gadget`) gives permanent no-disassembly shell access, `~1,100 KiB/s` SHA-256-verified file pushes (`tools/usb_send.py`), and switchable microSD / 20 MiB RAM-drive USB export simultaneously — without conflicting host-USB `usbnet` modules.

---

## 5. Migrating to 100% Open-Source `open-tx-isp` + `openimp`

### Lesson 5.1 — OpenIMP T41 `packCount = 1` Breaks `prudynt-t` (`503 codec config unavailable`)
- **Symptom:** After switching to `BR2_PACKAGE_THINGINO_ISP_OPEN=y`, `open-tx-isp` and `openimp` loaded cleanly (`TAINT=4096`) and produced valid H.264 keyframes, yet `prudynt-t` returned **`503 codec config unavailable`** with `0` frames delivered on both `ch0` and `ch1`.
- **Root Cause:** On `PLATFORM_T41` / `PLATFORM_T40`, `openimp`'s `IMP_Encoder_GetStream()` returned a single monolithic `IMPEncoderPack` (`packCount = 1`) containing `[00 00 00 01 SPS][00 00 00 01 PPS][00 00 00 01 IDR]`. Stock Ingenic T41 `libimp.so` splits Annex-B NALs into separate `pack[i]` entries; `prudynt-t`'s `VideoWorker.cpp` inspects only the first NAL of each pack, classifies the whole keyframe as `SPS`, never sees `PPS`, and drops every frame!
- **Fix:** `patches/openimp/0001-t41-split-annexb-nals-into-packs.patch` adds `p2_fill_t4x_packs()` to split 4-byte Annex-B start codes into per-NAL `IMPEncoderPack` entries for both H.264 and H.265. Exported cleanly as an upstream PR in `patches/upstream_pr/`.

### Lesson 5.2 — Watch Hidden DMA Preallocations on 128 MiB Boards
- **Symptom:** `open-tx-isp` `v2026.11.07-rc3` silently consumed a `16 MiB` Linux DMA buddy block at module load (`MemAvailable` dropped sharply).
- **Root Cause:** `tx_isp_t41_rawinject.c` defaulted `rj_prealloc = 10 << 20` (`dma_alloc_coherent` rounded up to 16 MiB).
- **Fix:** Upgrading to `open-tx-isp` `next` (`d5c20f833`) resolved this upstream (`rj_prealloc_mb=0` default, verified via `/proc/t41_rawinject` -> `size=0`), restoring **`71.4 MiB` free RAM** while adding MXUv3 local TMO (`#1268`), HV flip LSC (`#1323`), and IVDC ISR guards (`#1318`).

### Lesson 5.3 — Enable `stream3` (`jpeg_channel: 1`) for Fast SD Snapshots & AI Input
- **Symptom:** `/api/snapshot.jpg?stream=sd` fell back to `1920×1080` (`~350 KB`), forcing `mars-detect` to decode 2.07 million pixels via `stb_image` + float bilinear resize (`~150+ ms` wasted before inference even started).
- **Fix:** Enabling `stream3` (`jpeg_channel: 1`, `640×360` q75) in `prudynt.json` produces native VPU1 hardware JPEGs (`~26 KB`, 9× smaller), cutting `mars-detect` decode + Q16 integer resize to **`~30–45 ms`**.

---

## 6. T41 NNA Dual-Core MXUv3 Optimization (`774 ms → 116 ms`, `7.0×` Speedup)

### Lesson 6.1 — ALWAYS Profile Live Before Optimizing (Wrong Dtype Trap!)
- **Mistake Made & Caught:** Our first NNA optimization rewrote `conv2d_int8_nhwc_mxu_tiled` (INT8), yet live `inference_ms` stayed at `~900 ms`!
- **Discovery:** Running `mars-detect` in verbose profiler mode immediately revealed that **`tinydet.mars` is 100% Float32 NHWC** (`11/11` Conv2D layers calling `conv2d_float32_nhwc_oram`, `97.6%` of runtime) — the INT8 path was never even executed!

### Lesson 6.2 — Cached `nmem` (`WB_WA`) Crushes Uncached ORAM (`UNCACHED_ACCELERATED`)
- **Root Cause:** `conv2d_float32_nhwc_oram` copied weights (`1.7–147.5 KB`) from L1/L2-cached `nmem` (`_CACHE_CACHABLE_WB_WA`) into **uncached** ORAM (`_CACHE_UNCACHED_ACCELERATED`) on every layer! That made sense only in legacy code where DDR was also mapped uncached via `/dev/mem O_SYNC`. With cached `nmem`, L1/L2 hits take 1–2 cycles instead of uncached bus transactions.

### Lesson 6.3 — Eliminate Inner-Loop `SA0_VPR` + Hardware `sync` Stalls
- **Root Cause:** The original Float32 MXUv3 loop executed `LA0_VPR` → `VPR_MUL` (with embedded `sync`!) → `SA0_VPR` → `sync` → **16 scalar FPU adds** on **every 16-float chunk** (`11.2M` stores + `22.4M` pipeline-flushing `sync`s + `179M` scalar adds), single-threaded!
- **Fix (in `packages/thingino-nna-ai/src/mars/mxu_conv.c`):**
  1. Read weights directly from L1/L2-cached `nmem` (padding only unaligned layers like Layer 0 `3×3×3=27 → 32` into a 2 KiB L1-cached buffer).
  2. Tile **8 spatial pixels** weight-stationarily, keeping 8 running 16-float accumulators live in `VPR16..23` with pipelined `VPR_MUL_NS` / `VPR_ADD_NS` (8-instruction distance hiding pipeline latency) and issuing **ONE** `SA0_VPR` + **ONE** `sync` at the end of each output channel.
  3. Parallelize rows across **both XBurst2 cores** via persistent `pthread` dispatcher `mxu_mt_dispatch` (each core has its own 512-bit MXUv3 unit, saved/restored by kernel `CONFIG_SMP=y`), and vectorize ReLU via dual-core `VPR_MAXSW`.
- **Verified Live A/B Result (identical `640×360` frame, `0.000` diff on all channels):**
  - Conv2D: `762.25 ms` → **`108.48 ms`** (**7.0× faster**, `3.30 GFLOP/s` FP32)
  - ReLU: `10.89 ms` → **`4.24 ms`** (**2.6× faster**)
  - Total inference: `774.0 ms` → **`116.3 ms`** (**6.7× faster**)

---

## 7. Real-Time Web UI AI Bounding Boxes

### Lesson 7.1 — `node --check` Catches Syntax Errors, NOT Undefined Globals (`curPage`)
- **Symptom:** AI boxes never updated automatically in the Web UI even though `node --check` passed.
- **Root Cause:** `aiPollTimer` checked `if (curPage === "live" && !document.hidden) refreshAi();`, but `curPage` was never declared (`route()` used local `let h`). Every timer tick threw `ReferenceError: curPage is not defined`.
- **Lesson:** Always assert variable declarations and test runtime logic (not just `node --check`).

### Lesson 7.2 — `Detect Now` State Race
- **Symptom:** Clicking **Detect Now** when background AI was OFF flashed boxes for ~50 ms and instantly erased them.
- **Root Cause:** `btn_ai_detect` rendered the boxes and then called `refreshAi()`, which saw `d.enabled === false` and cleared the SVG overlay.
- **Fix:** Separate `aiOverlayVisible` (user display toggle) from `aiEnabledState` (background daemon switch) and maintain an 8-second `aiManualHoldUntil` window for manual `Detect Now` results.

### Lesson 7.3 — Sub-Second tmpfs Inode Reuse & Fast Live Feed Design
- **Pitfall 1:** Watching `frame.jpg` via 1-second `st_mtime` + `st_ino` skips sub-second frames because tmpfs immediately reuses freed inodes within the same second. **Fix:** Track `(st_mtim.tv_sec, st_mtim.tv_nsec, st_ino, st_size)` with `-p 40`.
- **Pitfall 2:** Capturing frames via `curl → uhttpd → api.cgi → prudyntctl` and polling full `GET /api/ai` (`wyze-ai-ctl status`, ~15 subprocesses) created web-server contention and a `5+ s` sleep floor. **Fix:** Direct `prudyntctl snapshot -c 1 -q 65` in `wyze-ai-ctl` + ultra-fast `GET /api/ai/live` (`~45 ms` RTT, writing unix epoch to `/run/wyze-ai/live_viewer` in tmpfs) so the feeder boosts to **~2–3 FPS** only while `#live` is open and auto-throttles back to `AI_INTERVAL` when closed.
- **Pitfall 3:** Don't rely on `stat -c %Y` across BusyBox builds when a pure-shell `date +%s > file` + `read -r` is faster (zero extra forks) and 100% portable.

### Lesson 7.4 — Never Stretch an SVG Overlay Across `object-fit: contain` Video
- **Symptom:** `viewBox="0 0 1000 1000" preserveAspectRatio="none"` stretched bounding-box text `1.78×` horizontally and misaligned boxes from the video whenever wide viewports added black pillarboxes inside `.stage`.
- **Fix:** Use `viewBox="0 0 1600 900"` and sync SVG `left/top/width/height` via `ResizeObserver` + `loadedmetadata` to the exact rendered content rect of `<video>` (or fallback `<img>`).

---

## 8. Security, Privacy & Development Workflow Hygiene

- **CSRF Forwarding in `uhttpd`:** Stock `uhttpd` strips unknown custom headers before invoking CGI; `0010-proc-pass-x-cctv-request-to-cgi.patch` is mandatory so `api.cgi` enforces `X-CCTV-Request: 1` on every `POST` and `DELETE`.
- **Unified HTTP Basic Auth Across `uhttpd` Static Files & `-E` Error-Handler CGI:**
  - `uhttpd` skips `uh_auth_check()` when dispatching through `-E /x/legacy-url-recovery.cgi` (which serves `/api/*`, `/docs`, `/setup`, `/ca.crt`). Protect static assets (`/index.html`, `/docs.html`, `/setup.html`, `/openapi.json`, `/x`) via `/etc/httpd.conf` (using BusyBox `mkpasswd -m sha512`, leaving `/onvif/*` and `/ca.crt` exempt), enforce matching Basic Auth inside `api.cgi` + `legacy-url-recovery.cgi` via salted SHA-256 in `/etc/wyze-bulb-auth.conf`, and match `uhttpd`'s default realm (`"Protected Area"`) so browsers never prompt twice.
  - Also rotate Prudynt's `:8080` `http.username`/`http.password` alongside `rtsp.username`/`rtsp.password` when setting an admin password so no default `thingino`/`thingino` credential remains anywhere on the device.
- **ONVIF Compatibility & `construct_uri_with_token()` Trap:**
  - Stock `thingino-onvif` only validated WS-Security `PasswordDigest` (rejecting NVRs/scanners using `PasswordText` or HTTP Basic), lacked an open-mode `auth_required=false` toggle, and appended `?token=<api_key>` unconditionally in `construct_uri_with_token()` — so `snapurl` must NOT contain `?` (use `http://%s/api/snapshot.jpg` and allow `?token=<thingino-api.key>` on `/api/snapshot.jpg`).
  - `S96onvif_discovery` originally failed to start on air-gapped LANs when `ping` to a default gateway failed; requiring only an active non-loopback IPv4 interface + honoring `/etc/wyze-onvif-disabled` makes WS-Discovery work reliably on both routers and isolated NVR VLANs.
- **Strict Input Validation in POSIX `sh` CGI:** Never use `eval`; enforce strict character allowlists (`[0-9A-Za-z_-]+` for `/api/ai/event.jpg?id=`, `http://`/`https://` + no shell metacharacters for `webhook_url`, `confirm=FLASH` / `confirm=RESET` for destructive actions).
- **Host / Serial Tooling Pitfalls:**
  - In Windows PowerShell, double-quoted `wsl -e bash -c "... $VAR ..."` lets PowerShell swallow `$VAR` — always single-quote bash strings or run a script file.
  - Over UART/USB serial, shell echo prints your command before executing it — split end-of-command markers (`echo "__E""ND__"`) so Python readers never break on the echoed command line, and always close the COM port in `finally:`.
- **Always Keep Verified Rollback Images & Release Ports:** Keeping verified `rootfs.squashfs` backups in scratch and flashing only `mtd4` made every risky kernel/ISP/NNA iteration 100% reversible in ~45 seconds.
- **Air-Gapped NVR ONVIF Discovery & Adoption Pitfalls (Camera + OpenWrt NVR):**
  1. `start-stop-daemon -S -b -m -p /var/run/wsd_simple_server.pid` collides with `wsd_simple_server`'s own `acquire_pid_file()` (it sees the PID file already locked by `start-stop-daemon` and exits immediately!). Launch `wsd_simple_server` without `-b -m` so it writes its own PID file cleanly.
  2. On an air-gapped Camera LAN with no default gateway (`0.0.0.0/0`), `get_default_iface()` in `thingino-onvif` fell back to `"lo"` (`127.0.0.1`), leaking `http://127.0.0.1/onvif/media_service` and `rtsp://127.0.0.1:554/ch0`. Falling back to the first `IFF_UP` non-loopback IPv4 interface via `getifaddrs()` fixes air-gapped ONVIF cleanly.
  3. On OpenWrt Firewall4 with `camlan input='REJECT'`, Linux conntrack does **not** associate unicast WS-Discovery `ProbeMatches` (`cam_ip:3702 -> nvr_ip:ephemeral`) with an outbound multicast probe (`239.255.255.250:3702`). Sending unicast probes to known CamLAN IPs alongside multicast AND allowing `src='camlan' proto='udp' src_port='3702'` fixes discovery immediately.
  4. MediaMTX v1.21+ **fatally crashes** on bare-username (`rtsp://admin@host:554/ch0`), empty-password (`user:@`), or empty-username (`:pass@`) RTSP URLs with `ERR: username was provided but password is missing`. Never inject `user@` when `pass` is empty, and sanitize malformed creds in both RPCD and `cctv-nvr-genconfig.sh` (which also emits `moq: no` to close unused MoQ ports and `chmod 0600` on `mediamtx.yml`).
  5. OpenWrt `ucode` uses POSIX ERE (`regcomp(REG_EXTENDED)`), which rejects PCRE non-capturing groups `(?:...)` — AND `ucode -c -` over stdin can miss regex compile errors that `ucode -c /tmp/file.uc` catches immediately! Always compile-check every `ucode` file via a file path and lint for `(?:` in CI.
  6. **Cross-Platform OTA Brick Guard:** Never default unknown `/api/adopt/info` cameras to `swann-se3kpt` (or non-T23 cameras to `thingino-t23`). Persist `cam_platform` + `capabilities` in UCI, verify live platform in `fw_fleet_status`, `fw_start_update`, `fw_rollback_camera`, AND `cctv-nvr-ota-worker`, mark unsupported platforms `ota_supported: false` / `ota_mode: "unsupported_platform"`, and reject foreign images (`wyze|bulbcam|t41|ak3918`) in `fw_inspect_image`.
  7. **Zero-JFFS2 Managed Splash & Bootloader-Safe Reset:** Copying `/rom/var/www/index.html` into `/var/www/index.html` on unadopt writes 146 KiB to JFFS2 `/overlay` and permanently shadows future `mtd4` SquashFS OTA Web UI updates! Bind-mounting `/tmp/adopted-splash.html` over `/var/www/index.html` (and re-applying at boot in `S08wyze-hw-io`) writes **0 bytes** to JFFS2 and unmounts cleanly on unadopt. Similarly, never map the 20 s physical Reset button to `firstboot -f` (which erases `mtd1`/`mtd2` and breaks `build5` `mtd0` units with `6272k` fallback env); always use `/usr/sbin/cctv-factory-reset`.
  8. **BusyBox 32-bit `ash` Overflow & `http_request_raw` Timeout Traps:** BusyBox `ash` arithmetic wraps 64-bit SquashFS `bytes_used` values (validate upper 4 bytes are `0` and `<= 16 MiB` in `awk`), and OpenWrt `socket.poll(1500, ...)` breaking on the first timeout can abort slow `POST /api/adopt` requests after 1.5 s even when `timeout_ms=10000` (always loop with remaining ms until `deadline`).
  9. **Unused `mac80211.ko` Reclaims ~170 KiB SquashFS:** `atbm6062s.ko` only depends on `cfg80211.ko` and `mmc_core.ko`; disabling `CONFIG_MAC80211` jumped `mtd4` SquashFS free headroom from `112 KiB` to **`260 KiB`** with zero functional impact.
- **T41 Hardware Burn-In OSD & Front LED Drive Strength:**
  - Prudynt's default 5×7 font (`Font5x7.hpp`) omits lowercase letters; enabling `BR2_PACKAGE_PRUDYNT_T_OSD_FONT_8X8=y` gives crisp full-ASCII mixed-case hardware IPU overlays within the 1920px / 640px line budget.
  - On Wyze Bulb Cam, `PB6` (Blue) and `PB7` (Red/Yellow) boot with Port B drive strength bits 6–7 cleared in `PBPDS0`/`PBPDS1` (`0x10011130`/`0x10011140`), and `gpio-leds` uses `max_brightness=255`; boosting `0xc0` and writing `255` makes the status LED cleanly visible.
