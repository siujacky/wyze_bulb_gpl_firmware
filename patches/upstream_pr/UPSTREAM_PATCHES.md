# Upstream PR Patches for `Lu-Fi/openimp` & `Lu-Fi/open-tx-isp`

This directory contains clean, upstream-ready patches discovered and live-verified on Wyze Bulb Cam (**Ingenic T41NQ**, 128 MiB DRAM, `ZB25VQ128` 16 MiB SPI NOR, `GC3003A` 3MP MIPI sensor, `ATBM6062S` SDIO Wi-Fi 6, `prudynt-t`).

---

## 1. `Lu-Fi/openimp` (Target branch: `next`, base commit `71b8052c4389285144bb2cc46f6ab81682224a3b`)

- **Patch file:** `0001-t40-t41-split-annexb-nals-into-IMPEncoderPack.patch` (mirrored from `../openimp/0001-t41-split-annexb-nals-into-packs.patch`)
- **Problem:** In `src/t40/openimp_p2_encoder.c`, `IMP_Encoder_GetStream()` splits Annex-B access units into per-NAL `IMPEncoderPack` entries (`SPS`, `PPS`, `IDR`/`P` slice) on `PLATFORM_T31` (`p2_fill_t31_packs`) and `PLATFORM_T23`/`T30` (`p2_fill_legacy_packs`), but on `PLATFORM_T41` and `PLATFORM_T40` it emits a single monolithic `stream->packCount = 1` covering the entire access unit (`[00 00 00 01 SPS][00 00 00 01 PPS][00 00 00 01 IDR]`).
  - Standard IMP consumers that expect stock Ingenic T40/T41 IMP ABI — including Thingino's `prudynt-t` (`VideoWorker.cpp`) — inspect the first NAL byte of each `pack[i]`, classify the whole keyframe as `SPS`, never observe `PPS` (`have_pps == false`), discard every keyframe, and fail HTTP/fMP4 & RTSP streaming with `503 codec config unavailable`.
- **Fix:** Adds `p2_fill_t4x_packs()` for `PLATFORM_T41` / `PLATFORM_T40` to split 4-byte Annex-B start codes (`00 00 00 01`) into separate `IMPEncoderPack` entries (supporting both H.264/AVC and H.265/HEVC, falling back cleanly to 1 pack for JPEG or non-Annex-B buffers) while preserving `raw->timestamp` verbatim and setting `frameEnd = true` on the final pack.
- **Hardware Verification (T41NQ + GC3003A + `prudynt-t`):**
  - Before patch: `/ch0.mp4` and `/ch1.mp4` returned `503 codec config unavailable` (`0` frames delivered), even though `OPENIMP_T41_DUMP_FIRST_AU` confirmed valid `SPS + PPS + IDR` bytes (`35.5 KB` 1080p, `20.6 KB` 360p).
  - After patch: Both `ch0` (1920×1080 H.264 + AAC) and `ch1` (640×360 H.264 + AAC) stream continuously with **`0` stalls** during 20 s SD + 15 s HD simultaneous soak (even with dual-core MXUv3 NNA AI running at ~2–3 FPS), authenticated RTSP `:554/ch0` & `/ch1` return `RTSP/1.0 200 OK` with valid `sprop-parameter-sets`, VPU1 hardware JPEGs work on both `ch0` (`~231 KB`) and `ch1` (`~26 KB`), and PTS is strictly monotonic (`non_monotonic = 0`).

---

## 2. `Lu-Fi/open-tx-isp` (RC3 Reference Patch — Already Resolved on `next` `d5c20f833`)

- **Patch file:** `open-tx-isp-rc3-disable-rawinject-10mb-prealloc.patch`
- **Problem (in `v2026.11.07-rc3`):** `driver/t41/tx_isp_t41_rawinject.c` defaulted `rj_prealloc = 10 << 20`, unconditionally calling `dma_alloc_coherent(NULL, 10 MiB, ...)` at module load time (consuming a `16 MiB` buddy block on 128 MiB T41NQ boards).
- **Status:** Verified fixed upstream on `Lu-Fi/open-tx-isp` `next` (`d5c20f833`, where `rj_prealloc_mb` now defaults to `0`). Kept here for anyone pinning `v2026.11.07-rc3`.
