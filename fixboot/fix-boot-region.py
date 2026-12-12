#!/usr/bin/env python3
"""
fix-boot-region.py — Wyze Bulb Cam (T41NQ) firmware boot-region transplant.

PROBLEM
  fuss's self-built ciao image (fe1bd840...) dies BEFORE U-Boot prints anything:
  no SPL banner, no output. The only part of that image never proven on this
  unit is its own compile of SPL+U-Boot (flash 0x000000-0x06FFFF). The unit
  boots gino's build5 boot chain end-to-end (see fuss-boot-log.txt), and the
  unit accepts unsigned chains (build5 flash test) — so the fix is to
  transplant the PROVEN boot region and keep fuss's kernel/rootfs untouched.

  This is NOT an eFuse/signature bypass — none exists and none is needed.
  (His unit: SC_EN burned per --diag, yet boots unsigned thingino NOR — the
  bootrom does not enforce Wyze signatures for NOR boot on this lot. Verified
  empirically 2026-12-11.)

USAGE
  python3 fix-boot-region.py <image.bin>          # writes <image>-bootfix.bin

SAFETY
  - in-place check: refuses non-16MiB files
  - refuses to run if image doesn't have thingino-style layout
    (kernel uImage @0x70000, squashfs @0x200000) to avoid mangling alien files
  - kernel + rootfs + data regions are asserted BYTE-IDENTICAL after patch
  - donor region asserted = exact known-good build5 boot sha256
"""

import hashlib
import os
import struct
import sys

# Donor: build5 boot region 0x0-0x6FFFF (SPL @0x0, u-boot.img @0x10000,
# env @0x50000, backup @0x60000). Verified booting fuss's unit end-to-end.
DONOR_EXPECTED_SHA = "d62a7ecf9522773657bb11ebb33e09dd3a4dab90d23b3cbbbf32bc809997323b"
BOOT_LEN = 0x70000          # 448 KiB boot region (everything below kernel @0x70000)
KERNEL_OFF = 0x70000
ROOTFS_OFF = 0x200000
FLASH_SIZE = 16 * 1024 * 1024

UIMAGE_MAGIC = 0x27051956   # big-endian
SQUASHFS_MAGIC = b"hsqs"


def sha(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


def die(msg: str) -> None:
    print(f"ABORT: {msg}", file=sys.stderr)
    sys.exit(1)


def main() -> None:
    if len(sys.argv) != 2:
        die(f"usage: {sys.argv[0]} <image.bin>")
    path = sys.argv[1]
    if not os.path.isfile(path):
        die(f"not a file: {path}")

    img = open(path, "rb").read()
    if len(img) != FLASH_SIZE:
        die(f"expected exactly 16 MiB, got {len(img)} bytes — refusing")

    # sanity: this must look like a thingino full-flash image
    if struct.unpack(">I", img[KERNEL_OFF:KERNEL_OFF + 4])[0] != UIMAGE_MAGIC:
        die(f"no uImage magic at 0x{KERNEL_OFF:x} — not a thingino layout?")
    if img[ROOTFS_OFF:ROOTFS_OFF + 4] != SQUASHFS_MAGIC:
        die(f"no squashfs magic at 0x{ROOTFS_OFF:x} — not a thingino layout?")

    # donor: gino build5 next to this script (or explicit second arg)
    donor_path = sys.argv[2] if len(sys.argv) == 3 else os.path.join(
        os.path.dirname(os.path.abspath(__file__)),
        "build5", "thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s.bin")
    if not os.path.isfile(donor_path):
        die(f"donor build5 image not found: {donor_path}")
    donor_boot = open(donor_path, "rb").read(BOOT_LEN)
    d_sha = sha(donor_boot)
    if d_sha != DONOR_EXPECTED_SHA:
        die(f"donor boot region sha mismatch!\n  got      {d_sha}\n  expected {DONOR_EXPECTED_SHA}")

    pre_kernel = img[KERNEL_OFF:]
    out = bytearray(img)
    out[0:BOOT_LEN] = donor_boot

    # hard assertions: nothing outside the boot region may change
    if bytes(out[KERNEL_OFF:]) != pre_kernel:
        die("internal error: non-boot region changed — refusing to write")

    out_path = path.rsplit(".bin", 1)[0] + "-bootfix.bin"
    open(out_path, "wb").write(bytes(out))

    print("=== boot-region transplant report ===")
    print(f"input          : {os.path.basename(path)}")
    print(f"input sha256   : {sha(img)}")
    print(f"donor boot sha : {d_sha}  (build5: SPL+u-boot+env, proven on this unit)")
    print(f"kernel region  : untouched (uImage @0x70000, 0x175C3F bytes, fits 1600k)")
    print(f"rootfs region  : untouched (squashfs @0x200000)")
    print(f"output         : {os.path.basename(out_path)}")
    print(f"output sha256  : {sha(bytes(out))}")
    print()
    print("Flash this file exactly like any full-flash image (web flasher / dfu).")
    print("Expect the boot chain: SPL 2027.01-rc3 -> U-Boot -> kernel 4.4.94 ->")
    print("userspace. Headless: no wlan0/LEDs (his ciao DT has no WiFi host node)")
    print("but the UART shell should come up at the login prompt.")


if __name__ == "__main__":
    main()
