#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
usb_send.py — Send any file from Windows/Linux to Wyze Bulb Cam over USB COM port (no SD card or Wi-Fi needed).

Uses the on-camera `/usr/sbin/usb-recv` helper with base64 framing and SHA-256 verification.
Optionally triggers bootloader-safe application update (`wyze-app-flash`) right after transfer.

Examples:
  python tools/usb_send.py COM66 release/rootfs.squashfs /tmp/rootfs.squashfs
  python tools/usb_send.py COM66 release/thingino-wyze_bulbcam_t41nq_gc3003a_atbm6062s.bin /tmp/fw.bin --flash-app
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import shlex
import sys
import time
from pathlib import Path

import serial


def read_until(ser: serial.Serial, tokens: tuple[str, ...], timeout: float = 10.0) -> str:
    t0 = time.time()
    buf = ""
    while time.time() - t0 < timeout:
        chunk = ser.read(4096)
        if chunk:
            buf += chunk.decode("utf-8", errors="replace")
            if any(tok in buf for tok in tokens):
                return buf
        else:
            time.sleep(0.02)
    return buf


def main() -> None:
    ap = argparse.ArgumentParser(description="Send a file to Wyze Bulb Cam over USB/UART serial console (no SD card)")
    ap.add_argument("port", help="Serial port (e.g., COM66 or /dev/ttyACM0)")
    ap.add_argument("src", help="Local file path to send")
    ap.add_argument("dest", nargs="?", default=None, help="Destination path on camera (default: /tmp/<basename>)")
    ap.add_argument("--baud", type=int, default=115200, help="Baud rate (default: 115200)")
    ap.add_argument("--flash-app", action="store_true", help="Flash kernel/rootfs via wyze-app-flash (keeps bootloader untouched)")
    ap.add_argument("--wipe-data", action="store_true", help="With --flash-app, also overwrite data partition (still keeps bootloader)")
    args = ap.parse_args()

    src_p = Path(args.src)
    if not src_p.is_file():
        sys.exit(f"Source file not found: {src_p}")
    data = src_p.read_bytes()
    size = len(data)
    sha256 = hashlib.sha256(data).hexdigest()
    dest = args.dest or f"/tmp/{src_p.name}"

    print(f"[usb_send] {src_p.name} ({size:,} B, sha256={sha256[:16]}...) -> {args.port}:{dest}")
    ser = serial.Serial(args.port, args.baud, timeout=0.1, write_timeout=10.0)
    echo_disabled = False
    try:
        time.sleep(0.2)
        ser.reset_input_buffer()
        ser.write(b"\n")
        banner = read_until(ser, ("# ", "$ ", "login:"), timeout=3.0)
        if "login:" in banner and "# " not in banner:
            sys.exit(f"[usb_send] Serial console on {args.port} requires login (disable via Web UI Remote Access -> Serial Console Login or log in first).")

        q_dest = shlex.quote(dest)
        cmd = f"stty -echo 2>/dev/null; usb-recv {q_dest} {size} {sha256}; _r=$?; stty echo 2>/dev/null; [ $_r -eq 0 ]\n"
        ser.write(cmd.encode("utf-8"))
        echo_disabled = True
        ready = read_until(ser, ("\nUSB_RECV_READY", "USB_RECV_ERR", "not found"), timeout=5.0)
        if not any(ln.strip() == "USB_RECV_READY" for ln in ready.splitlines()):
            echo_disabled = False
            sys.exit(f"[usb_send] Camera did not enter receive mode:\n{ready.strip()}")

        t0 = time.time()
        chunk_raw = 6 * 1024  # multiple of 3 bytes (8 KiB base64) for smooth TTY flow
        sent = 0
        rx_err_buf = ""
        for off in range(0, size, chunk_raw):
            block = data[off:off + chunk_raw]
            b64 = base64.b64encode(block)
            # Wrap into 76-char lines so BusyBox awk/TTY line buffers never overflow
            lines = b"\n".join(b64[i:i + 76] for i in range(0, len(b64), 76)) + b"\n"
            ser.write(lines)
            ser.flush()
            if ser.in_waiting:
                rx_err_buf += ser.read(ser.in_waiting).decode("utf-8", errors="replace")
                if "USB_RECV_ERR" in rx_err_buf:
                    print()
                    echo_disabled = False
                    sys.exit(f"[usb_send] Camera aborted receive mid-transfer:\n{rx_err_buf.strip()}")
            sent += len(block)
            elapsed = max(time.time() - t0, 0.001)
            pct = (sent * 100.0 / size) if size else 100.0
            kbps = (sent / 1024.0) / elapsed
            print(f"\r  Sent {sent:,} / {size:,} B ({pct:5.1f}%) — {kbps:6.1f} KiB/s", end="", flush=True)

        ser.write(b"END_USB_RECV\n")
        ser.flush()
        print()

        res = rx_err_buf + read_until(ser, ("USB_RECV_OK", "USB_RECV_ERR"), timeout=30.0)
        echo_disabled = False
        if "USB_RECV_OK" not in res:
            sys.exit(f"[usb_send] Transfer verification failed:\n{res.strip()}")
        print(f"[OK] Verified on camera: {dest} (sha256={sha256})")

        if args.flash_app:
            flags = " --wipe-data" if args.wipe_data else ""
            print(f"[usb_send] Starting bootloader-safe update: wyze-app-flash flash {q_dest}{flags}")
            ser.write(f"wyze-app-flash flash {q_dest}{flags}\n".encode("utf-8"))
            t_end = time.time() + 180.0
            flash_buf = ""
            flash_ok = False
            saw_complete = False
            flash_failed = False
            while time.time() < t_end:
                try:
                    c = ser.read(4096)
                except serial.SerialException:
                    if saw_complete:
                        print("\n[OK] Camera disconnected to reboot after verified flash completion.")
                        flash_ok = True
                    else:
                        print("\n[WARN] Serial disconnected BEFORE 'App Update COMPLETE' marker; verify firmware after reconnect.")
                        flash_failed = True
                    break
                if c:
                    txt = c.decode("utf-8", errors="replace")
                    flash_buf += txt
                    sys.stdout.write(txt)
                    sys.stdout.flush()
                    if "App Update FAILED" in flash_buf or "ERROR: flashcp failed" in flash_buf or '"ok":false' in flash_buf:
                        flash_failed = True
                        break
                    if "App Update COMPLETE" in flash_buf:
                        saw_complete = True
                    if saw_complete and "Rebooting in 3s" in flash_buf:
                        flash_ok = True
                        break
                else:
                    time.sleep(0.05)
            if flash_failed:
                sys.exit("[usb_send] Firmware flash FAILED on camera (bootloader remains untouched).")
            if not flash_ok:
                sys.exit("[usb_send] Timed out waiting for camera flash completion / reboot.")
    finally:
        if echo_disabled:
            try:
                ser.write(b"\x03\nstty echo 2>/dev/null\n")
                ser.flush()
            except Exception:
                pass
        ser.close()


if __name__ == "__main__":
    main()
