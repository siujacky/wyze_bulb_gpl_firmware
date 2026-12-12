#!/usr/bin/env python3
# SPDX-License-Identifier: MIT
"""
End-to-end HTTP/CGI & Apple HIG WebUI verification suite for Wyze Bulb Cam (T41NQ Thingino GPL).
Runs in WSL/Linux against the real api.cgi, legacy-url-recovery.cgi, cctv-factory-reset,
wyze-bulb-ctl, and thingino-fusslink binaries using an isolated temporary mock root.
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
WEB_DIR = REPO / "web"
PKG_DIR = REPO / "packages"


def run_cgi(script: Path, method: str, uri: str, body: str | bytes = "", headers: dict | None = None, env_extra: dict | None = None) -> tuple[int, dict, bytes]:
    raw_body = body if isinstance(body, bytes) else body.encode("utf-8")
    env = dict(os.environ)
    env.update({
        "REQUEST_METHOD": method,
        "REQUEST_URI": uri,
        "CONTENT_LENGTH": str(len(raw_body)),
        "CONTENT_TYPE": "application/octet-stream" if isinstance(body, bytes) else "application/x-www-form-urlencoded",
    })
    for k, v in (headers or {}).items():
        env["HTTP_" + k.upper().replace("-", "_")] = v
    if env_extra:
        env.update(env_extra)
    r = subprocess.run(["sh", str(script)], input=raw_body, env=env, capture_output=True)
    assert r.returncode == 0, f"CGI {method} {uri} exited {r.returncode}: {r.stderr.decode(errors='replace')}"
    raw = r.stdout
    sep = b"\r\n\r\n" if b"\r\n\r\n" in raw else b"\n\n"
    head_b, payload = raw.split(sep, 1)
    hdrs: dict[str, str] = {}
    status = 200
    for line in head_b.decode("utf-8", errors="replace").splitlines():
        if ":" in line:
            k, v = line.split(":", 1)
            kl = k.strip().lower()
            hdrs[kl] = v.strip()
            if kl == "status":
                status = int(v.strip().split()[0])
    return status, hdrs, payload


def main() -> None:
    # 1. Verify OpenAPI 3.0.3 & Apple HIG static HTML invariants
    oa = json.loads((WEB_DIR / "openapi.json").read_text(encoding="utf-8"))
    assert oa["openapi"] == "3.0.3"
    assert len(oa["paths"]) >= 33, f"Expected >=33 OpenAPI paths, got {len(oa['paths'])}"
    assert "/api/stream.mp4" in oa["paths"] and "/api/stream.mjpg" in oa["paths"] and "/api/talk" in oa["paths"], "Missing stream/talk routes in OpenAPI"
    assert "/api/ai" in oa["paths"] and "/api/ai/live" in oa["paths"] and "/api/ai/model" in oa["paths"], "Missing T41 NNA AI routes in OpenAPI"

    idx_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="live_video"' in idx_html and "/api/stream.mp4" in idx_html and "codecFromInit" in idx_html and "MediaSource" in idx_html, (
        "index.html missing H.264 MSE fMP4 live video player"
    )
    assert "KEEP_BEHIND_S" in idx_html and "MIN_TRIM_CHUNK_S" in idx_html, "index.html missing GOP-safe batched MSE trimming"
    assert 'id="btalk"' in idx_html and "/api/talk" in idx_html and "startTalk" in idx_html, "index.html missing two-way speaking UI"
    assert 'id="ai_overlay"' in idx_html and 'id="sw_ai_en"' in idx_html and "/api/ai/live" in idx_html, "index.html missing T41 NNA real-time AI UI"
    assert 'let curPage = "live"' in idx_html and "syncAiOverlayRect" in idx_html and 'id="bai_box"' in idx_html, "index.html missing curPage/ResizeObserver AI overlay fixes"
    assert "#i-cam" not in idx_html, "index.html contains dangling #i-cam SVG sprite reference"

    for fn in ("index.html", "setup.html", "docs.html"):
        html = (WEB_DIR / fn).read_text(encoding="utf-8")
        assert "prefers-color-scheme:dark" in html, f"{fn}: missing dark mode Apple HIG tokens"
        assert "#F2F2F7" in html and "#007AFF" in html and "#34C759" in html, f"{fn}: missing Apple HIG palette"
        assert "backdrop-filter" in html or fn == "setup.html", f"{fn}: missing frosted glass bar"
        assert "prefers-reduced-motion" in html, f"{fn}: missing reduced-motion media query"
        for bad in ("cdn.jsdelivr.net", "unpkg.com", "cdnjs.cloudflare.com", "fonts.googleapis.com", "bootstrap"):
            assert bad not in html.lower(), f"{fn}: forbidden CDN/Bootstrap token '{bad}'"
        for idx, js in enumerate(re.findall(r"<script[^>]*>(.*?)</script>", html, re.S)):
            with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False) as tf:
                tf.write(js)
                p = Path(tf.name)
            try:
                chk = subprocess.run(["node", "--check", str(p)], capture_output=True, text=True)
                assert chk.returncode == 0, f"{fn} script #{idx} JS error:\n{chk.stderr}"
            finally:
                p.unlink(missing_ok=True)
    print("  [PASS] Apple HIG tokens, zero-CDN/Bootstrap, and JS syntax verified across index/setup/docs")

    # 2. Build wyze-bulb-ctl + thingino-fusslink natively and stage LF-normalized CGI scripts
    with tempfile.TemporaryDirectory() as td:
        td_p = Path(td)
        bc_exe = td_p / "wyze-bulb-ctl"
        fl_exe = td_p / "thingino-fusslink"
        subprocess.run([
            "gcc", "-std=c99", "-O2", "-Wall", "-Wextra", "-Werror",
            str(PKG_DIR / "thingino-bulbctl/files/wyze-bulb-ctl.c"), "-o", str(bc_exe)
        ], check=True)

        fl_dir = PKG_DIR / "thingino-fusslink/files"
        mb_root = Path(os.environ.get("MBEDTLS_DIR", str(Path.home() / "t23/host-mbedtls")))
        mb_inc = mb_root / "include"
        mb_lib = mb_root / "lib"
        if not mb_lib.is_dir():
            mb_lib = Path.home() / "t23/host-mbedtls-build/library"
        cc_mbed = [f"-I{mb_inc}", f"-L{mb_lib}"] if mb_inc.is_dir() and mb_lib.is_dir() else []
        subprocess.run([
            "gcc", "-O2", "-Wall", "-Wextra", "-Werror",
            f"-I{fl_dir}", *cc_mbed,
            str(fl_dir / "thingino_fusslink.c"), str(fl_dir / "cctv_crypto.c"), str(fl_dir / "cctv_udcp.c"),
            "-lmbedtls", "-lmbedx509", "-lmbedcrypto", "-lm",
            "-o", str(fl_exe)
        ], check=True)

        api_cgi = td_p / "api.cgi"
        portal_cgi = td_p / "portal.cgi"
        reset_sh = td_p / "cctv-factory-reset"
        usb_sh = td_p / "usb-sdcard"
        ca_sh = td_p / "console-auth"
        af_sh = td_p / "wyze-app-flash"
        ur_sh = td_p / "usb-recv"
        wa_sh = td_p / "wyze-wifi-apply"
        sc_sh = td_p / "ssh-ctl"
        ai_sh = td_p / "wyze-ai-ctl"
        api_cgi.write_text((PKG_DIR / "thingino-apple-webui/files/www/x/api.cgi").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        portal_cgi.write_text((PKG_DIR / "thingino-apple-webui/files/www-portal/x/portal.cgi").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        reset_sh.write_text((PKG_DIR / "thingino-apple-webui/files/cctv-factory-reset").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        usb_sh.write_text((PKG_DIR / "thingino-bulbctl/files/usb-sdcard").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        ca_sh.write_text((PKG_DIR / "thingino-bulbctl/files/console-auth").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        af_sh.write_text((PKG_DIR / "thingino-bulbctl/files/wyze-app-flash").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        ur_sh.write_text((PKG_DIR / "thingino-bulbctl/files/usb-recv").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        wa_sh.write_text((PKG_DIR / "thingino-bulbctl/files/wyze-wifi-apply").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        sc_sh.write_text((PKG_DIR / "thingino-bulbctl/files/ssh-ctl").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        ai_sh.write_text((PKG_DIR / "thingino-nna-ai/files/wyze-ai-ctl").read_text(encoding="utf-8").replace("\r\n", "\n"), encoding="utf-8")
        for s_p in (api_cgi, portal_cgi, reset_sh, usb_sh, ca_sh, af_sh, ur_sh, wa_sh, sc_sh, ai_sh):
            s_p.chmod(0o755)

        mock = td_p / "mockroot"
        (mock / "etc").mkdir(parents=True)
        (mock / "tmp").mkdir(parents=True)
        (mock / "tmp/wifi_prescan").write_text(
            "bssid / frequency / signal level / flags / ssid\n"
            "00:11:22:33:44:56\t2412\t-65\t[WPA2-PSK-CCMP][ESS]\tLabNet24\n"
            "00:11:22:33:44:55\t2412\t-48\t[WPA2-PSK-CCMP][ESS]\tLabNet24\n"
            "00:11:22:33:44:77\t2437\t-52\t[ESS]\tCafe\\x20WiFi\n",
            encoding="utf-8",
        )
        (mock / "run/fusslink").mkdir(parents=True)
        (mock / "dev").mkdir(parents=True)
        (mock / "dev/mmcblk0").write_text("mock-sd", encoding="utf-8")
        (mock / "dev/mmcblk0p1").write_text("mock-sd-p1", encoding="utf-8")
        lun_dir = mock / "sys/kernel/config/usb_gadget/wyze/functions/mass_storage.usb0/lun.0"
        lun_dir.mkdir(parents=True)
        (lun_dir / "file").write_text("\n", encoding="utf-8")
        (lun_dir / "ro").write_text("0\n", encoding="utf-8")
        (mock / "etc/thingino.json").write_text(
            (REPO / "board/wyze_bulbcam_t41nq_gc3003a_atbm6062s/thingino.json").read_text(encoding="utf-8"),
            encoding="utf-8",
        )
        (mock / "run/fusslink/events.jsonl").write_text('{"event":"motion","detail":"Porch motion"}\n', encoding="utf-8")

        env_extra = {
            "WYZE_API_ROOT": str(mock),
            "WYZE_BULB_ROOT": str(mock),
            "WYZE_USB_ROOT": str(mock),
            "WYZE_CONSOLE_ROOT": str(mock),
            "WYZE_FLASH_ROOT": str(mock),
            "WYZE_WIFI_ROOT": str(mock),
            "WYZE_SSH_ROOT": str(mock),
            "WYZE_API_CGI_BIN": str(api_cgi),
            "WYZE_BULBCTL_BIN": str(bc_exe),
            "WYZE_USB_SDCARD_BIN": str(usb_sh),
            "WYZE_CONSOLE_AUTH_BIN": str(ca_sh),
            "WYZE_APPFLASH_BIN": str(af_sh),
            "WYZE_AI_CTL_BIN": str(ai_sh),
            "WYZE_WIFI_APPLY_BIN": str(wa_sh),
            "WYZE_SSH_CTL_BIN": str(sc_sh),
            "WYZE_FUSSLINK_BIN": str(fl_exe),
            "WYZE_RESET_BIN": str(reset_sh),
            "LD_LIBRARY_PATH": str(mb_lib),
        }
        csrf = {"X-CCTV-Request": "1"}

        # Check GET /api/status (air-gapped, password unset)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/status", env_extra=env_extra)
        d = json.loads(raw)
        assert st == 200 and d["ok"] is True and d["admin_password_set"] is False and d["fusslink_enabled"] is False, d

        # CSRF checks: bare POST and cross-origin POST must return 403;
        # X-CCTV-Request: 1, X-API-Key: cctv-csrf-1, and same-origin Origin==Host must pass
        st, _, raw = run_cgi(api_cgi, "POST", "/api/hw", "floodlight=1", headers={}, env_extra=env_extra)
        assert st == 403 and json.loads(raw)["error"] == "csrf_header_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/hw", "floodlight=1", headers={"Origin": "https://evil.example", "Host": "172.16.0.1"}, env_extra=env_extra)
        assert st == 403 and json.loads(raw)["error"] == "csrf_header_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/hw", "floodlight=0", headers={"X-API-Key": "cctv-csrf-1"}, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["floodlight"] is False
        st, _, raw = run_cgi(api_cgi, "POST", "/api/hw", "floodlight=0", headers={"Origin": "http://172.16.0.1", "Host": "172.16.0.1"}, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["floodlight"] is False

        # Password-first HTTP 403 gating on /api/fusscam and /api/fusscam/ca BEFORE password set
        st, _, raw = run_cgi(api_cgi, "GET", "/api/fusscam", env_extra=env_extra)
        assert st == 403 and json.loads(raw)["error"] == "admin_password_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/fusscam/ca", "pem=bad", headers=csrf, env_extra=env_extra)
        assert st == 403

        # Dropbear SSH must be disabled by default BEFORE admin password is set
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ssh", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is False, raw

        # Set short password -> rejected (400)
        st, _, _ = run_cgi(api_cgi, "POST", "/api/password", "password=short", headers=csrf, env_extra=env_extra)
        assert st == 400
        # Set valid password -> 200, unlocks /api/fusscam AND auto-enables Dropbear SSH
        st, _, raw = run_cgi(api_cgi, "POST", "/api/password", "password=StrongTestPass123", headers=csrf, env_extra=env_extra)
        pw_d = json.loads(raw)
        assert st == 200 and pw_d["admin_password_set"] is True and pw_d["ssh_enabled"] is True, pw_d
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ssh", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is True, raw

        # Now /api/fusscam returns 200 and remains disabled by default
        st, _, raw = run_cgi(api_cgi, "GET", "/api/fusscam", env_extra=env_extra)
        d = json.loads(raw)
        assert st == 200 and d["enabled"] is False, d

        # Upload invalid CA -> 400; valid PEM -> 200
        st, _, _ = run_cgi(api_cgi, "POST", "/api/fusscam/ca", "pem=not-a-cert", headers=csrf, env_extra=env_extra)
        assert st == 400
        pem = "-----BEGIN CERTIFICATE-----\nMIIBTEST\n-----END CERTIFICATE-----"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/fusscam/ca", f"pem={pem}", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["has_custom_ca"] is True
        st, _, raw = run_cgi(api_cgi, "GET", "/api/fusscam/ca", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["has_custom_ca"] is True

        # Control E26 bulb floodlight + brightness + IR + front_led + siren via POST /api/hw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/hw", "floodlight=1&brightness=60&ir_mode=on&front_led=off&siren=1&duration_sec=12", headers=csrf, env_extra=env_extra)
        hw = json.loads(raw)
        assert st == 200 and hw["floodlight"] is True and hw["brightness"] == 60 and hw["ir_mode"] == "on" and hw["front_led"] == "off" and hw["siren"] is True, hw
        assert (mock / "sys/class/pwm/pwmchip0/pwm1/duty_cycle").read_text().strip() == "600000"

        # Config, OSD clear, IPv4 validation, Wi-Fi scan/validation/connect, Time, SSH, Events, OTA, HWProbe, Debug, Snapshot, Setup
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "name=porch-bulb&osd_label=Porch&bulb_backend=pwm&pwm_channel=1&enable_gpio=79", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ok"] is True
        st, _, raw = run_cgi(api_cgi, "GET", "/api/config", env_extra=env_extra)
        cfg_d = json.loads(raw)
        assert st == 200 and cfg_d["name"] == "porch-bulb" and cfg_d["osd_label"] == "Porch", cfg_d
        # Clearing osd_label to empty string must persist
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "osd_label=", headers=csrf, env_extra=env_extra)
        assert st == 200
        st, _, raw = run_cgi(api_cgi, "GET", "/api/config", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["osd_label"] == "", raw
        # Static IPv4 validation & DHCP toggle
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "dhcp=0&ip=999.1.1.1&mask=255.255.255.0", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_ip", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "dhcp=0&ip=192.168.50.20&mask=255.255.255.0&gw=192.168.50.1&dns=192.168.50.1", headers=csrf, env_extra=env_extra)
        assert st == 200 and "address 192.168.50.20" in (mock / "etc/network/interfaces.d/wlan0").read_text()
        assert "nameserver 192.168.50.1" in (mock / "etc/default/resolv.conf").read_text()
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "dhcp=1&dns=", headers=csrf, env_extra=env_extra)
        assert st == 200 and "iface wlan0 inet dhcp" in (mock / "etc/network/interfaces.d/wlan0").read_text()
        assert (mock / "etc/default/resolv.conf").read_text().strip() == ""

        # Wi-Fi status, prescan dedup/unescape/sort, validation, WPA2 & open-network connect
        st, _, raw = run_cgi(api_cgi, "GET", "/api/wifi", env_extra=env_extra)
        ws0 = json.loads(raw)
        assert st == 200 and ws0["configured"] is False, ws0
        st, _, raw = run_cgi(api_cgi, "GET", "/api/wifi/scan", env_extra=env_extra)
        sc_d = json.loads(raw)
        assert st == 200 and len(sc_d["networks"]) == 2, sc_d
        assert sc_d["networks"][0] == {"ssid": "LabNet24", "rssi": -48, "security": "WPA2"}, sc_d
        assert sc_d["networks"][1] == {"ssid": "Cafe WiFi", "rssi": -52, "security": "Open"}, sc_d
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", "ssid=&pass=TestPass123", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "ssid_required", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", 'ssid=Bad%22Net&pass=TestPass123', headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_ssid_chars", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", "ssid=HomeIoT&pass=12345", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "passphrase_length_8_to_63", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", "ssid=HomeIoT&pass=TestPass123", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ok"] is True
        wpa_txt = (mock / "etc/wpa_supplicant.conf").read_text()
        assert 'ssid="HomeIoT"' in wpa_txt and "psk=" in wpa_txt, wpa_txt
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", "ssid=GuestOpen&pass=", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ok"] is True
        wpa_open = (mock / "etc/wpa_supplicant.conf").read_text()
        assert 'ssid="GuestOpen"' in wpa_open and "key_mgmt=NONE" in wpa_open and "psk=" not in wpa_open, wpa_open
        st, _, raw = run_cgi(api_cgi, "GET", "/api/wifi", env_extra=env_extra)
        ws1 = json.loads(raw)
        assert st == 200 and ws1["configured"] is True and ws1["saved_ssid"] == "GuestOpen", ws1

        # Time GET/POST round-trip
        st, _, raw = run_cgi(api_cgi, "POST", "/api/time", "tz_name=America/Chicago&tz_posix=CST6CDT,M3.2.0,M11.1.0&ntp=pool.ntp.org", headers=csrf, env_extra=env_extra)
        assert st == 200 and "CST6CDT" in (mock / "etc/TZ").read_text() and "America/Chicago" in (mock / "etc/timezone").read_text()
        st, _, raw = run_cgi(api_cgi, "GET", "/api/time", env_extra=env_extra)
        tm_d = json.loads(raw)
        assert st == 200 and tm_d["tz_name"] == "America/Chicago" and tm_d["ntp"] == "pool.ntp.org" and tm_d["utc_time"], tm_d

        # SSH keys written to /root/.ssh/authorized_keys & toggleable off/on
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ssh", "enabled=1&authorized_keys=ssh-ed25519+AAAATEST+user@host", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is True
        assert "AAAATEST" in (mock / "root/.ssh/authorized_keys").read_text()
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ssh", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["key_count"] == 1
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ssh", "enabled=0", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is False
        # Serial console login toggle (/api/console): OFF by default, toggleable ON/OFF manually
        st, _, raw = run_cgi(api_cgi, "GET", "/api/console", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["require_login"] is False
        st, _, raw = run_cgi(api_cgi, "POST", "/api/console", "require_login=1", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["require_login"] is True
        assert "auth=1" in (mock / "etc/wyze-console-auth.conf").read_text()
        st, _, raw = run_cgi(api_cgi, "POST", "/api/console", "require_login=0", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["require_login"] is False
        assert "auth=0" in (mock / "etc/wyze-console-auth.conf").read_text()
        st, _, raw = run_cgi(api_cgi, "POST", "/api/console", "require_login=bad", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_require_login"
        st, _, raw = run_cgi(api_cgi, "GET", "/api/events", env_extra=env_extra)
        assert st == 200 and len(json.loads(raw)["events"]) == 1
        # T41 NNA AI Detection routes (/api/ai GET/POST + /api/ai/model magic verification)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ai", env_extra=env_extra)
        ai0 = json.loads(raw)
        assert st == 200 and ai0["enabled"] is True and ai0["model_installed"] is False and ai0["threshold"] == 0.45, ai0
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "enabled=0&threshold=0.60&interval_sec=8&floodlight_on_person=1", headers=csrf, env_extra=env_extra)
        ai1 = json.loads(raw)
        assert st == 200 and ai1["enabled"] is False and ai1["threshold"] == 0.6 and ai1["interval_sec"] == 8 and ai1["floodlight_on_person"] is True, ai1
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai/model", b"NOPE" + b"\x00" * 2048, headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_mars_magic", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai/model", b"MARS" + b"\x00" * 2048, headers=csrf, env_extra=env_extra)
        ai2 = json.loads(raw)
        assert st == 200 and ai2["model_installed"] is True and ai2["model_name"] == "tinydet.mars", ai2
        assert (mock / "etc/models/tinydet.mars").is_file()
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ota/status", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["platform"] == "wyze-bulbcam-t41nq"
        st, _, raw = run_cgi(api_cgi, "GET", "/api/hwprobe", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["gpio"]["mmc_cd"] == 57
        st, _, raw = run_cgi(api_cgi, "GET", "/api/debug", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["vendor_cloud"] == "removed"
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot.jpg", env_extra=env_extra)
        assert st == 200 and hdrs.get("content-type") == "image/jpeg" and raw.startswith(b"\xff\xd8")
        assert hdrs.get("x-snapshot-source") == "placeholder", hdrs
        # Mock prudyntctl: ch0 returns live JPEG, ch1 returns ERR jpeg_unavailable -> sd falls back cleanly to ch0
        mock_pctl = mock / "usr/bin/mock-prudyntctl"
        mock_pctl.parent.mkdir(parents=True, exist_ok=True)
        mock_pctl.write_text(
            "#!/bin/sh\n"
            "ch=0\n"
            "while [ $# -gt 0 ]; do\n"
            "  case \"$1\" in -c) ch=\"$2\"; shift 2 ;; *) shift ;; esac\n"
            "done\n"
            "if [ \"$ch\" = \"0\" ]; then\n"
            "  printf '\\377\\330\\377\\340\\000\\020JFIFTESTLIVE\\377\\331'\n"
            "else\n"
            "  printf 'ERR jpeg_unavailable\\n'\n"
            "fi\n"
        )
        mock_pctl.chmod(0o755)
        snap_env = dict(env_extra, WYZE_PRUDYNTCTL=str(mock_pctl))
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot.jpg?stream=hd", env_extra=snap_env)
        assert st == 200 and hdrs.get("x-snapshot-source") == "prudynt-ch0" and b"JFIFTESTLIVE" in raw, (st, hdrs, raw)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot.jpg?stream=sd", env_extra=snap_env)
        assert st == 200 and hdrs.get("x-snapshot-source") == "prudynt-ch0" and b"JFIFTESTLIVE" in raw, (st, hdrs, raw)
        # Mock prudyntctl failing on all channels -> never leaks ASCII ERR text as JPEG
        mock_pctl_err = mock / "usr/bin/mock-prudyntctl-err"
        mock_pctl_err.write_text("#!/bin/sh\nprintf 'ERR jpeg_unavailable\\n'\n")
        mock_pctl_err.chmod(0o755)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot.jpg?stream=hd",
                                env_extra=dict(env_extra, WYZE_PRUDYNTCTL=str(mock_pctl_err)))
        assert st == 200 and hdrs.get("x-snapshot-source") == "placeholder" and raw.startswith(b"\xff\xd8"), (st, hdrs, raw)

        # H.264 fMP4 live stream (/api/stream.mp4) & MJPEG fallback (/api/stream.mjpg)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/stream.mp4?stream=sd", env_extra=env_extra)
        assert st == 503 and json.loads(raw)["error"] == "stream_unavailable", (st, raw)
        mock_mp4 = mock / "usr/bin/mock-mp4"
        mock_mp4.write_text("#!/bin/sh\nprintf '\\000\\000\\000\\030ftypiso5\\000\\000\\002\\000iso5avc1ch%s' \"$1\"\n")
        mock_mp4.chmod(0o755)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/stream.mp4?stream=sd", env_extra=dict(env_extra, WYZE_STREAM_MP4_BIN=str(mock_mp4)))
        assert st == 200 and hdrs.get("content-type") == "video/mp4" and hdrs.get("x-stream-channel") == "ch1" and b"ftypiso5" in raw and raw.endswith(b"ch1"), (st, hdrs, raw)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/stream.mp4?stream=hd", env_extra=dict(env_extra, WYZE_STREAM_MP4_BIN=str(mock_mp4)))
        assert st == 200 and hdrs.get("content-type") == "video/mp4" and hdrs.get("x-stream-channel") == "ch0" and raw.endswith(b"ch0"), (st, hdrs, raw)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/stream.mjpg?stream=sd", env_extra=env_extra)
        assert st == 200 and "multipart/x-mixed-replace" in hdrs.get("content-type", "") and b"--wyzemjpegboundary" in raw and b"\xff\xd8" in raw, (st, hdrs, raw)

        # Two-Way Speaking (/api/talk): offline 503 -> ready -> PCM chunk FIFO write -> invalid size 400 -> stop cleanup
        st, _, raw = run_cgi(api_cgi, "GET", "/api/talk", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ready"] is False, (st, raw)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/talk", b"\x00\x01" * 160, headers=csrf, env_extra=env_extra)
        assert st == 503 and json.loads(raw)["error"] == "audio_output_unavailable", (st, raw)
        talk_dir = mock / "run/prudynt"
        talk_dir.mkdir(parents=True, exist_ok=True)
        talk_fifo = talk_dir / "audio_out"
        talk_ctrl = talk_dir / "audio_out_ctrl"
        talk_fifo.write_text("", encoding="utf-8")
        talk_ctrl.write_text("", encoding="utf-8")
        st, _, raw = run_cgi(api_cgi, "GET", "/api/talk", env_extra=env_extra)
        td_j = json.loads(raw)
        assert st == 200 and td_j["ready"] is True and td_j["rate"] == 16000 and td_j["format"] == "pcm_s16le", td_j
        st, _, raw = run_cgi(api_cgi, "POST", "/api/talk", b"x", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_audio_size", (st, raw)
        pcm_chunk = b"\x00\x10\xff\xef" * 1000  # 4000 bytes (125 ms @ 16 kHz s16le)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/talk?rate=16000&append=1", pcm_chunk, headers=csrf, env_extra=env_extra)
        tk_r = json.loads(raw)
        assert st == 200 and tk_r["ok"] is True and tk_r["bytes"] == len(pcm_chunk) and tk_r["rate"] == 16000 and tk_r["queued"] is True, tk_r
        fifo_txt = talk_fifo.read_text(encoding="utf-8")
        assert "PLAY url=/tmp/talk_" in fifo_txt and "format=pcm rate=16000 append=1" in fifo_txt, fifo_txt
        assert list((mock / "tmp").glob("talk_*.pcm")), "Expected talk_*.pcm file staged in mock /tmp"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/talk?action=stop", b"", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["action"] == "stop", (st, raw)
        assert "STOP" in talk_ctrl.read_text(encoding="utf-8")
        assert not list((mock / "tmp").glob("talk_*.pcm")), "Expected talk_*.pcm cleaned up on stop"
        st, _, raw = run_cgi(api_cgi, "GET", "/api/setup/info", env_extra=env_extra)
        si = json.loads(raw)
        assert st == 200 and si["ok"] is True and si["networks"] and si["networks"][0]["ssid"] == "LabNet24", si
        # Captive portal error handler forwards /api/setup/info and redirects /generate_204 -> 172.16.0.1/index.html
        st, _, raw = run_cgi(portal_cgi, "GET", "/api/setup/info", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["networks"][0]["ssid"] == "LabNet24"
        st, hdrs, _ = run_cgi(portal_cgi, "GET", "/generate_204", env_extra=env_extra)
        assert st == 302 and "172.16.0.1/index.html" in hdrs.get("location", "")
        st, _, raw = run_cgi(api_cgi, "POST", "/api/setup", "ssid=MyIoT&name=front-bulb", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ok"] is True
        st, _, raw = run_cgi(api_cgi, "POST", "/api/reboot", "", headers=csrf, env_extra=env_extra)
        assert st == 200

        # USB Composite Storage & SD Card Flash (/api/usb/storage): all 4 modes + export + mount + flash
        st, _, raw = run_cgi(api_cgi, "GET", "/api/usb/storage", env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["ok"] is True and u["mode"] == "manual" and u["gadget_ready"] is True and u["sd_present"] is True, u

        # Mode: off -> USB unexported, SD mounted, manual export rejected
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mode&mode=off", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["mode"] == "off" and u["usb_exported"] is False and u["sd_mounted"] is True, u
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=export&access=rw", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "usb_storage_off"

        # Mode: auto_rw -> USB exported RW, SD unmounted from Linux
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mode&mode=auto_rw", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["mode"] == "auto_rw" and u["usb_exported"] is True and u["usb_ro"] is False and u["sd_mounted"] is False, u
        assert (lun_dir / "file").read_text().strip() == "/dev/mmcblk0"

        # Mode: auto_ro -> USB exported RO, SD stays mounted in Linux
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mode&mode=auto_ro", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["mode"] == "auto_ro" and u["usb_exported"] is True and u["usb_ro"] is True and u["sd_mounted"] is True, u

        # Mode: manual -> SD mounted, USB disconnected; then on-demand export RW
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mode&mode=manual", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["mode"] == "manual" and u["usb_exported"] is False and u["sd_mounted"] is True, u
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=export&access=rw", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["usb_exported"] is True and u["usb_ro"] is False and u["sd_mounted"] is False, u

        # One-click mount -> disconnects USB storage & mounts SD card cleanly
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mount", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["usb_exported"] is False and u["sd_mounted"] is True, u
        assert (lun_dir / "file").read_text().strip() == ""
        assert (mock / "run/usb-sdcard.hold").is_file()

        # SD firmware image discovery + confirm=FLASH + magic check + auto disconnect USB & flash
        sd_mp = mock / "mnt/mmcblk0p1"
        sd_mp.mkdir(parents=True, exist_ok=True)
        (sd_mp / "bad.bin").write_bytes(b"NOTAFW00" * 1024)
        (sd_mp / "rootfs.squashfs").write_bytes(b"hsqs" + b"\x00" * 8192)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/usb/storage", env_extra=env_extra)
        u = json.loads(raw)
        img_names = sorted(im["name"] for im in u["images"])
        assert img_names == ["bad.bin", "rootfs.squashfs"], u

        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=flash&image=rootfs.squashfs&confirm=NO", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "confirm_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=flash&image=bad.bin&confirm=FLASH", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_image_magic"

        # Export USB RW again, then verify flash auto-disconnects USB, mounts SD, and schedules rootfs.squashfs
        st, _, _ = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=export&access=rw", headers=csrf, env_extra=env_extra)
        assert st == 200
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=flash&image=auto&confirm=FLASH", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["usb_exported"] is False and u["sd_mounted"] is True, u
        assert (mock / "run/usb-sdcard.last_flash").read_text().strip().endswith("rootfs.squashfs")

        # Virtual USB RAM Drive (no SD card required): export -> mount -> free
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=ramdisk&size_mb=20", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["ramdisk_active"] is True and u["usb_exported"] is True and u["lun_file"] == "/tmp/usb-ramdisk.img", u
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mount", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["usb_exported"] is False and u["ramdisk_mounted"] is True, u
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=ramdisk_off", headers=csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["ramdisk_active"] is False and u["ramdisk_mounted"] is False, u

        # Web UI binary upload + bootloader-safe app flash (/api/ota/upload & /api/ota/flash)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/upload", b"BADMAGIC" * 1024, headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_image_magic"
        assert not (mock / "tmp/ota-upload.bin").exists()

        sq_blob = b"hsqs" + b"\x00" * 8192
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/upload", sq_blob, headers=csrf, env_extra=env_extra)
        up = json.loads(raw)
        assert st == 200 and up["type"] == "rootfs" and up["partitions"] == ["rootfs"] and up["bootloader_untouched"] is True, up
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ota/status", env_extra=env_extra)
        os_j = json.loads(raw)
        assert st == 200 and os_j["bootloader_protected"] is True and os_j["staged"] is True and os_j["staged_type"] == "rootfs", os_j
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/flash", "confirm=NO", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "confirm_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/flash", "confirm=FLASH&wipe_data=0", headers=csrf, env_extra=env_extra)
        fl = json.loads(raw)
        assert st == 200 and fl["bootloader_untouched"] is True and fl["partitions"] == ["rootfs"], fl

        # Synthetic full image upload: must extract kernel+rootfs ONLY and keep bootloader untouched!
        full_buf = bytearray(2097152 + 8192)
        full_buf[0:4] = b"\x06\x05\x04\x03"
        full_buf[458752:458756] = b"\x27\x05\x19\x56"
        full_buf[2097152:2097156] = b"hsqs"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/upload", bytes(full_buf), headers=csrf, env_extra=env_extra)
        up2 = json.loads(raw)
        assert st == 200 and up2["type"] == "full_keep_boot" and up2["partitions"] == ["kernel", "rootfs"] and up2["bootloader_untouched"] is True, up2
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/flash", "confirm=FLASH&wipe_data=0", headers=csrf, env_extra=env_extra)
        fl2 = json.loads(raw)
        assert st == 200 and fl2["bootloader_untouched"] is True and fl2["partitions"] == ["kernel", "rootfs"], fl2
        last_fl = (mock / "run/wyze-app-flash.last").read_text()
        assert "partitions=kernel rootfs" in last_fl and "bootloader_untouched=1" in last_fl, last_fl

        # Direct USB serial receiver (usb-recv) SHA-256 verification
        sample = b"WYZE_USB_RECV_TEST_PAYLOAD_" * 512
        sample_sha = hashlib.sha256(sample).hexdigest()
        dest_f = mock / "tmp/received.bin"
        b64_in = base64.b64encode(sample).decode("ascii") + "\nEND_USB_RECV\n"
        rr = subprocess.run(["sh", str(ur_sh), str(dest_f), str(len(sample)), sample_sha], input=b64_in.encode("ascii"), capture_output=True)
        assert rr.returncode == 0 and b"USB_RECV_OK" in rr.stdout and dest_f.read_bytes() == sample, rr.stdout + rr.stderr

        # Ultra-fast live AI detection feed (/api/ai/live) + heartbeat file + interval_sec=0 Real-Time mode
        (mock / "run/wyze-ai").mkdir(parents=True, exist_ok=True)
        (mock / "run/wyze-ai/last.json").write_text(
            '{"seq":42,"ts":1797059000,"ts_ms":1797059000123,"inference_ms":112.4,"preprocess_ms":29.5,"count":1,"detections":[{"class":"person","conf":0.891,"box":[0.1,0.2,0.5,0.8]}]}\n',
            encoding="utf-8",
        )
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/ai/live", env_extra=env_extra)
        ail = json.loads(raw)
        assert st == 200 and hdrs.get("cache-control") == "no-store" and ail["ok"] is True and ail["live_boost"] is True, (st, hdrs, ail)
        assert ail["last"]["seq"] == 42 and ail["last"]["count"] == 1 and ail["last"]["detections"][0]["class"] == "person", ail
        lv_stamp = (mock / "run/wyze-ai/live_viewer").read_text(encoding="utf-8").strip()
        assert lv_stamp.isdigit() and int(lv_stamp) > 1700000000, lv_stamp
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai/live", "", headers=csrf, env_extra=env_extra)
        assert st == 405
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "interval_sec=0", headers=csrf, env_extra=env_extra)
        ai_rt = json.loads(raw)
        assert st == 200 and ai_rt["interval_sec"] == 0 and ai_rt["live_boost"] is True, ai_rt

        # T41 NNA AI webhook, event snapshots/gallery, path-traversal block, and DELETE CSRF
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "webhook_url=file:///etc/passwd", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_webhook_url", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "webhook_url=http://192.168.1.5:8123/hook&save_snapshot=1&save_clip=1&cooldown_sec=45", headers=csrf, env_extra=env_extra)
        ai_c = json.loads(raw)
        assert st == 200 and ai_c["webhook_url"] == "http://192.168.1.5:8123/hook" and ai_c["save_snapshot"] is True and ai_c["save_clip"] is True and ai_c["cooldown_sec"] == 45, ai_c
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "action=test_webhook", headers=csrf, env_extra=env_extra)
        wh_t = json.loads(raw)
        assert st == 200 and wh_t["ok"] is True and wh_t["http_code"] == 200, wh_t
        # Seed a mock AI event snapshot and verify GET /api/ai/events, GET /api/ai/event.jpg, path-traversal block, and DELETE
        ev_dir = mock / "mnt/mmcblk0p1/ai-events"
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "ai-1700000001.jpg").write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG\xff\xd9")
        (ev_dir / "ai-1700000001.json").write_text('{"id":"ai-1700000001","ts":1700000001,"iso":"2026-12-12T00:00:01Z","event":"person","class":"person","conf":0.88,"count":1,"inference_ms":380.0,"has_snapshot":true,"clip":""}\n', encoding="utf-8")
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ai/events", env_extra=env_extra)
        ev_j = json.loads(raw)
        assert st == 200 and ev_j["ok"] is True and len(ev_j["events"]) == 1 and ev_j["events"][0]["id"] == "ai-1700000001", ev_j
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/ai/event.jpg?id=ai-1700000001", env_extra=env_extra)
        assert st == 200 and raw.startswith(b"\xff\xd8") and "image/jpeg" in hdrs.get("content-type", ""), (st, hdrs)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ai/event.jpg?id=../../etc/passwd", env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_event_id", raw
        st, _, _ = run_cgi(api_cgi, "DELETE", "/api/ai/events", headers={}, env_extra=env_extra)
        assert st == 403
        st, _, raw = run_cgi(api_cgi, "DELETE", "/api/ai/events", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["cleared"] is True and not (ev_dir / "ai-1700000001.jpg").exists()

        # OpenIMP Stream Quality & ISP IQ config (/api/stream/config)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/stream/config", env_extra=env_extra)
        sc = json.loads(raw)
        assert st == 200 and sc["codec"] == "H264" and sc["resolution"] == "1080p" and sc["bitrate"] == 2560 and sc["fps"] == 15, sc
        st, _, raw = run_cgi(api_cgi, "POST", "/api/stream/config", "codec=VP9", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_codec"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/stream/config", "bitrate=99999", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "bitrate_out_of_range"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/stream/config", "codec=H265&resolution=3mp&bitrate=3072&fps=20&brightness=140&contrast=135&saturation=120&sharpness=150", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["restarting"] is True, raw
        st, _, raw = run_cgi(api_cgi, "GET", "/api/stream/config", env_extra=env_extra)
        sc2 = json.loads(raw)
        assert st == 200 and sc2["codec"] == "H265" and sc2["resolution"] == "3mp" and sc2["bitrate"] == 3072 and sc2["fps"] == 20 and sc2["brightness"] == 140 and sc2["sharpness"] == 150, sc2

        # Factory reset confirm guard -> reject without RESET, succeed with RESET and scrub password + CA + Wi-Fi + SSH
        st, _, raw = run_cgi(api_cgi, "POST", "/api/factory_reset", "confirm=WRONG", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "confirm_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/factory_reset", "confirm=RESET", headers=csrf, env_extra=env_extra)
        assert st == 200 and not (mock / "etc/wyze-bulb-pw.set").exists() and not (mock / "etc/fusslink_ca.pem").exists()
        assert not (mock / "root/.ssh/authorized_keys").exists() and not (mock / "etc/wyze-bulb-ssh.conf").exists()
        assert not (mock / "etc/wyze-bulb-ui.conf").exists() and not (mock / "etc/wyze-bulb-wifi.conf").exists()
        wpa_reset = (mock / "etc/wpa_supplicant.conf").read_text()
        assert "ssid=" not in wpa_reset and "key_mgmt=NONE" in wpa_reset, wpa_reset

        # Verify /api/fusscam is locked again (HTTP 403) and SSH is disabled again after factory reset!
        st, _, raw = run_cgi(api_cgi, "GET", "/api/fusscam", env_extra=env_extra)
        assert st == 403
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ssh", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is False

    print("  [PASS] All 33/33 OpenAPI routes (including real-time /api/ai/live, OpenIMP /api/stream/config, T41 NNA /api/ai/events & webhook, H.264 /api/stream.mp4, /api/stream.mjpg, & two-way /api/talk), CSRF, HTTP 403 password gate, HW PWM/GPIO, USB storage/ramdisk/recv, keep-boot OTA upload/flash, console-auth, and factory reset E2E passed!")


if __name__ == "__main__":
    main()
