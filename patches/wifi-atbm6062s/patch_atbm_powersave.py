#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0
"""
Patch ATBM6062S Wi-Fi driver (hal_apollo) to:
  1. Clear WIPHY_FLAG_PS_ON_BY_DEFAULT so STA Wi-Fi power-save starts OFF
     (zero beacon-sleep jitter for low-latency H.264 RTSP/fMP4 streaming).
  2. Expose cfg80211 .set_power_mgmt = ieee80211_set_power_mgmt unconditionally
     (upstream mistakenly gated it under #ifdef CONFIG_ATBM_SMPS, making
     `iwconfig wlan0 power off` fail with -EOPNOTSUPP).
  3. Keep sdata->u.mgd.powersave and sdata->u.mgd.powersave_enable synchronized
     and initialized to false so ATBM firmware stays in WSM_PSM_ACTIVE unless
     explicitly enabled by userspace.

Uses CRLF-preserving Python edits so mixed CRLF/LF upstream driver sources
never fail unified-diff patch application.
"""
from __future__ import annotations

import pathlib
import re
import sys


def read_raw(p: pathlib.Path) -> str:
    return p.read_bytes().decode("utf-8", errors="surrogateescape")


def write_raw(p: pathlib.Path, txt: str) -> None:
    p.write_bytes(txt.encode("utf-8", errors="surrogateescape"))


def patch_main_c(root: pathlib.Path) -> None:
    p = root / "hal_apollo/main.c"
    s = read_raw(p)
    if "WIPHY_FLAG_PS_ON_BY_DEFAULT" in s:
        print("[OK] hal_apollo/main.c already disables WIPHY_FLAG_PS_ON_BY_DEFAULT")
        return
    m = re.search(r"(\r?\n)(\t+hw->wiphy->n_addresses = ATBM_WIFI_MAX_VIFS;)", s)
    assert m, f"Anchor 'hw->wiphy->n_addresses = ATBM_WIFI_MAX_VIFS;' not found in {p}"
    nl = m.group(1)
    rep = (
        f"{nl}\t/* Disable Wi-Fi STA power-save by default for low-latency IP camera streaming */"
        f"{nl}\thw->wiphy->flags &= ~WIPHY_FLAG_PS_ON_BY_DEFAULT;"
        f"{nl}{m.group(2)}"
    )
    s = s[: m.start()] + rep + s[m.end() :]
    write_raw(p, s)
    print("[OK] Patched hal_apollo/main.c: cleared WIPHY_FLAG_PS_ON_BY_DEFAULT")


def patch_cfg_c(root: pathlib.Path) -> None:
    p = root / "hal_apollo/mac80211/cfg.c"
    s = read_raw(p)
    if "sdata->u.mgd.powersave_enable = enabled;" in s:
        print("[OK] hal_apollo/mac80211/cfg.c already exposes set_power_mgmt")
        return

    # 1) Close #ifdef CONFIG_ATBM_SMPS before ieee80211_set_power_mgmt, sync powersave_enable,
    #    and remove the misplaced trailing #endif right after ieee80211_set_power_mgmt.
    pat_fn = re.compile(
        r"(return err;\r?\n\}\r?\n\r?\n)"
        r"(static int ieee80211_set_power_mgmt\(struct wiphy \*wiphy, struct net_device \*dev,\r?\n"
        r"\s+bool enabled, int timeout\)\r?\n"
        r"\{\r?\n.*?"
        r"if \(enabled == sdata->u\.mgd\.powersave &&\r?\n"
        r"\s+timeout == sdata->dynamic_ps_forced_timeout\)\r?\n"
        r"\s+return 0;\r?\n\r?\n"
        r"\s+sdata->u\.mgd\.powersave = enabled;\r?\n"
        r"\s+sdata->dynamic_ps_forced_timeout = timeout;\r?\n"
        r".*?return 0;\r?\n\})\r?\n#endif(\r?\n)",
        re.S,
    )
    m = pat_fn.search(s)
    assert m, f"Could not locate ieee80211_set_power_mgmt block inside #ifdef CONFIG_ATBM_SMPS in {p}"
    nl = "\r\n" if "\r\n" in m.group(0) else "\n"
    fn_body = m.group(2)
    fn_body = re.sub(
        r"if \(enabled == sdata->u\.mgd\.powersave &&\r?\n(\s+)timeout == sdata->dynamic_ps_forced_timeout\)",
        f"if (enabled == sdata->u.mgd.powersave &&{nl}\\1enabled == sdata->u.mgd.powersave_enable &&{nl}\\1timeout == sdata->dynamic_ps_forced_timeout)",
        fn_body,
        count=1,
    )
    fn_body = re.sub(
        r"(\s+)sdata->u\.mgd\.powersave = enabled;(\r?\n)",
        f"\\1sdata->u.mgd.powersave = enabled;\\2\\1sdata->u.mgd.powersave_enable = enabled;\\2",
        fn_body,
        count=1,
    )
    assert "sdata->u.mgd.powersave_enable = enabled;" in fn_body
    new_block = f"{m.group(1)}#endif{nl}{nl}{fn_body}{m.group(3)}"
    s = s[: m.start()] + new_block + s[m.end() :]

    # 2) Expose .set_power_mgmt unconditionally in mac80211_config_ops
    pat_ops = re.compile(
        r"#ifdef CONFIG_ATBM_SMPS\r?\n(\t\.set_power_mgmt = ieee80211_set_power_mgmt,\r?\n)#endif\r?\n"
    )
    s, n_ops = pat_ops.subn(r"\1", s, count=1)
    assert n_ops == 1, f"Could not unwrap .set_power_mgmt in mac80211_config_ops in {p}"

    write_raw(p, s)
    print("[OK] Patched hal_apollo/mac80211/cfg.c: exposed ieee80211_set_power_mgmt & synced powersave_enable")


def patch_mlme_c(root: pathlib.Path) -> None:
    p = root / "hal_apollo/mac80211/mlme.c"
    s = read_raw(p)
    changed = False

    # 1) Unconditionally honor mgd->powersave in ieee80211_powersave_allowed()
    pat_allow = re.compile(
        r"#ifdef CONFIG_ATBM_SMPS\r?\n(\tif \(!mgd->powersave\)\r?\n\t\treturn false;\r?\n)#endif\r?\n"
    )
    if pat_allow.search(s):
        s, n = pat_allow.subn(r"\1", s, count=1)
        assert n == 1
        changed = True

    # 2) Default STA powersave & powersave_enable to false in ieee80211_sta_setup_sdata()
    if "ifmgd->powersave_enable = false;" not in s:
        pat_init = re.compile(r"(\tifmgd->flags = 0;)(\r?\n)")
        m = pat_init.search(s)
        assert m, f"Could not find 'ifmgd->flags = 0;' in {p}"
        nl = m.group(2)
        rep = (
            f"{m.group(1)}{nl}"
            f"\tifmgd->powersave = false;{nl}"
            f"\tifmgd->powersave_enable = false;{nl}"
        )
        s = s[: m.start()] + rep + s[m.end() :]
        changed = True

    if changed:
        write_raw(p, s)
        print("[OK] Patched hal_apollo/mac80211/mlme.c: STA powersave defaults OFF & always checked")
    else:
        print("[OK] hal_apollo/mac80211/mlme.c already patched")


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit(f"Usage: {sys.argv[0]} <wifi-atbm6062s-build-dir>")
    root = pathlib.Path(sys.argv[1])
    patch_main_c(root)
    patch_cfg_c(root)
    patch_mlme_c(root)


if __name__ == "__main__":
    main()
