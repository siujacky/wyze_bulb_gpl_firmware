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
  2. AltoBeam `ATBM6062S` SDIO runs at **1.8 V** on Port C — register `PAGPDCRS` (`0x10010078`, bit 3 = `0x8`) must be configured early (`S08wyze-hw-io`) before `msc1` probes.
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
- **Strict Input Validation in POSIX `sh` CGI:** Never use `eval`; enforce strict character allowlists (`[0-9A-Za-z_-]+` for `/api/ai/event.jpg?id=`, `http://`/`https://` + no shell metacharacters for `webhook_url`, `confirm=FLASH` / `confirm=RESET` for destructive actions).
- **Host / Serial Tooling Pitfalls:**
  - In Windows PowerShell, double-quoted `wsl -e bash -c "... $VAR ..."` lets PowerShell swallow `$VAR` — always single-quote bash strings or run a script file.
  - Over UART/USB serial, shell echo prints your command before executing it — split end-of-command markers (`echo "__E""ND__"`) so Python readers never break on the echoed command line, and always close the COM port in `finally:`.
- **Always Keep Verified Rollback Images & Release Ports:** Keeping verified `rootfs.squashfs` backups in scratch and flashing only `mtd4` made every risky kernel/ISP/NNA iteration 100% reversible in ~45 seconds.
