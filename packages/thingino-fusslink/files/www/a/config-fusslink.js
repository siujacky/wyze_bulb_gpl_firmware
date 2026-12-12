(function () {
  'use strict';

  // Zero-dependency ISO/IEC 18004 Byte-mode QR SVG generator (V1-V10, ECC-M)
  const VER = [null, [10, 1, 16, 0, 0], [16, 1, 28, 0, 0], [26, 1, 44, 0, 0], [18, 2, 32, 0, 0], [24, 2, 43, 0, 0], [16, 4, 27, 0, 0], [18, 4, 31, 0, 0], [22, 2, 38, 2, 39], [22, 3, 36, 2, 37], [26, 4, 43, 1, 44]];
  const ALIGN = [[], [], [6, 18], [6, 22], [6, 26], [6, 30], [6, 34], [6, 22, 38], [6, 24, 42], [6, 26, 46], [6, 28, 50]];
  const GE = new Uint8Array(512), GL = new Uint8Array(256);
  for (let i = 0, x = 1; i < 255; i++) { GE[i] = x; GL[x] = i; x <<= 1; if (x & 256) x ^= 0x11d; }
  for (let i = 255; i < 512; i++) GE[i] = GE[i - 255];
  const gm = (a, b) => (a && b) ? GE[GL[a] + GL[b]] : 0;
  function rsGen(n) { let g = [1]; for (let i = 0; i < n; i++) { const nx = new Array(g.length + 1).fill(0), r = GE[i]; for (let j = 0; j < g.length; j++) { nx[j] ^= g[j]; nx[j + 1] ^= gm(g[j], r); } g = nx; } return g; }
  function rsRem(d, e) { const g = rsGen(e), r = new Uint8Array(e); for (let i = 0; i < d.length; i++) { const f = d[i] ^ r[0]; for (let j = 0; j < e - 1; j++) r[j] = r[j + 1] ^ gm(g[j + 1], f); r[e - 1] = gm(g[e], f); } return r; }
  function bchF(m) { const d = m & 7; let r = d << 10; for (let i = 4; i >= 0; i--) if (r & (1 << (i + 10))) r ^= 0x537 << i; return ((d << 10) | r) ^ 0x5412; }
  function bchV(v) { let r = v << 12; for (let i = 5; i >= 0; i--) if (r & (1 << (i + 12))) r ^= 0x1f25 << i; return (v << 12) | r; }
  function qrSvg(text) {
    const bytes = new TextEncoder().encode(String(text));
    let v = 0;
    for (let i = 1; i <= 10; i++) { const [, b1, d1, b2, d2] = VER[i]; if (4 + (i >= 10 ? 16 : 8) + bytes.length * 8 <= (b1 * d1 + b2 * d2) * 8) { v = i; break; } }
    if (!v) return '';
    const [ec, b1, d1, b2, d2] = VER[v], tot = b1 * d1 + b2 * d2, bits = [];
    const push = (val, n) => { for (let i = n - 1; i >= 0; i--) bits.push((val >> i) & 1); };
    push(4, 4); push(bytes.length, v >= 10 ? 16 : 8); for (let i = 0; i < bytes.length; i++) push(bytes[i], 8);
    push(0, Math.min(4, tot * 8 - bits.length)); while (bits.length & 7) bits.push(0);
    const dcw = new Uint8Array(tot);
    for (let i = 0; i < bits.length / 8; i++) { let b = 0; for (let j = 0; j < 8; j++) b = (b << 1) | bits[i * 8 + j]; dcw[i] = b; }
    for (let i = bits.length / 8, p = 0; i < tot; i++, p ^= 1) dcw[i] = p ? 0x11 : 0xec;
    const dB = [], eB = []; let off = 0;
    for (let i = 0; i < b1; i++, off += d1) { const s = dcw.subarray(off, off + d1); dB.push(s); eB.push(rsRem(s, ec)); }
    for (let i = 0; i < b2; i++, off += d2) { const s = dcw.subarray(off, off + d2); dB.push(s); eB.push(rsRem(s, ec)); }
    const cw = []; for (let i = 0; i < Math.max(d1, d2); i++) for (const b of dB) if (i < b.length) cw.push(b[i]);
    for (let i = 0; i < ec; i++) for (const b of eB) cw.push(b[i]);
    const sz = 17 + 4 * v, mod = Array.from({ length: sz }, () => new Uint8Array(sz)), fun = Array.from({ length: sz }, () => new Uint8Array(sz));
    const setF = (r, c, val) => { if (r >= 0 && r < sz && c >= 0 && c < sz) { mod[r][c] = val ? 1 : 0; fun[r][c] = 1; } };
    for (const [fr, fc] of [[0, 0], [0, sz - 7], [sz - 7, 0]]) for (let dr = -1; dr <= 7; dr++) for (let dc = -1; dc <= 7; dc++) { const d = Math.max(Math.abs(dr - 3), Math.abs(dc - 3)); setF(fr + dr, fc + dc, d !== 2 && d !== 4); }
    for (let i = 8; i < sz - 8; i++) { setF(6, i, !(i & 1)); setF(i, 6, !(i & 1)); }
    for (const r of ALIGN[v]) for (const c of ALIGN[v]) { if ((r < 9 && c < 9) || (r < 9 && c > sz - 9) || (r > sz - 9 && c < 9)) continue; for (let dr = -2; dr <= 2; dr++) for (let dc = -2; dc <= 2; dc++) setF(r + dr, c + dc, Math.max(Math.abs(dr), Math.abs(dc)) !== 1); }
    for (let i = 0; i < 9; i++) if (i !== 6) { setF(8, i, 0); setF(i, 8, 0); }
    for (let i = 0; i < 8; i++) { setF(8, sz - 1 - i, 0); setF(sz - 1 - i, 8, 0); }
    setF(sz - 8, 8, 1);
    if (v >= 7) { const vb = bchV(v); for (let i = 0; i < 18; i++) { const bit = (vb >> i) & 1, a = Math.floor(i / 3), b = sz - 11 + (i % 3); setF(a, b, bit); setF(b, a, bit); } }
    let bi = 0, tb = cw.length * 8;
    for (let col = sz - 1; col >= 1; col -= 2) { if (col === 6) col = 5; const up = (((sz - 1 - col) >> 1) & 1) === 0; for (let st = 0; st < sz; st++) { const r = up ? sz - 1 - st : st; for (let k = 0; k < 2; k++) { const c = col - k; if (!fun[r][c]) { mod[r][c] = bi < tb ? ((cw[bi >> 3] >> (7 - (bi & 7))) & 1) : 0; bi++; } } } }
    const mf = [(r, c) => ((r + c) & 1) === 0, (r) => (r & 1) === 0, (_, c) => c % 3 === 0, (r, c) => (r + c) % 3 === 0, (r, c) => (((r >> 1) + Math.floor(c / 3)) & 1) === 0, (r, c) => ((r * c) & 1) + ((r * c) % 3) === 0, (r, c) => ((((r * c) & 1) + ((r * c) % 3)) & 1) === 0, (r, c) => ((((r + c) & 1) + ((r * c) % 3)) & 1) === 0];
    let best = null, bestP = 1e9;
    for (let m = 0; m < 8; m++) {
      const g = mod.map((row) => row.slice()), fn = mf[m];
      for (let r = 0; r < sz; r++) for (let c = 0; c < sz; c++) if (!fun[r][c] && fn(r, c)) g[r][c] ^= 1;
      const fb = bchF(m);
      for (let i = 0; i < 6; i++) g[8][i] = (fb >> (14 - i)) & 1;
      g[8][7] = (fb >> 8) & 1; g[8][8] = (fb >> 7) & 1; g[7][8] = (fb >> 6) & 1;
      for (let i = 0; i < 6; i++) g[5 - i][8] = (fb >> (5 - i)) & 1;
      for (let i = 0; i < 8; i++) g[8][sz - 1 - i] = (fb >> i) & 1;
      for (let i = 0; i < 7; i++) g[sz - 1 - i][8] = (fb >> (14 - i)) & 1;
      let pen = 0, dark = 0;
      for (let r = 0; r < sz; r++) { let rR = 1, rC = 1; for (let c = 0; c < sz; c++) { dark += g[r][c]; if (c > 0) { if (g[r][c] === g[r][c - 1]) { if (++rR === 5) pen += 3; else if (rR > 5) pen++; } else rR = 1; if (g[c][r] === g[c - 1][r]) { if (++rC === 5) pen += 3; else if (rC > 5) pen++; } else rC = 1; } if (r < sz - 1 && c < sz - 1 && g[r][c] === g[r][c + 1] && g[r][c] === g[r + 1][c] && g[r][c] === g[r + 1][c + 1]) pen += 3; } }
      pen += Math.floor(Math.abs(dark * 20 - sz * sz * 10) / (sz * sz)) * 10;
      if (pen < bestP) { bestP = pen; best = g; }
    }
    const pad = 3, full = sz + pad * 2;
    let d = '';
    for (let r = 0; r < sz; r++) for (let c = 0; c < sz; c++) if (best[r][c]) d += 'M' + (c + pad) + ',' + (r + pad) + 'h1v1h-1z';
    return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 ' + full + ' ' + full + '" shape-rendering="crispEdges"><rect width="' + full + '" height="' + full + '" fill="#fff"/><path d="' + d + '" fill="#000"/></svg>';
  }

  const byId = (id) => document.getElementById(id);
  const form = byId('fcForm');
  const elEnabled = byId('fc_enabled');
  const elLabel = byId('fc_label');
  const elStream = byId('fc_stream');
  const elServer = byId('fc_server');
  const elSave = byId('fc_save');
  const elPair = byId('fc_pair');
  const elUnpair = byId('fc_unpair');
  const elReload = byId('fc_reload');
  const elBadge = byId('fc_badge');
  const elState = byId('fc_state');
  const elCamId = byId('fc_cam_id');
  const elViewers = byId('fc_viewers');
  const elPtz = byId('fc_ptz');
  const elStats = byId('fc_stats');
  const elErr = byId('fc_err_box');
  const elCodecWarn = byId('fc_codec_warn');
  const elCodecWarnText = byId('fc_codec_warn_text');
  const elPairCard = byId('fc_pair_card');
  const elPairCode = byId('fc_pair_code');
  const elPairExp = byId('fc_pair_exp');
  const elClaimLink = byId('fc_claim_link');
  const elQr = byId('fc_qr');
  const elCopyUrl = byId('fc_copy_url');

  let formDirty = false;
  let lastClaimUrl = '';
  let lastData = null;
  let hadPairCard = false;
  let pollTimer = null;

  function toast(msg, kind) {
    if (typeof showAlert === 'function') showAlert(kind === 'danger' ? 'danger' : (kind || 'info'), msg, 4000);
  }

  function setBusy(on, msg) {
    [elSave, elPair, elUnpair, elReload].forEach((b) => { if (b) b.disabled = on; });
    if (on && typeof showBusy === 'function') showBusy(msg || 'Working…');
    if (!on && typeof hideBusy === 'function') hideBusy();
  }

  function updateCodecWarning(d) {
    if (!d || !elCodecWarn) return;
    const sel = elStream.value === 'hd' ? 'hd' : 'sd';
    const fmt = String(sel === 'hd' ? (d.stream0_format || 'H264') : (d.stream1_format || 'H264')).toUpperCase();
    const ep = sel === 'hd' ? (d.stream0_endpoint || 'ch0') : (d.stream1_endpoint || 'ch1');
    if (fmt && fmt !== 'H264' && fmt !== 'AVC') {
      elCodecWarn.classList.remove('d-none');
      elCodecWarnText.textContent = 'Selected stream (' + ep + ') is set to ' + fmt + '. Browser live playback on fuss-cam.us requires H264 — change the stream codec to H264 in Streamer settings.';
    } else {
      elCodecWarn.classList.add('d-none');
    }
  }

  function renderStatus(d, syncInputs) {
    lastData = d;
    if (syncInputs && !formDirty) {
      elEnabled.checked = Boolean(d.enabled);
      if (typeof d.label === 'string') elLabel.value = d.label;
      if (d.stream === 'hd' || d.stream === 'sd') elStream.value = d.stream;
      if (typeof d.server === 'string' && d.server) elServer.value = d.server;
    }

    const st = String(d.state || (d.enabled ? 'connecting' : 'disabled'));
    let badgeTxt = 'Disabled';
    let badgeCls = 'badge text-bg-secondary';
    if (d.streaming) { badgeTxt = 'Streaming'; badgeCls = 'badge text-bg-primary'; }
    else if (d.connected && !d.claimed && d.pair_code) { badgeTxt = 'Online · Waiting to Pair'; badgeCls = 'badge text-bg-info'; }
    else if (d.connected) { badgeTxt = 'Online · Standby'; badgeCls = 'badge text-bg-success'; }
    else if (st === 'pairing') { badgeTxt = 'Waiting to Pair'; badgeCls = 'badge text-bg-info'; }
    else if (st === 'revoked') { badgeTxt = 'Revoked / Unlinked'; badgeCls = 'badge text-bg-danger'; }
    else if (d.enabled) { badgeTxt = 'Connecting…'; badgeCls = 'badge text-bg-warning'; }

    elBadge.textContent = badgeTxt;
    elBadge.className = badgeCls;
    elState.textContent = st;
    elCamId.textContent = d.registered && d.cam_id ? (d.cam_id.slice(0, 16) + '…') : 'Not paired';
    elViewers.textContent = String(d.active_viewers || 0);
    elPtz.textContent = d.ptz_available ? 'Enabled (Native Motors + 8 Presets)' : 'Not detected (fixed camera)';
    const kb = Math.round((Number(d.bytes_sent) || 0) / 1024);
    elStats.textContent = (Number(d.frames_sent) || 0) + ' frames · ' + (kb >= 1024 ? ((kb / 1024).toFixed(1) + ' MB') : (kb + ' KB'));

    elUnpair.classList.toggle('d-none', !d.registered);
    elPair.innerHTML = d.registered
      ? '<i class="bi bi-qr-code me-1"></i> Re-Pair Camera'
      : '<i class="bi bi-qr-code me-1"></i> Pair Camera';

    if (d.last_error) {
      elErr.textContent = d.last_error;
      elErr.classList.remove('d-none');
    } else {
      elErr.classList.add('d-none');
    }

    const nowSec = Math.floor(Date.now() / 1000);
    const exp = Number(d.pair_expires_at) || 0;
    const validClaim = typeof d.claim_url === 'string' && /^https:\/\//i.test(d.claim_url);
    const showPair = !d.claimed && Boolean(d.pair_code) && validClaim && (!exp || exp > nowSec);
    if (showPair) {
      hadPairCard = true;
      elPairCard.classList.remove('d-none');
      elPairCode.textContent = d.pair_code;
      elClaimLink.href = d.claim_url;
      if (lastClaimUrl !== d.claim_url) {
        lastClaimUrl = d.claim_url;
        elQr.innerHTML = qrSvg(d.claim_url);
      }
      if (exp > nowSec) {
        const rem = exp - nowSec;
        elPairExp.textContent = Math.floor(rem / 60) + 'm ' + (rem % 60) + 's left';
      } else {
        elPairExp.textContent = 'Active';
      }
    } else {
      if (hadPairCard && d.claimed) {
        toast('Camera paired on fuss-cam.us — pairing code cleared.', 'success');
      }
      hadPairCard = false;
      elPairCard.classList.add('d-none');
      elPairCode.textContent = '------';
      elQr.innerHTML = '';
      elClaimLink.href = 'https://fuss-cam.us';
      lastClaimUrl = '';
    }

    updateCodecWarning(d);
    schedulePoll(showPair ? 1500 : 4000);
  }

  async function apiCall(method, body) {
    const opts = { method, headers: { Accept: 'application/json' } };
    if (body) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(body);
    }
    const res = await fetch('/x/json-config-fusslink.cgi', opts);
    const data = await res.json().catch(() => ({}));
    if (!res.ok || data.ok === false) {
      throw new Error(data.error || ('HTTP ' + res.status));
    }
    return data;
  }

  async function refresh(syncInputs) {
    try {
      const data = await apiCall('GET');
      renderStatus(data, syncInputs);
    } catch (err) {
      if (syncInputs) toast('Failed loading Fuss-Cam status: ' + err.message, 'danger');
      schedulePoll(hadPairCard ? 1500 : 4000);
    }
  }

  [elEnabled, elLabel, elStream].forEach((el) => {
    el.addEventListener('change', () => {
      formDirty = true;
      updateCodecWarning(lastData);
    });
  });

  form.addEventListener('submit', async (ev) => {
    ev.preventDefault();
    setBusy(true, 'Saving Fuss-Cam settings…');
    try {
      const data = await apiCall('POST', {
        action: 'save',
        enabled: elEnabled.checked,
        label: elLabel.value.trim(),
        stream: elStream.value,
      });
      formDirty = false;
      renderStatus(data, true);
      toast('Fuss-Cam settings saved.', 'success');
    } catch (err) {
      toast('Save failed: ' + err.message, 'danger');
    } finally {
      setBusy(false);
    }
  });

  elPair.addEventListener('click', async () => {
    setBusy(true, 'Requesting 5-minute Pairing OTP from fuss-cam.us…');
    try {
      const data = await apiCall('POST', {
        action: 'pair',
        label: elLabel.value.trim(),
        stream: elStream.value,
      });
      formDirty = false;
      renderStatus(data, true);
      toast('Pairing OTP issued! Scan QR or open fuss-cam.us to claim.', 'success');
    } catch (err) {
      toast('Pairing failed: ' + err.message, 'danger');
    } finally {
      setBusy(false);
    }
  });

  elUnpair.addEventListener('click', async () => {
    if (!confirm('Unpair this camera from fuss-cam.us and disable cloud streaming?')) return;
    setBusy(true, 'Unpairing camera…');
    try {
      const data = await apiCall('POST', { action: 'unpair' });
      formDirty = false;
      renderStatus(data, true);
      toast('Camera unpaired and cloud link disabled.', 'info');
    } catch (err) {
      toast('Unpair failed: ' + err.message, 'danger');
    } finally {
      setBusy(false);
    }
  });

  elReload.addEventListener('click', () => { formDirty = false; refresh(true); });

  elCopyUrl.addEventListener('click', async () => {
    if (!lastClaimUrl) return;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(lastClaimUrl);
        toast('Pairing link copied.', 'success');
      }
    } catch {
      toast('Copy failed — use the Open button instead.', 'warning');
    }
  });

  function schedulePoll(ms) {
    if (pollTimer) clearTimeout(pollTimer);
    pollTimer = setTimeout(() => {
      if (document.hidden) {
        schedulePoll(ms);
      } else {
        refresh(false);
      }
    }, ms);
  }

  refresh(true);
  schedulePoll(4000);
})();
