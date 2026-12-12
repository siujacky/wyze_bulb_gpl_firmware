#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-2.0-only
"""
patch_daynightd_t41.py - Idempotently patch Thingino's thingino-daynightd for Ingenic T41NQ:
  1. Parse T41 /proc/jz/isp/isp-m0 fields (EVLog2, ExposureValue, TotalGainDb,
     AeIntegrationTime, AeMaxIntegrationTime, AeAGain, AeMaxAGain, AeDGain,
     AeIspDGain, AeMaxIspDGain, AWBWeightedRgain, AWBWeightedBgain,
     AWBColorTemperature) so daynightd reads real exposure instead of -1.
  2. Fix upstream initial_mode clobber bug (g_state.initial_mode_set = false
     immediately after applying initial_mode) and default fallback to DAY when
     initial_mode=="day" or ISP telemetry is unavailable.
  3. Honor daynight.force_mode by skipping automatic hysteresis while forced.
  4. Increase /sbin/ircut default solenoid pulse (IRCUT_PULSE_US) from 10 ms to
     100 ms (100000 us) for reliable Wyze Bulb Cam H-bridge actuation.
"""
from __future__ import annotations

import pathlib
import sys


def patch_daynightd_c(path: pathlib.Path) -> None:
    s = path.read_text(encoding="utf-8")
    changed = False

    # 1. Add T41 /proc/jz/isp/isp-m0 field parsers inside parse_isp_m0()
    t41_anchor = (
        '        else if (strstr(line, "ISP WB color temperature:"))\n'
        '            sscanf(line, "ISP WB color temperature: %d", &s->wb_color_temp);\n'
        '    }\n'
        '    fclose(fp);\n'
        '\n'
        '    /* T31 does not expose ISP total gain; approximate from available gains.\n'
        '     * Use EV log2 as the primary decision signal. */\n'
        '    s->total_gain = -1;  /* not available in isp-m0 */'
    )
    t41_replacement = (
        '        else if (strstr(line, "ISP WB color temperature:"))\n'
        '            sscanf(line, "ISP WB color temperature: %d", &s->wb_color_temp);\n'
        '        /* Ingenic T41 /proc/jz/isp/isp-m0 field names */\n'
        '        else if (strncmp(line, "AeIntegrationTime :", 19) == 0)\n'
        '            sscanf(line, "AeIntegrationTime : %d", &s->integration_time);\n'
        '        else if (strncmp(line, "AeMaxIntegrationTime :", 22) == 0)\n'
        '            sscanf(line, "AeMaxIntegrationTime : %d", &s->max_integration_time);\n'
        '        else if (strncmp(line, "AeAGain :", 9) == 0)\n'
        '            sscanf(line, "AeAGain : %d", &s->analog_gain);\n'
        '        else if (strncmp(line, "AeMaxAGain :", 12) == 0)\n'
        '            sscanf(line, "AeMaxAGain : %d", &s->max_analog_gain);\n'
        '        else if (strncmp(line, "AeDGain :", 9) == 0)\n'
        '            sscanf(line, "AeDGain : %d", &s->digital_gain);\n'
        '        else if (strncmp(line, "AeIspDGain :", 12) == 0)\n'
        '            sscanf(line, "AeIspDGain : %d", &s->isp_digital_gain);\n'
        '        else if (strncmp(line, "AeMaxIspDGain :", 15) == 0)\n'
        '            sscanf(line, "AeMaxIspDGain : %d", &s->max_isp_digital_gain);\n'
        '        else if (strncmp(line, "TotalGainDb :", 13) == 0)\n'
        '            sscanf(line, "TotalGainDb : %d", &s->total_gain);\n'
        '        else if (strncmp(line, "ExposureValue :", 15) == 0)\n'
        '            sscanf(line, "ExposureValue : %d", &s->ev);\n'
        '        else if (strncmp(line, "EVLog2 :", 8) == 0)\n'
        '            sscanf(line, "EVLog2 : %d", &s->ev_log2);\n'
        '        else if (strncmp(line, "AWBWeightedRgain:", 17) == 0)\n'
        '            sscanf(line, "AWBWeightedRgain: %d", &s->wb_rgain);\n'
        '        else if (strncmp(line, "AWBWeightedBgain:", 17) == 0)\n'
        '            sscanf(line, "AWBWeightedBgain: %d", &s->wb_bgain);\n'
        '        else if (strncmp(line, "AWBColorTemperature:", 20) == 0)\n'
        '            sscanf(line, "AWBColorTemperature: %d", &s->wb_color_temp);\n'
        '    }\n'
        '    fclose(fp);\n'
        '\n'
        '    /* Preserve TotalGainDb on T41 (init_sample already defaults total_gain=-1 on T31).\n'
        '     * Use EV log2 as the primary decision signal. */'
    )
    if 'strncmp(line, "EVLog2 :", 8)' not in s:
        assert t41_anchor in s, f"parse_isp_m0 anchor not found in {path}"
        s = s.replace(t41_anchor, t41_replacement, 1)
        changed = True

    # 2. Fix initial_mode_set / anti_flap_cooldown clobber right after applying initial_mode
    init_anchor = (
        '    g_state.running = true;\n'
        '    g_state.current_mode = MODE_UNKNOWN;\n'
        '\n'
        '    /* Apply initial mode (if configured) before first sensor read.\n'
        '       This immediately sets up IRCUT/IR LEDs so the camera isn\'t in\n'
        '       an undefined state during the first sensor sampling cycles.\n'
        '       Normal hysteresis then takes over — the initial mode will\n'
        '       "linger" if sensor readings stay in the hysteresis zone. */\n'
        '    if (g_config.initial_mode[0] != \'\\0\') {\n'
        '        daynight_mode_t init_mode = MODE_UNKNOWN;\n'
        '        if (strcmp(g_config.initial_mode, "day") == 0)\n'
        '            init_mode = MODE_DAY;\n'
        '        else if (strcmp(g_config.initial_mode, "night") == 0)\n'
        '            init_mode = MODE_NIGHT;\n'
        '        if (init_mode != MODE_UNKNOWN) {\n'
        '            apply_mode(init_mode);\n'
        '            g_state.current_mode = init_mode;\n'
        '            g_state.initial_mode_set = true;\n'
        '            g_state.anti_flap_cooldown = 30 / 2;\n'
        '            log_message(LOG_INFO, "Initial mode applied: %s (from config)",\n'
        '                        g_config.initial_mode);\n'
        '        }\n'
        '    }\n'
        '\n'
        '    g_state.brightness_index = 0;\n'
        '    g_state.night_count = 0;\n'
        '    g_state.day_count = 0;\n'
        '    g_state.initial_mode_set = false;\n'
        '    g_state.anti_flap_cooldown = 0;\n'
        '    g_state.initial_night_confirm = 0;\n'
        '    g_state.initial_day_confirm = 0;\n'
        '    g_state.initial_fallback_countdown = g_config.night_count_threshold * 3;'
    )
    init_replacement = (
        '    g_state.running = true;\n'
        '    g_state.current_mode = MODE_UNKNOWN;\n'
        '    g_state.brightness_index = 0;\n'
        '    g_state.night_count = 0;\n'
        '    g_state.day_count = 0;\n'
        '    g_state.initial_mode_set = false;\n'
        '    g_state.anti_flap_cooldown = 0;\n'
        '    g_state.initial_night_confirm = 0;\n'
        '    g_state.initial_day_confirm = 0;\n'
        '    g_state.initial_fallback_countdown = g_config.night_count_threshold * 3;\n'
        '\n'
        '    /* Apply initial mode (if configured) before first sensor read.\n'
        '       This immediately sets up IRCUT/IR LEDs so the camera isn\'t in\n'
        '       an undefined state during the first sensor sampling cycles.\n'
        '       Normal hysteresis then takes over — the initial mode will\n'
        '       "linger" if sensor readings stay in the hysteresis zone. */\n'
        '    if (g_config.initial_mode[0] != \'\\0\') {\n'
        '        daynight_mode_t init_mode = MODE_UNKNOWN;\n'
        '        if (strcmp(g_config.initial_mode, "day") == 0)\n'
        '            init_mode = MODE_DAY;\n'
        '        else if (strcmp(g_config.initial_mode, "night") == 0)\n'
        '            init_mode = MODE_NIGHT;\n'
        '        if (init_mode != MODE_UNKNOWN) {\n'
        '            apply_mode(init_mode);\n'
        '            g_state.current_mode = init_mode;\n'
        '            g_state.initial_mode_set = true;\n'
        '            g_state.anti_flap_cooldown = 30 / 2;\n'
        '            log_message(LOG_INFO, "Initial mode applied: %s (from config)",\n'
        '                        g_config.initial_mode);\n'
        '        }\n'
        '    }'
    )
    if init_anchor in s:
        s = s.replace(init_anchor, init_replacement, 1)
        changed = True
    else:
        assert init_replacement in s, f"initial_mode anchor not found in {path}"

    # 3. Respect daynight.force_mode during main hysteresis loop so forced mode stays locked
    force_anchor = (
        '        strncpy(last_force_mode, g_config.force_mode, sizeof(last_force_mode) - 1);\n'
        '\n'
        '        /* --- Main hysteresis --- */\n'
        '        int sig = s.primary_signal;\n'
        '        int night_thr = s.night_threshold;\n'
        '        int day_thr = s.day_threshold;\n'
        '        daynight_mode_t target_mode = g_state.current_mode;\n'
        '\n'
        '        if (g_state.current_mode == MODE_DAY) {'
    )
    force_replacement = (
        '        strncpy(last_force_mode, g_config.force_mode, sizeof(last_force_mode) - 1);\n'
        '\n'
        '        /* --- Main hysteresis (skipped while daynight.force_mode is active) --- */\n'
        '        int sig = s.primary_signal;\n'
        '        int night_thr = s.night_threshold;\n'
        '        int day_thr = s.day_threshold;\n'
        '        daynight_mode_t target_mode = g_state.current_mode;\n'
        '\n'
        '        if (now_forced) {\n'
        '            g_state.night_count = 0;\n'
        '            g_state.day_count = 0;\n'
        '        } else if (g_state.current_mode == MODE_DAY) {'
    )
    if 'if (now_forced) {\n            g_state.night_count = 0;' not in s:
        assert force_anchor in s, f"force_mode hysteresis anchor not found in {path}"
        s = s.replace(force_anchor, force_replacement, 1)
        changed = True

    if changed:
        path.write_text(s, encoding="utf-8", newline="\n")
        print(f"[OK] Patched {path} for T41 ISP-m0 parsing, initial_mode, and force_mode lock")
    else:
        print(f"[OK] {path} already patched for T41")


def patch_ircut(path: pathlib.Path) -> None:
    s = path.read_text(encoding="utf-8")
    old_p = ': "${IRCUT_PULSE_US:=10000}"'
    new_p = ': "${IRCUT_PULSE_US:=100000}"'
    if old_p in s:
        path.write_text(s.replace(old_p, new_p, 1), encoding="utf-8", newline="\n")
        print(f"[OK] Patched {path} IRCUT_PULSE_US=100000 (100 ms)")
    else:
        assert new_p in s, f"IRCUT_PULSE_US not found in {path}"
        print(f"[OK] {path} already uses IRCUT_PULSE_US=100000")


def main() -> None:
    assert len(sys.argv) == 2, f"Usage: {sys.argv[0]} <thingino-daynightd/files dir>"
    d = pathlib.Path(sys.argv[1])
    patch_daynightd_c(d / "daynightd.c")
    patch_ircut(d / "ircut")


if __name__ == "__main__":
    main()
