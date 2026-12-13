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
import struct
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
    assert len(oa["paths"]) >= 36, f"Expected >=36 OpenAPI paths, got {len(oa['paths'])}"
    assert "/api/stream.mp4" in oa["paths"] and "/api/stream.mjpg" in oa["paths"] and "/api/talk" in oa["paths"], "Missing stream/talk routes in OpenAPI"
    assert "/api/ai" in oa["paths"] and "/api/ai/live" in oa["paths"] and "/api/ai/model" in oa["paths"], "Missing T41 NNA AI routes in OpenAPI"
    assert "/api/rtsp" in oa["paths"] and "/api/onvif" in oa["paths"] and "/api/snapshot" in oa["paths"] and "/api/auth" in oa["paths"], "Missing /api/rtsp, /api/onvif, /api/auth, or /api/snapshot in OpenAPI"
    assert "BasicAuth" in oa.get("components", {}).get("securitySchemes", {}), "Missing BasicAuth securityScheme in OpenAPI"
    assert oa.get("security") == [{"BasicAuth": []}], "Missing top-level security in OpenAPI"
    ev_jpg_params = oa["paths"]["/api/ai/event.jpg"]["get"].get("parameters", [])
    assert any(p["name"] == "id" and p.get("required") is True for p in ev_jpg_params), ev_jpg_params
    assert "application/octet-stream" in oa["paths"]["/api/ota/upload"]["post"].get("requestBody", {}).get("content", {}), "Missing binary requestBody on /api/ota/upload"
    assert "application/octet-stream" in oa["paths"]["/api/ai/model"]["post"].get("requestBody", {}).get("content", {}), "Missing binary requestBody on /api/ai/model"
    assert "application/octet-stream" in oa["paths"]["/api/talk"]["post"].get("requestBody", {}).get("content", {}), "Missing binary requestBody on /api/talk"
    assert "full" not in oa["paths"]["/api/usb/storage"]["post"]["requestBody"]["content"]["application/x-www-form-urlencoded"]["schema"]["properties"], "Web UI OpenAPI must not expose --full"

    idx_html = (WEB_DIR / "index.html").read_text(encoding="utf-8")
    assert 'id="live_video"' in idx_html and "/api/stream.mp4" in idx_html and "codecFromInit" in idx_html and "MediaSource" in idx_html, (
        "index.html missing H.264 MSE fMP4 live video player"
    )
    assert "hvc1." in idx_html and "handle401" in idx_html and "appUrl(" in idx_html and "talkSession" in idx_html and "sshKeysDirty" in idx_html, (
        "index.html missing H.265 codecFromInit / handle401 / appUrl / talkSession / sshKeysDirty fixes"
    )
    assert "KEEP_BEHIND_S" in idx_html and "MIN_TRIM_CHUNK_S" in idx_html, "index.html missing GOP-safe batched MSE trimming"
    assert 'id="btalk"' in idx_html and "/api/talk" in idx_html and "startTalk" in idx_html, "index.html missing two-way speaking UI"
    assert 'id="ai_overlay"' in idx_html and 'id="sw_ai_en"' in idx_html and "/api/ai/live" in idx_html, "index.html missing T41 NNA real-time AI UI"
    assert 'let curPage = "live"' in idx_html and "syncAiOverlayRect" in idx_html and 'id="bai_box"' in idx_html, "index.html missing curPage/ResizeObserver AI overlay fixes"
    assert 'id="pw_user"' in idx_html and 'id="btn_pw_clear"' in idx_html and 'id="btn_save_rtsp"' in idx_html and 'id="btn_save_onvif"' in idx_html, "index.html missing configurable auth/RTSP/ONVIF UI"
    assert 'value="both"' in idx_html and '(location.pathname || "/") + "#live"' in idx_html, "index.html missing RTSP both mode or NVR reverse-proxy pathname preservation"
    assert "#i-cam" not in idx_html, "index.html contains dangling #i-cam SVG sprite reference"

    # Verify setup.html WIFI:S:... QR parser handles S: immediately following WIFI: and docs.html DELETE CSRF + stream guard
    stp_html = (WEB_DIR / "setup.html").read_text(encoding="utf-8")
    assert 'replace(/^WIFI:/i, "")' in stp_html, "setup.html missing WIFI: prefix strip in QR parser"
    qr_chk = subprocess.run(
        ["node", "-e", 'const raw="WIFI:S:TestNet;T:WPA;P:Pass1234;;".replace(/^WIFI:/i,""); const s=raw.match(/(?:^|;)S:((?:\\\\.|[^;])*)/)[1]; const p=raw.match(/(?:^|;)P:((?:\\\\.|[^;])*)/)[1]; if(s!=="TestNet"||p!=="Pass1234") process.exit(1);'],
        check=True,
    )
    assert qr_chk.returncode == 0
    doc_html = (WEB_DIR / "docs.html").read_text(encoding="utf-8")
    assert '.meth.DELETE' in doc_html and 'M === "POST" || M === "DELETE"' in doc_html and 'ct.startsWith("video/")' in doc_html, (
        "docs.html missing DELETE badge/CSRF or streaming content-type guard"
    )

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

        mock_bin = td_p / "mockbin"
        mock_bin.mkdir(parents=True)
        # Prevent mock-root tests from invoking host-wide sync(2) (which can stall on WSL2 DrvFS super_lock)
        sync_stub = mock_bin / "sync"
        sync_stub.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        sync_stub.chmod(0o755)

        env_extra = {
            "PATH": f"{mock_bin}:{os.environ.get('PATH', '/usr/bin:/bin')}",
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

        # Verify boot-on default: wyze-bulb-ctl init turns E26 bulb ON at 100% via stock PWM7 (PB16 / GPIO 48),
        # supports floodlight toggle + multi-color LED commands (writing 255 to sysfs leds when present),
        # AND must NOT pre-export GPIO 63 (spk_en), which audio.ko claims exclusively in S11modules!
        for ln_led in ("led_b", "led_r"):
            ld = mock / f"sys/class/leds/{ln_led}"
            ld.mkdir(parents=True, exist_ok=True)
            (ld / "trigger").write_text("[none]\n", encoding="utf-8")
            (ld / "brightness").write_text("0\n", encoding="utf-8")
        init_out = subprocess.check_output([str(bc_exe), "init"], env=dict(os.environ, **env_extra), text=True)
        init_st = json.loads(init_out)
        assert init_st["floodlight"] is True and init_st["brightness"] == 100 and init_st["pwm_channel"] == 7 and init_st["pwm_gpio"] == 48 and init_st["enable_gpio"] == -1, init_st
        assert (mock / "sys/class/pwm/pwmchip0/pwm7/duty_cycle").read_text().strip() == "1000000"
        assert (mock / "sys/class/pwm/pwmchip0/pwm7/enable").read_text().strip() == "1"
        assert (mock / "sys/class/leds/led_b/brightness").read_text().strip() == "255"
        assert (mock / "sys/class/leds/led_r/brightness").read_text().strip() == "0"
        assert not (mock / "sys/class/gpio/gpio63").exists(), "wyze-bulb-ctl init must NOT claim GPIO 63 (owned by audio.ko)"
        # Test floodlight toggle & red/purple/off LED controls
        tog_off = json.loads(subprocess.check_output([str(bc_exe), "floodlight", "toggle"], env=dict(os.environ, **env_extra), text=True))
        assert tog_off["floodlight"] is False, tog_off
        tog_on = json.loads(subprocess.check_output([str(bc_exe), "floodlight", "toggle"], env=dict(os.environ, **env_extra), text=True))
        assert tog_on["floodlight"] is True, tog_on
        red_st = json.loads(subprocess.check_output([str(bc_exe), "led", "red"], env=dict(os.environ, **env_extra), text=True))
        assert red_st["front_led"] == "red" and (mock / "sys/class/leds/led_r/brightness").read_text().strip() == "255" and (mock / "sys/class/leds/led_b/brightness").read_text().strip() == "0"
        subprocess.run([str(bc_exe), "led", "auto"], env=dict(os.environ, **env_extra), check=True, stdout=subprocess.DEVNULL)

        # Check GET /api/status (air-gapped, open-LAN defaults: admin, auth_required=false, zero 'thingino')
        st, _, raw = run_cgi(api_cgi, "GET", "/api/status", env_extra=env_extra)
        d = json.loads(raw)
        assert st == 200 and d["ok"] is True and d["admin_password_set"] is False and d["fusslink_enabled"] is False, d
        assert d["rtsp_user"] == "admin" and d["rtsp_auth_required"] is False and d["osd_enabled"] is True, d
        assert "thingino" not in d["rtsp_user"].lower()

        # Fresh open-LAN /api/rtsp & /api/onvif defaults (zero hardcoded 'thingino', cannot enable auth without password)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/rtsp", env_extra=env_extra)
        rt_init = json.loads(raw)
        assert st == 200 and rt_init["auth_required"] is False and rt_init["username"] == "admin" and rt_init["auth_mode"] == "both" and rt_init["password_set"] is False, rt_init
        st, _, raw = run_cgi(api_cgi, "GET", "/api/onvif", env_extra=env_extra)
        ov_init = json.loads(raw)
        assert st == 200 and ov_init["auth_required"] is False and ov_init["username"] == "admin" and ov_init["password_set"] is False, ov_init
        st, _, raw = run_cgi(api_cgi, "POST", "/api/rtsp", "auth_required=1", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "rtsp_password_required", (st, raw)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/onvif", "auth_required=1&sync_rtsp=1", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "rtsp_password_required", (st, raw)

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

        # Dropbear SSH must be disabled by default BEFORE admin password is set, and empty authorized_keys must return valid JSON
        (mock / "root/.ssh").mkdir(parents=True, exist_ok=True)
        (mock / "root/.ssh/authorized_keys").write_text("", encoding="utf-8")
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ssh", env_extra=env_extra)
        ssh0 = json.loads(raw)
        assert st == 200 and ssh0["enabled"] is False and ssh0["key_count"] == 0, ssh0
        # Enabling SSH before admin password or SSH keys are configured must be denied (403)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ssh", "enabled=1", headers=csrf, env_extra=env_extra)
        assert st == 403 and json.loads(raw)["error"] == "ssh_requires_password_or_key", (st, raw)

        # HTTP method enforcement (C3): GET/HEAD/OPTIONS on mutating routes must return 405 without mutating state
        for meth, uri in (
            ("GET", "/api/reboot"),
            ("HEAD", "/api/ssh"),
            ("OPTIONS", "/api/ssh"),
            ("HEAD", "/api/rtsp"),
            ("OPTIONS", "/api/onvif"),
            ("PUT", "/api/config"),
        ):
            st, _, raw = run_cgi(api_cgi, meth, uri, headers=csrf, env_extra=env_extra)
            assert st == 405 and json.loads(raw)["error"] == "method_not_allowed", (meth, uri, st, raw)

        # Control-character password injection (C6) must be rejected with 400
        st, _, raw = run_cgi(api_cgi, "POST", "/api/password", "username=camadmin&password=ValidPass%0aroot:evil", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_password_chars", (st, raw)

        # wyze-bulb-ctl siren on must NOT hold stdout open (H2)
        sir_res = subprocess.run([str(bc_exe), "siren", "on", "--duration", "20"], env=dict(os.environ, **env_extra), capture_output=True, text=True, timeout=2)
        assert sir_res.returncode == 0 and json.loads(sir_res.stdout)["siren"] is True, sir_res.stdout
        subprocess.run([str(bc_exe), "siren", "off"], env=dict(os.environ, **env_extra), capture_output=True, text=True, timeout=2, check=True)

        # UDCP v1 nested-object scope shadowing RBAC bypass (C2) must be denied (ctrl_forbidden)
        nested_rbac = subprocess.run(
            [
                str(fl_exe), "udcp-ctrl", "--device-class", "lightbulb", "--platform", "wyze-bulbcam-t41nq",
                "--bulbctl-bin", "/nonexistent", "--motors-bin", "/nonexistent",
                "--ctrl-json", '{"type":"device_ctrl","req_id":"n1","from":"v1","params":{"scope":"owner","on":true},"scope":"view","action":"floodlight"}',
            ],
            env=dict(os.environ, **env_extra), capture_output=True, text=True, check=True,
        )
        nr_j = json.loads(nested_rbac.stdout)
        assert nr_j["ok"] is False and nr_j["error"] == "ctrl_forbidden", nr_j

        # Check GET /api/password BEFORE setting password (open LAN mode)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/password", env_extra=env_extra)
        pw0 = json.loads(raw)
        assert st == 200 and pw0["auth_enabled"] is False and pw0["username"] == "admin", pw0

        # Set short password or invalid username -> rejected (400)
        st, _, _ = run_cgi(api_cgi, "POST", "/api/password", "username=camadmin&password=short", headers=csrf, env_extra=env_extra)
        assert st == 400
        st, _, raw = run_cgi(api_cgi, "POST", "/api/password", "username=bad%20user&password=StrongTestPass123", headers=csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_username", raw

        # Set custom admin username + password (sync_rtsp_onvif=1) -> 200, enables Basic Auth, unlocks /api/fusscam & SSH
        st, _, raw = run_cgi(api_cgi, "POST", "/api/password", "username=camadmin&password=StrongTestPass123&sync_rtsp_onvif=1", headers=csrf, env_extra=env_extra)
        pw_d = json.loads(raw)
        assert st == 200 and pw_d["auth_enabled"] is True and pw_d["admin_password_set"] is True and pw_d["username"] == "camadmin" and pw_d["ssh_enabled"] is True, pw_d

        # Verify HTTP Basic Auth enforcement immediately after setting password
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/status", env_extra=env_extra)
        assert st == 401 and 'Basic realm="Protected Area"' in hdrs.get("www-authenticate", ""), (st, hdrs, raw)
        bad_auth = {"Authorization": "Basic " + base64.b64encode(b"camadmin:WrongPass").decode("ascii")}
        st, _, _ = run_cgi(api_cgi, "GET", "/api/status", headers=bad_auth, env_extra=env_extra)
        assert st == 401
        auth_hdr = {"Authorization": "Basic " + base64.b64encode(b"camadmin:StrongTestPass123").decode("ascii")}
        auth_csrf = dict(csrf, **auth_hdr)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/status", headers=auth_hdr, env_extra=env_extra)
        d_auth = json.loads(raw)
        assert st == 200 and d_auth["auth_enabled"] is True and d_auth["admin_user"] == "camadmin" and d_auth["rtsp_user"] == "camadmin", d_auth
        # Verify /api/auth requires Basic Auth when enabled and returns configured username
        st, _, _ = run_cgi(api_cgi, "GET", "/api/auth", env_extra=env_extra)
        assert st == 401
        st, _, raw = run_cgi(api_cgi, "GET", "/api/auth", headers=auth_hdr, env_extra=env_extra)
        au = json.loads(raw)
        assert st == 200 and au["auth_enabled"] is True and au["username"] == "camadmin", au

        # Verify ONVIF GetSnapshotUri token bypass on /api/snapshot.jpg & /api/snapshot alias works even while Basic Auth is active
        (mock / "etc/thingino-api.key").write_text("snap-token-test-99\n", encoding="utf-8")
        for snap_u in ("/api/snapshot.jpg?token=snap-token-test-99", "/api/snapshot?token=snap-token-test-99"):
            st, hdrs, raw = run_cgi(api_cgi, "GET", snap_u, env_extra=env_extra)
            assert st == 200 and hdrs.get("content-type") == "image/jpeg" and raw.startswith(b"\xff\xd8"), (snap_u, st, hdrs)
        st, _, _ = run_cgi(api_cgi, "GET", "/api/snapshot.jpg?token=wrong-token", env_extra=env_extra)
        assert st == 401
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and hdrs.get("content-type") == "image/jpeg" and raw.startswith(b"\xff\xd8"), (st, hdrs)

        # Configurable RTSP (/api/rtsp): verify admin sync, validation, update, and zero plaintext password leak
        st, _, raw = run_cgi(api_cgi, "GET", "/api/rtsp", headers=auth_hdr, env_extra=env_extra)
        rt0 = json.loads(raw)
        assert st == 200 and rt0["username"] == "camadmin" and rt0["port"] == 554 and rt0["auth_required"] is True, rt0
        assert b"StrongTestPass123" not in raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/rtsp", "port=99999", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_rtsp_port"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/rtsp", "password=123", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "rtsp_password_length_4_to_64"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/rtsp", "ch0_path=../bad", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_stream_path"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/rtsp", "auth_mode=ntlm", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_auth_mode"
        st, _, raw = run_cgi(
            api_cgi, "POST", "/api/rtsp",
            "auth_required=0&auth_mode=both&username=nvruser&password=StreamPass99&port=8554&ch0_path=live/HD&ch1_path=live/SD",
            headers=auth_csrf, env_extra=env_extra,
        )
        rt1 = json.loads(raw)
        assert st == 200 and rt1["auth_required"] is False and rt1["auth_mode"] == "both" and rt1["username"] == "nvruser" and rt1["port"] == 8554 and rt1["ch0_path"] == "live/HD" and rt1["ch1_path"] == "live/SD", rt1
        st, _, raw = run_cgi(api_cgi, "GET", "/api/rtsp", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["username"] == "nvruser" and b"StreamPass99" not in raw

        # Configurable ONVIF (/api/onvif): disable/enable, Media2/discovery/events toggles, custom credentials, zero password leak
        st, _, raw = run_cgi(api_cgi, "GET", "/api/onvif", headers=auth_hdr, env_extra=env_extra)
        ov0 = json.loads(raw)
        assert st == 200 and ov0["enabled"] is True and ov0["sync_rtsp"] is True and ov0["username"] == "nvruser", ov0
        st, _, raw = run_cgi(api_cgi, "POST", "/api/onvif", "enabled=0", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is False and (mock / "etc/wyze-onvif-disabled").is_file()
        st, _, raw = run_cgi(api_cgi, "POST", "/api/onvif", "enabled=1&sync_rtsp=0&auth_required=1&username=bad%20u", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_onvif_username"
        st, _, raw = run_cgi(
            api_cgi, "POST", "/api/onvif",
            "enabled=1&discovery=0&events=0&media2=1&auth_required=1&sync_rtsp=0&username=onvifadm&password=OnvifPass42",
            headers=auth_csrf, env_extra=env_extra,
        )
        ov1 = json.loads(raw)
        assert st == 200 and ov1["enabled"] is True and ov1["discovery"] is False and ov1["events"] is False and ov1["media2"] is True and ov1["sync_rtsp"] is False and ov1["username"] == "onvifadm", ov1
        assert not (mock / "etc/wyze-onvif-disabled").exists()
        st, _, raw = run_cgi(api_cgi, "GET", "/api/onvif", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["username"] == "onvifadm" and b"OnvifPass42" not in raw

        # Remove Password (action=clear) disables Basic Auth, SSH, AND synced RTSP/ONVIF auth cleanly
        st, _, raw = run_cgi(api_cgi, "POST", "/api/password", "action=clear", headers=auth_csrf, env_extra=env_extra)
        clr_d = json.loads(raw)
        assert st == 200 and clr_d["auth_enabled"] is False and clr_d["ssh_enabled"] is False, clr_d
        st, _, raw = run_cgi(api_cgi, "GET", "/api/status", env_extra=env_extra)
        st_clr = json.loads(raw)
        assert st == 200 and st_clr["auth_enabled"] is False and st_clr["rtsp_auth_required"] is False, st_clr
        st, _, raw = run_cgi(api_cgi, "GET", "/api/onvif", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["auth_required"] is False, raw
        st, _, _ = run_cgi(api_cgi, "GET", "/api/fusscam", env_extra=env_extra)
        assert st == 403

        # Re-set password (leaving auth active) and use auth_hdr/auth_csrf across all remaining protected routes!
        st, _, raw = run_cgi(api_cgi, "POST", "/api/password", "username=camadmin&password=StrongTestPass123&sync_rtsp_onvif=1", headers=csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["admin_password_set"] is True
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ssh", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is True, raw

        # Now /api/fusscam returns 200 and remains disabled by default
        st, _, raw = run_cgi(api_cgi, "GET", "/api/fusscam", headers=auth_hdr, env_extra=env_extra)
        d = json.loads(raw)
        assert st == 200 and d["enabled"] is False, d

        # Upload invalid CA -> 400; valid PEM -> 200
        st, _, _ = run_cgi(api_cgi, "POST", "/api/fusscam/ca", "pem=not-a-cert", headers=auth_csrf, env_extra=env_extra)
        assert st == 400
        pem = "-----BEGIN CERTIFICATE-----\nMIIBTEST\n-----END CERTIFICATE-----"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/fusscam/ca", f"pem={pem}", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["has_custom_ca"] is True
        st, _, raw = run_cgi(api_cgi, "GET", "/api/fusscam/ca", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["has_custom_ca"] is True

        # Control E26 bulb floodlight + brightness + standalone brightness + IR + front_led + siren via POST /api/hw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/hw", "floodlight=1&brightness=60&ir_mode=on&front_led=off&siren=1&duration_sec=12", headers=auth_csrf, env_extra=env_extra)
        hw = json.loads(raw)
        assert st == 200 and hw["floodlight"] is True and hw["brightness"] == 60 and hw["ir_mode"] == "on" and hw["front_led"] == "off" and hw["siren"] is True, hw
        assert (mock / "sys/class/pwm/pwmchip0/pwm7/duty_cycle").read_text().strip() == "600000"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/hw", "brightness=45", headers=auth_csrf, env_extra=env_extra)
        hw2 = json.loads(raw)
        assert st == 200 and hw2["floodlight"] is True and hw2["brightness"] == 45, hw2
        run_cgi(api_cgi, "POST", "/api/hw", "siren=0", headers=auth_csrf, env_extra=env_extra)

        # Config validation order (M7): invalid bulb_backend must fail BEFORE mutating IPv4 config
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "dhcp=0&ip=192.168.50.99&mask=255.255.255.0&bulb_backend=bad", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_backend", raw
        assert not (mock / "etc/network/interfaces.d/wlan0").exists(), "IPv4 mutated despite invalid bulb_backend!"

        # Config, OSD watermark sync (incl. % escaping & toggle), IPv4 validation, Wi-Fi scan/validation/connect, Time, SSH, Events, OTA, HWProbe, Debug, Snapshot, Setup
        osd_log = mock / "tmp/prudyntctl_osd.log"
        mock_pctl = mock_bin / "mock-prudyntctl"
        mock_pctl.write_text(f"#!/bin/sh\nif [ \"$1\" = \"json\" ]; then cat >> '{osd_log}'; fi\nexit 0\n", encoding="utf-8")
        mock_pctl.chmod(0o755)
        env_osd = dict(env_extra, WYZE_PRUDYNTCTL=str(mock_pctl))
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "name=porch-bulb&osd_enabled=1&osd_label=Porch%20100%25&bulb_backend=pwm&pwm_channel=7&enable_gpio=-1", headers=auth_csrf, env_extra=env_osd)
        assert st == 200 and json.loads(raw)["ok"] is True
        st, _, raw = run_cgi(api_cgi, "GET", "/api/config", headers=auth_hdr, env_extra=env_osd)
        cfg_d = json.loads(raw)
        assert st == 200 and cfg_d["name"] == "porch-bulb" and cfg_d["osd_label"] == "Porch 100%" and cfg_d["osd_enabled"] is True, cfg_d
        osd_calls = [json.loads(ln) for ln in osd_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert osd_calls[-1]["osd"]["burnin"]["enabled"] is True and osd_calls[-1]["osd"]["burnin"]["format"] == "Porch 100%% %F %T", osd_calls
        # Clearing osd_label and toggling osd_enabled=0 must persist and push to prudyntctl
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "osd_label=&osd_enabled=0", headers=auth_csrf, env_extra=env_osd)
        assert st == 200
        st, _, raw = run_cgi(api_cgi, "GET", "/api/config", headers=auth_hdr, env_extra=env_osd)
        cfg_d2 = json.loads(raw)
        assert st == 200 and cfg_d2["osd_label"] == "" and cfg_d2["osd_enabled"] is False, cfg_d2
        osd_calls2 = [json.loads(ln) for ln in osd_log.read_text(encoding="utf-8").splitlines() if ln.strip()]
        assert osd_calls2[-1]["osd"]["burnin"]["enabled"] is False and osd_calls2[-1]["osd"]["burnin"]["format"] == "%F %T", osd_calls2
        # Overlong osd_label (>32 chars) must be rejected with 400
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "osd_label=" + ("X" * 33), headers=auth_csrf, env_extra=env_osd)
        assert st == 400 and json.loads(raw)["error"] == "invalid_osd_label", (st, raw)
        # Static IPv4 validation & DHCP toggle
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "dhcp=0&ip=999.1.1.1&mask=255.255.255.0", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_ip", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "dhcp=0&ip=192.168.50.20&mask=255.255.255.0&gw=192.168.50.1&dns=192.168.50.1", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and "address 192.168.50.20" in (mock / "etc/network/interfaces.d/wlan0").read_text()
        assert "nameserver 192.168.50.1" in (mock / "etc/default/resolv.conf").read_text()
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "dhcp=1&dns=", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and "iface wlan0 inet dhcp" in (mock / "etc/network/interfaces.d/wlan0").read_text()
        assert (mock / "etc/default/resolv.conf").read_text().strip() == ""

        # Wi-Fi status, prescan dedup/unescape/sort, validation, WPA2 & open-network connect
        st, _, raw = run_cgi(api_cgi, "GET", "/api/wifi", headers=auth_hdr, env_extra=env_extra)
        ws0 = json.loads(raw)
        assert st == 200 and ws0["configured"] is False, ws0
        st, _, raw = run_cgi(api_cgi, "GET", "/api/wifi/scan", headers=auth_hdr, env_extra=env_extra)
        sc_d = json.loads(raw)
        assert st == 200 and len(sc_d["networks"]) == 2, sc_d
        assert sc_d["networks"][0] == {"ssid": "LabNet24", "rssi": -48, "security": "WPA2"}, sc_d
        assert sc_d["networks"][1] == {"ssid": "Cafe WiFi", "rssi": -52, "security": "Open"}, sc_d
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", "ssid=&pass=TestPass123", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "ssid_required", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", 'ssid=Bad%22Net&pass=TestPass123', headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_ssid_chars", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", 'ssid=Bad%0aNet&pass=TestPass123', headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_ssid", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", "ssid=HomeIoT&pass=12345", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "passphrase_length_8_to_63", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", "ssid=HomeIoT&pass=TestPass123", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ok"] is True
        wpa_txt = (mock / "etc/wpa_supplicant.conf").read_text()
        assert 'ssid="HomeIoT"' in wpa_txt and "psk=" in wpa_txt, wpa_txt
        st, _, raw = run_cgi(api_cgi, "POST", "/api/wifi", "ssid=GuestOpen&pass=", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ok"] is True
        wpa_open = (mock / "etc/wpa_supplicant.conf").read_text()
        assert 'ssid="GuestOpen"' in wpa_open and "key_mgmt=NONE" in wpa_open and "psk=" not in wpa_open, wpa_open
        st, _, raw = run_cgi(api_cgi, "GET", "/api/wifi", headers=auth_hdr, env_extra=env_extra)
        ws1 = json.loads(raw)
        assert st == 200 and ws1["configured"] is True and ws1["saved_ssid"] == "GuestOpen", ws1

        # Time GET/POST round-trip & option-injection block (H11)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/time", "ntp=--source", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_ntp_server", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/time", "tz_name=America/Chicago&tz_posix=CST6CDT,M3.2.0,M11.1.0&ntp=pool.ntp.org", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and "CST6CDT" in (mock / "etc/TZ").read_text() and "America/Chicago" in (mock / "etc/timezone").read_text()
        st, _, raw = run_cgi(api_cgi, "GET", "/api/time", headers=auth_hdr, env_extra=env_extra)
        tm_d = json.loads(raw)
        assert st == 200 and tm_d["tz_name"] == "America/Chicago" and tm_d["ntp"] == "pool.ntp.org" and tm_d["utc_time"], tm_d

        # SSH keys written to /root/.ssh/authorized_keys & toggleable off/on
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ssh", "enabled=1&authorized_keys=ssh-ed25519+AAAATEST+user@host", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is True
        assert "AAAATEST" in (mock / "root/.ssh/authorized_keys").read_text()
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ssh", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["key_count"] == 1
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ssh", "enabled=0", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is False
        # Serial console login toggle (/api/console): OFF by default, toggleable ON/OFF manually
        st, _, raw = run_cgi(api_cgi, "GET", "/api/console", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["require_login"] is False
        st, _, raw = run_cgi(api_cgi, "POST", "/api/console", "require_login=1", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["require_login"] is True
        assert "auth=1" in (mock / "etc/wyze-console-auth.conf").read_text()
        st, _, raw = run_cgi(api_cgi, "POST", "/api/console", "require_login=0", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["require_login"] is False
        assert "auth=0" in (mock / "etc/wyze-console-auth.conf").read_text()
        st, _, raw = run_cgi(api_cgi, "POST", "/api/console", "require_login=bad", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_require_login"
        st, _, raw = run_cgi(api_cgi, "GET", "/api/events", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and len(json.loads(raw)["events"]) == 1
        # T41 NNA AI Detection routes (/api/ai GET/POST + strict threshold validation + /api/ai/model magic verification)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "threshold=0.5foo", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_threshold", raw
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ai", headers=auth_hdr, env_extra=env_extra)
        ai0 = json.loads(raw)
        assert st == 200 and ai0["enabled"] is True and ai0["model_installed"] is False and ai0["threshold"] == 0.45, ai0
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "enabled=0&threshold=0.60&interval_sec=8&floodlight_on_person=1", headers=auth_csrf, env_extra=env_extra)
        ai1 = json.loads(raw)
        assert st == 200 and ai1["enabled"] is False and ai1["threshold"] == 0.6 and ai1["interval_sec"] == 8 and ai1["floodlight_on_person"] is True, ai1
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai/model", b"NOPE" + b"\x00" * 2048, headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_mars_magic", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai/model", b"MARS" + b"\x00" * 2048, headers=auth_csrf, env_extra=env_extra)
        ai2 = json.loads(raw)
        assert st == 200 and ai2["model_installed"] is True and ai2["model_name"] == "tinydet.mars", ai2
        assert (mock / "etc/models/tinydet.mars").is_file()
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ota/status", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["platform"] == "wyze-bulbcam-t41nq"
        st, _, raw = run_cgi(api_cgi, "GET", "/api/hwprobe", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["gpio"]["mmc_cd"] == 57
        st, _, raw = run_cgi(api_cgi, "GET", "/api/debug", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["vendor_cloud"] == "removed"
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot.jpg", headers=auth_hdr, env_extra=env_extra)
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
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot.jpg?stream=hd", headers=auth_hdr, env_extra=snap_env)
        assert st == 200 and hdrs.get("x-snapshot-source") == "prudynt-ch0" and b"JFIFTESTLIVE" in raw, (st, hdrs, raw)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot.jpg?stream=sd", headers=auth_hdr, env_extra=snap_env)
        assert st == 200 and hdrs.get("x-snapshot-source") == "prudynt-ch0" and b"JFIFTESTLIVE" in raw, (st, hdrs, raw)
        # Mock prudyntctl failing on all channels -> never leaks ASCII ERR text as JPEG
        mock_pctl_err = mock / "usr/bin/mock-prudyntctl-err"
        mock_pctl_err.write_text("#!/bin/sh\nprintf 'ERR jpeg_unavailable\\n'\n")
        mock_pctl_err.chmod(0o755)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/snapshot.jpg?stream=hd", headers=auth_hdr,
                                env_extra=dict(env_extra, WYZE_PRUDYNTCTL=str(mock_pctl_err)))
        assert st == 200 and hdrs.get("x-snapshot-source") == "placeholder" and raw.startswith(b"\xff\xd8"), (st, hdrs, raw)

        # H.264 fMP4 live stream (/api/stream.mp4) & MJPEG fallback (/api/stream.mjpg)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/stream.mp4?stream=sd", headers=auth_hdr, env_extra=env_extra)
        assert st == 503 and json.loads(raw)["error"] == "stream_unavailable", (st, raw)
        mock_mp4 = mock / "usr/bin/mock-mp4"
        mock_mp4.write_text("#!/bin/sh\nprintf '\\000\\000\\000\\030ftypiso5\\000\\000\\002\\000iso5avc1ch%s' \"$1\"\n")
        mock_mp4.chmod(0o755)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/stream.mp4?stream=sd", headers=auth_hdr, env_extra=dict(env_extra, WYZE_STREAM_MP4_BIN=str(mock_mp4)))
        assert st == 200 and hdrs.get("content-type") == "video/mp4" and hdrs.get("x-stream-channel") == "ch1" and b"ftypiso5" in raw and raw.endswith(b"ch1"), (st, hdrs, raw)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/stream.mp4?stream=hd", headers=auth_hdr, env_extra=dict(env_extra, WYZE_STREAM_MP4_BIN=str(mock_mp4)))
        assert st == 200 and hdrs.get("content-type") == "video/mp4" and hdrs.get("x-stream-channel") == "ch0" and raw.endswith(b"ch0"), (st, hdrs, raw)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/stream.mjpg?stream=sd", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and "multipart/x-mixed-replace" in hdrs.get("content-type", "") and b"--wyzemjpegboundary" in raw and b"\xff\xd8" in raw, (st, hdrs, raw)

        # Two-Way Speaking (/api/talk): offline 503 -> ready -> PCM chunk FIFO write -> invalid size 400 -> stop cleanup
        st, _, raw = run_cgi(api_cgi, "GET", "/api/talk", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ready"] is False, (st, raw)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/talk", b"\x00\x01" * 160, headers=auth_csrf, env_extra=env_extra)
        assert st == 503 and json.loads(raw)["error"] == "audio_output_unavailable", (st, raw)
        talk_dir = mock / "run/prudynt"
        talk_dir.mkdir(parents=True, exist_ok=True)
        talk_fifo = talk_dir / "audio_out"
        talk_ctrl = talk_dir / "audio_out_ctrl"
        talk_fifo.write_text("", encoding="utf-8")
        talk_ctrl.write_text("", encoding="utf-8")
        st, _, raw = run_cgi(api_cgi, "GET", "/api/talk", headers=auth_hdr, env_extra=env_extra)
        td_j = json.loads(raw)
        assert st == 200 and td_j["ready"] is True and td_j["rate"] == 16000 and td_j["format"] == "pcm_s16le", td_j
        st, _, raw = run_cgi(api_cgi, "POST", "/api/talk", b"x", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_audio_size", (st, raw)
        pcm_chunk = b"\x00\x10\xff\xef" * 1000  # 4000 bytes (125 ms @ 16 kHz s16le)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/talk?rate=16000&append=1", pcm_chunk, headers=auth_csrf, env_extra=env_extra)
        tk_r = json.loads(raw)
        assert st == 200 and tk_r["ok"] is True and tk_r["bytes"] == len(pcm_chunk) and tk_r["rate"] == 16000 and tk_r["queued"] is True, tk_r
        fifo_txt = talk_fifo.read_text(encoding="utf-8")
        assert "PLAY url=/tmp/talk_" in fifo_txt and "format=pcm rate=16000 append=1" in fifo_txt, fifo_txt
        assert list((mock / "tmp").glob("talk_*.pcm")), "Expected talk_*.pcm file staged in mock /tmp"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/talk?action=stop", b"", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["action"] == "stop", (st, raw)
        assert "STOP" in talk_ctrl.read_text(encoding="utf-8")
        assert not list((mock / "tmp").glob("talk_*.pcm")), "Expected talk_*.pcm cleaned up on stop"
        st, _, raw = run_cgi(api_cgi, "GET", "/api/setup/info", headers=auth_hdr, env_extra=env_extra)
        si = json.loads(raw)
        assert st == 200 and si["ok"] is True and si["networks"] and si["networks"][0]["ssid"] == "LabNet24", si
        # Captive portal error handler forwards ONLY setup routes, blocks other /api/* (H8), and redirects /generate_204 -> 172.16.0.1/index.html
        st, _, raw = run_cgi(portal_cgi, "GET", "/api/setup/info", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["networks"][0]["ssid"] == "LabNet24"
        for blocked_u in ("/api/ota/upload", "/api/ssh", "/api/hw"):
            st, _, raw = run_cgi(portal_cgi, "GET", blocked_u, env_extra=env_extra)
            assert st == 403 and json.loads(raw)["error"] == "portal_route_blocked", (blocked_u, st, raw)
        st, hdrs, _ = run_cgi(portal_cgi, "GET", "/generate_204", env_extra=env_extra)
        assert st == 302 and "172.16.0.1/index.html" in hdrs.get("location", "")
        st, _, raw = run_cgi(api_cgi, "POST", "/api/setup", "ssid=MyIoT&name=front-bulb", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["ok"] is True
        st, _, raw = run_cgi(api_cgi, "POST", "/api/reboot", "", headers=auth_csrf, env_extra=env_extra)
        assert st == 200

        # USB Composite Storage & SD Card Flash (/api/usb/storage): all 4 modes + export + mount + flash
        st, _, raw = run_cgi(api_cgi, "GET", "/api/usb/storage", headers=auth_hdr, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["ok"] is True and u["mode"] == "manual" and u["gadget_ready"] is True and u["sd_present"] is True, u

        # Mode: off -> USB unexported, SD mounted, manual export rejected
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mode&mode=off", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["mode"] == "off" and u["usb_exported"] is False and u["sd_mounted"] is True, u
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=export&access=rw", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "usb_storage_off"

        # Mode: auto_rw -> USB exported RW, SD unmounted from Linux
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mode&mode=auto_rw", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["mode"] == "auto_rw" and u["usb_exported"] is True and u["usb_ro"] is False and u["sd_mounted"] is False, u
        assert (lun_dir / "file").read_text().strip() == "/dev/mmcblk0"

        # Mode: auto_ro -> USB exported RO, SD stays mounted in Linux
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mode&mode=auto_ro", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["mode"] == "auto_ro" and u["usb_exported"] is True and u["usb_ro"] is True and u["sd_mounted"] is True, u

        # Mode: manual -> SD mounted, USB disconnected; then on-demand export RW
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mode&mode=manual", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["mode"] == "manual" and u["usb_exported"] is False and u["sd_mounted"] is True, u
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=export&access=rw", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["usb_exported"] is True and u["usb_ro"] is False and u["sd_mounted"] is False, u

        # One-click mount -> disconnects USB storage & mounts SD card cleanly
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mount", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["usb_exported"] is False and u["sd_mounted"] is True, u
        assert (lun_dir / "file").read_text().strip() == ""
        assert (mock / "run/usb-sdcard.hold").is_file()

        # SD firmware image discovery + confirm=FLASH + magic check + auto disconnect USB & flash
        sd_mp = mock / "mnt/mmcblk0p1"
        sd_mp.mkdir(parents=True, exist_ok=True)
        (sd_mp / "bad.bin").write_bytes(b"NOTAFW00" * 1024)
        (sd_mp / "rootfs.squashfs").write_bytes(b"hsqs" + b"\x00" * 8192)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/usb/storage", headers=auth_hdr, env_extra=env_extra)
        u = json.loads(raw)
        img_names = sorted(im["name"] for im in u["images"])
        assert img_names == ["bad.bin", "rootfs.squashfs"], u

        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=flash&image=rootfs.squashfs&confirm=NO", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "confirm_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=flash&image=--full&confirm=FLASH", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_image_name", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=flash&image=auto&confirm=FLASH&full=1", headers=auth_csrf, env_extra=env_extra)
        assert st == 403 and json.loads(raw)["error"] == "full_flash_cli_only", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=flash&image=bad.bin&confirm=FLASH", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_image_magic"

        # Export USB RW again, then verify flash auto-disconnects USB, mounts SD, and schedules rootfs.squashfs
        st, _, _ = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=export&access=rw", headers=auth_csrf, env_extra=env_extra)
        assert st == 200
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=flash&image=auto&confirm=FLASH", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["usb_exported"] is False and u["sd_mounted"] is True, u
        assert (mock / "run/usb-sdcard.last_flash").read_text().strip().endswith("rootfs.squashfs")

        # Virtual USB RAM Drive (no SD card required): export -> mount -> free
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=ramdisk&size_mb=20", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["ramdisk_active"] is True and u["usb_exported"] is True and u["lun_file"] == "/tmp/usb-ramdisk.img", u
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=mount", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["usb_exported"] is False and u["ramdisk_mounted"] is True, u
        st, _, raw = run_cgi(api_cgi, "POST", "/api/usb/storage", "action=ramdisk_off", headers=auth_csrf, env_extra=env_extra)
        u = json.loads(raw)
        assert st == 200 and u["ramdisk_active"] is False and u["ramdisk_mounted"] is False, u

        # Web UI binary upload + bootloader-safe app flash (/api/ota/upload & /api/ota/flash)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/upload", b"BADMAGIC" * 1024, headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_image_magic"
        assert not (mock / "tmp/ota-upload.bin").exists()

        # Valid synthetic SquashFS (with real bytes_used at offset 40) + truncated bytes_used rejection (C8)
        sq_bad = bytearray(8196)
        sq_bad[0:4] = b"hsqs"
        struct.pack_into("<Q", sq_bad, 40, 100000)  # bytes_used > file size -> truncated!
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/upload", bytes(sq_bad), headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "truncated_rootfs_image", raw

        sq_buf = bytearray(8196)
        sq_buf[0:4] = b"hsqs"
        struct.pack_into("<Q", sq_buf, 40, 4096)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/upload", bytes(sq_buf), headers=auth_csrf, env_extra=env_extra)
        up = json.loads(raw)
        assert st == 200 and up["type"] == "rootfs" and up["partitions"] == ["rootfs"] and up["bootloader_untouched"] is True, up
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ota/status", headers=auth_hdr, env_extra=env_extra)
        os_j = json.loads(raw)
        assert st == 200 and os_j["bootloader_protected"] is True and os_j["staged"] is True and os_j["staged_type"] == "rootfs", os_j
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/flash", "confirm=NO", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "confirm_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/flash", "confirm=FLASH&wipe_data=0", headers=auth_csrf, env_extra=env_extra)
        fl = json.loads(raw)
        assert st == 200 and fl["bootloader_untouched"] is True and fl["partitions"] == ["rootfs"], fl

        # Synthetic full image upload: must extract kernel+rootfs ONLY and keep bootloader untouched!
        full_buf = bytearray(2097152 + 8192)
        full_buf[0:4] = b"\x06\x05\x04\x03"
        full_buf[458752:458756] = b"\x27\x05\x19\x56"
        struct.pack_into(">I", full_buf, 458752 + 12, 4096)  # valid uImage data_size
        full_buf[2097152:2097156] = b"hsqs"
        struct.pack_into("<Q", full_buf, 2097152 + 40, 4096)  # valid SquashFS bytes_used
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/upload", bytes(full_buf), headers=auth_csrf, env_extra=env_extra)
        up2 = json.loads(raw)
        assert st == 200 and up2["type"] == "full_keep_boot" and up2["partitions"] == ["kernel", "rootfs"] and up2["bootloader_untouched"] is True, up2
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ota/flash", "confirm=FLASH&wipe_data=0", headers=auth_csrf, env_extra=env_extra)
        fl2 = json.loads(raw)
        assert st == 200 and fl2["bootloader_untouched"] is True and fl2["partitions"] == ["kernel", "rootfs"], fl2
        last_fl = (mock / "run/wyze-app-flash.last").read_text()
        assert "partitions=kernel rootfs" in last_fl and "bootloader_untouched=1" in last_fl, last_fl

        # Direct USB serial receiver (usb-recv) SHA-256 verification (including CRLF tolerance)
        sample = b"WYZE_USB_RECV_TEST_PAYLOAD_" * 512
        sample_sha = hashlib.sha256(sample).hexdigest()
        dest_f = mock / "tmp/received.bin"
        b64_in = base64.b64encode(sample).decode("ascii") + "\r\nEND_USB_RECV\r\n"
        rr = subprocess.run(["sh", str(ur_sh), str(dest_f), str(len(sample)), sample_sha], input=b64_in.encode("ascii"), capture_output=True, env=dict(os.environ, **env_extra))
        assert rr.returncode == 0 and b"USB_RECV_OK" in rr.stdout and dest_f.read_bytes() == sample, rr.stdout + rr.stderr

        # Ultra-fast live AI detection feed (/api/ai/live) + heartbeat gating + interval_sec=0 Real-Time mode
        (mock / "run/wyze-ai").mkdir(parents=True, exist_ok=True)
        (mock / "run/wyze-ai/last.json").write_text(
            '{"seq":42,"ts":1797059000,"ts_ms":1797059000123,"inference_ms":112.4,"preprocess_ms":29.5,"count":1,"detections":[{"class":"person","conf":0.891,"box":[0.1,0.2,0.5,0.8]}]}\n',
            encoding="utf-8",
        )
        # While AI is disabled (from earlier enabled=0 POST), /api/ai/live must NOT stamp live_viewer
        (mock / "run/wyze-ai/live_viewer").unlink(missing_ok=True)
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/ai/live", headers=auth_hdr, env_extra=env_extra)
        ail_off = json.loads(raw)
        assert st == 200 and ail_off["enabled"] is False and ail_off["live_boost"] is False and not (mock / "run/wyze-ai/live_viewer").exists(), ail_off
        # Re-enable AI -> /api/ai/live stamps monotonic live_viewer and reports live_boost=true
        st, _, _ = run_cgi(api_cgi, "POST", "/api/ai", "enabled=1", headers=auth_csrf, env_extra=env_extra)
        assert st == 200
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/ai/live", headers=auth_hdr, env_extra=env_extra)
        ail = json.loads(raw)
        assert st == 200 and hdrs.get("cache-control") == "no-store" and ail["ok"] is True and ail["live_boost"] is True, (st, hdrs, ail)
        assert ail["last"]["seq"] == 42 and ail["last"]["count"] == 1 and ail["last"]["detections"][0]["class"] == "person", ail
        lv_stamp = (mock / "run/wyze-ai/live_viewer").read_text(encoding="utf-8").strip()
        assert lv_stamp.isdigit() and int(lv_stamp) > 0, lv_stamp
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai/live", "", headers=auth_csrf, env_extra=env_extra)
        assert st == 405
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "interval_sec=0", headers=auth_csrf, env_extra=env_extra)
        ai_rt = json.loads(raw)
        assert st == 200 and ai_rt["interval_sec"] == 0 and ai_rt["live_boost"] is True, ai_rt

        # T41 NNA AI webhook, event snapshots/gallery, path-traversal block, and DELETE CSRF
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "webhook_url=file:///etc/passwd", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_webhook_url", raw
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "webhook_url=http://192.168.1.5:8123/hook&save_snapshot=1&save_clip=1&cooldown_sec=45", headers=auth_csrf, env_extra=env_extra)
        ai_c = json.loads(raw)
        assert st == 200 and ai_c["webhook_url"] == "http://192.168.1.5:8123/hook" and ai_c["save_snapshot"] is True and ai_c["save_clip"] is True and ai_c["cooldown_sec"] == 45, ai_c
        st, _, raw = run_cgi(api_cgi, "POST", "/api/ai", "action=test_webhook", headers=auth_csrf, env_extra=env_extra)
        wh_t = json.loads(raw)
        assert st == 200 and wh_t["ok"] is True and wh_t["http_code"] == 200, wh_t
        # Seed a mock AI event snapshot and verify GET /api/ai/events, GET /api/ai/event.jpg, path-traversal block, and DELETE
        ev_dir = mock / "mnt/mmcblk0p1/ai-events"
        ev_dir.mkdir(parents=True, exist_ok=True)
        (ev_dir / "ai-1700000001.jpg").write_bytes(b"\xff\xd8\xff\xe0MOCKJPEG\xff\xd9")
        (ev_dir / "ai-1700000001.json").write_text('{"id":"ai-1700000001","ts":1700000001,"iso":"2026-12-12T00:00:01Z","event":"person","class":"person","conf":0.88,"count":1,"inference_ms":380.0,"has_snapshot":true,"clip":""}\n', encoding="utf-8")
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ai/events", headers=auth_hdr, env_extra=env_extra)
        ev_j = json.loads(raw)
        assert st == 200 and ev_j["ok"] is True and len(ev_j["events"]) == 1 and ev_j["events"][0]["id"] == "ai-1700000001", ev_j
        st, hdrs, raw = run_cgi(api_cgi, "GET", "/api/ai/event.jpg?id=ai-1700000001", headers=auth_hdr, env_extra=env_extra)
        assert st == 200 and raw.startswith(b"\xff\xd8") and "image/jpeg" in hdrs.get("content-type", ""), (st, hdrs)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ai/event.jpg?id=../../etc/passwd", headers=auth_hdr, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_event_id", raw
        st, _, _ = run_cgi(api_cgi, "DELETE", "/api/ai/events", headers=auth_hdr, env_extra=env_extra)
        assert st == 403
        st, _, raw = run_cgi(api_cgi, "DELETE", "/api/ai/events", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["cleared"] is True and not (ev_dir / "ai-1700000001.jpg").exists()

        # OpenIMP Stream Quality & ISP IQ config (/api/stream/config)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/stream/config", headers=auth_hdr, env_extra=env_extra)
        sc = json.loads(raw)
        assert st == 200 and sc["codec"] == "H264" and sc["resolution"] == "1080p" and sc["bitrate"] == 2560 and sc["fps"] == 15, sc
        st, _, raw = run_cgi(api_cgi, "POST", "/api/stream/config", "codec=VP9", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "invalid_codec"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/stream/config", "bitrate=99999", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "bitrate_out_of_range"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/stream/config", "codec=H265&resolution=3mp&bitrate=3072&fps=20&brightness=140&contrast=135&saturation=120&sharpness=150", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and json.loads(raw)["restarting"] is True, raw
        st, _, raw = run_cgi(api_cgi, "GET", "/api/stream/config", headers=auth_hdr, env_extra=env_extra)
        sc2 = json.loads(raw)
        assert st == 200 and sc2["codec"] == "H265" and sc2["resolution"] == "3mp" and sc2["bitrate"] == 3072 and sc2["fps"] == 20 and sc2["brightness"] == 140 and sc2["sharpness"] == 150, sc2

        # Factory reset confirm guard -> reject without RESET, succeed with RESET and scrub ALL secrets/configs + restore /rom defaults (H7)
        (mock / "etc/ntp.source").write_text("user\n", encoding="utf-8")
        (mock / "etc/timezone.source").write_text("user\n", encoding="utf-8")
        (mock / "rom/etc").mkdir(parents=True, exist_ok=True)
        (mock / "rom/etc/onvif.json").write_text('{"server":{"username":"","password":""}}\n', encoding="utf-8")
        (mock / "etc/onvif.json").write_text('{"server":{"username":"leaked","password":"secret"}}\n', encoding="utf-8")
        st, _, raw = run_cgi(api_cgi, "POST", "/api/factory_reset", "confirm=WRONG", headers=auth_csrf, env_extra=env_extra)
        assert st == 400 and json.loads(raw)["error"] == "confirm_required"
        st, _, raw = run_cgi(api_cgi, "POST", "/api/factory_reset", "confirm=RESET", headers=auth_csrf, env_extra=env_extra)
        assert st == 200 and not (mock / "etc/wyze-bulb-pw.set").exists() and not (mock / "etc/wyze-bulb-auth.conf").exists() and not (mock / "etc/fusslink_ca.pem").exists()
        assert not (mock / "root/.ssh/authorized_keys").exists() and not (mock / "etc/wyze-bulb-ssh.conf").exists()
        assert not (mock / "etc/wyze-bulb-ui.conf").exists() and not (mock / "etc/wyze-bulb-wifi.conf").exists()
        assert not (mock / "etc/wyze-bulb-ai.conf").exists() and not (mock / "etc/thingino-api.key").exists()
        assert not (mock / "etc/ntp.source").exists() and not (mock / "etc/timezone.source").exists()
        assert not (mock / "etc/models/tinydet.mars").exists()
        assert "leaked" not in (mock / "etc/onvif.json").read_text(encoding="utf-8")
        wpa_reset = (mock / "etc/wpa_supplicant.conf").read_text()
        assert "ssid=" not in wpa_reset and "key_mgmt=NONE" in wpa_reset, wpa_reset

        # Verify /api/status is open again, /api/fusscam is locked (HTTP 403), and SSH is disabled after factory reset!
        st, _, raw = run_cgi(api_cgi, "GET", "/api/status", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["auth_enabled"] is False
        st, _, raw = run_cgi(api_cgi, "GET", "/api/fusscam", env_extra=env_extra)
        assert st == 403
        st, _, raw = run_cgi(api_cgi, "GET", "/api/ssh", env_extra=env_extra)
        assert st == 200 and json.loads(raw)["enabled"] is False

        # Fuss NVR Managed Adoption lifecycle (/api/adopt/info -> /api/adopt -> IP lock -> /api/config + /api/debug -> /api/unadopt)
        (mock / "rom/var/www").mkdir(parents=True, exist_ok=True)
        (mock / "var/www").mkdir(parents=True, exist_ok=True)
        (mock / "rom/var/www/index.html").write_text("<html>ORIG_UI</html>\n", encoding="utf-8")
        (mock / "var/www/index.html").write_text("<html>ORIG_UI</html>\n", encoding="utf-8")
        st, _, raw = run_cgi(api_cgi, "GET", "/api/adopt/info", env_extra=env_extra)
        ai0 = json.loads(raw)
        assert st == 200 and ai0["platform"] == "wyze-bulbcam-t41nq" and ai0["model"] == "WYZE-BULBCAM-T41NQ", ai0
        assert ai0["managed"] is False and ai0["rtsp_hd"] == "/ch0" and ai0["rtsp_sd"] == "/ch1", ai0
        assert ai0["capabilities"]["ptz"] is False and ai0["capabilities"]["floodlight"] is True, ai0

        nvr_env = {**env_extra, "REMOTE_ADDR": "10.10.20.1"}
        foreign_env = {**env_extra, "REMOTE_ADDR": "10.10.20.99"}
        st, _, raw = run_cgi(
            api_cgi, "POST", "/api/adopt",
            "nvr_host=192.168.10.1&nvr_ip=10.10.20.1&admin_user=admin&admin_pass=NvrRandomSecretPass24&name=porch_bulb&ntp=10.10.20.1&tz=UTC0",
            headers=csrf, env_extra=nvr_env,
        )
        ad1 = json.loads(raw)
        assert st == 200 and ad1["ok"] is True and ad1["managed"] is True and ad1["streams"] == {"hd": "/ch0", "sd": "/ch1"}, ad1
        splash = (mock / "var/www/index.html").read_text(encoding="utf-8")
        assert "Adopted by NVR" in splash and "192.168.10.1" in splash, splash

        # /api/adopt/info stays unauthenticated even from foreign IP, while /api/status rejects foreign IP with 403
        st, _, raw = run_cgi(api_cgi, "GET", "/api/adopt/info", env_extra=foreign_env)
        ai1 = json.loads(raw)
        assert st == 200 and ai1["managed"] is True and ai1["nvr_host"] == "192.168.10.1" and ai1["password_set"] is True, ai1
        st, _, raw = run_cgi(api_cgi, "GET", "/api/status", env_extra=foreign_env)
        assert st == 403 and json.loads(raw)["error"] == "managed_by_nvr", (st, raw)

        # Managing NVR authenticates cleanly, cannot double-adopt (409), controls floodlight/led/label via /api/config, reads /api/debug
        nvr_auth_b64 = base64.b64encode(b"admin:NvrRandomSecretPass24").decode()
        nvr_auth = {"Authorization": f"Basic {nvr_auth_b64}"}
        nvr_auth_csrf = {**nvr_auth, "X-CCTV-Request": "1"}
        st, _, raw = run_cgi(api_cgi, "POST", "/api/adopt", "nvr_host=other&nvr_ip=10.10.20.1&admin_pass=AnotherPass1234", headers=nvr_auth_csrf, env_extra=nvr_env)
        assert st == 409 and json.loads(raw)["error"] == "already_adopted", (st, raw)
        st, _, raw = run_cgi(api_cgi, "POST", "/api/config", "label=Front%20Bulb&led=0&floodlight=1&brightness=75&ntp=10.10.20.1&tz=EST5EDT", headers=nvr_auth_csrf, env_extra=nvr_env)
        assert st == 200 and json.loads(raw)["ok"] is True, (st, raw)
        st, _, raw = run_cgi(api_cgi, "GET", "/api/config", headers=nvr_auth, env_extra=nvr_env)
        cfg_m = json.loads(raw)
        assert st == 200 and cfg_m["label"] == "Front Bulb" and cfg_m["led"] is False and cfg_m["floodlight"] is True and cfg_m["brightness"] == 75 and cfg_m["tz"] == "EST5EDT", cfg_m
        st, _, raw = run_cgi(api_cgi, "GET", "/api/debug", headers=nvr_auth, env_extra=nvr_env)
        dbg = json.loads(raw)
        assert st == 200 and "uptime_s" in dbg and "mem_free_kb" in dbg and "wifi_rssi_dbm" in dbg, dbg

        # Unadopt with clear_auth=1 restores original /rom/var/www/index.html & re-opens local LAN
        st, _, raw = run_cgi(api_cgi, "POST", "/api/unadopt", "clear_auth=1", headers=nvr_auth_csrf, env_extra=nvr_env)
        un1 = json.loads(raw)
        assert st == 200 and un1["ok"] is True and un1["managed"] is False and un1["auth_cleared"] is True, un1
        assert "ORIG_UI" in (mock / "var/www/index.html").read_text(encoding="utf-8")
        st, _, raw = run_cgi(api_cgi, "GET", "/api/status", env_extra=foreign_env)
        assert st == 200 and json.loads(raw)["auth_enabled"] is False

    print("  [PASS] All 40/40 OpenAPI routes (including Fuss NVR /api/adopt/info, /api/adopt, /api/unadopt, /api/debug, /api/auth, NVR /api/snapshot alias, RTSP both mode, configurable Basic Auth /api/password, /api/rtsp, /api/onvif, /api/ai/live, /api/stream/config, /api/ai/events, /api/stream.mp4, /api/talk), CSRF, HTTP 401/403/405/409 gates, HW PWM7/GPIO, USB storage/ramdisk/recv, keep-boot OTA, console-auth, and factory reset E2E passed!")


if __name__ == "__main__":
    main()
