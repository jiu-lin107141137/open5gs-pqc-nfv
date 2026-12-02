#!/usr/bin/env python3
"""Aggregate the four-profile formal matrix (classical / pqc / qkd / pqc-qkd,
gate 1.2, plan formal-qkd4-full.json) into tables, figures and SUMMARY.md.

The two-profile script aggregate_formal.py is left unchanged (it reproduces the
finished ctrl-on report); this script reuses its loaders' definitions and
statistics helpers.

Inputs (read-only):
  --vmb   VM B formal tree   validation-results/latency/qkd4/uev2/sctpctrl-ctrl-on/formal
          <profile>/ueNNN/repR/<run_id>/{registrations.csv,summary.json,metadata.json,
          status.json,vma.json,resources.csv}
  --vma   VM A evidence root (directory that contains vma-latency-gate/<run_id>/):
          monitor/{sbi-bytes.csv,resources.csv,qkdn-resources.csv,km-bytes.csv},
          window/<nf>.log (container logs clipped to the gate window [t0, end)).
          Optional: without it only the VM B part is analysed (preview) and every
          missing VM A item is listed under problems.
  --plan  the plan file; only runs made by this plan (vma.json plan_sha256) count.

Definitions (as in aggregate_formal.py unless stated):
  * window = [T0, T0 + duration_s) on the UE clock; SBI / KM bins whose start lies in
    [floor(T0), floor(T0) + duration_s); CPU samples whose UTC lies in the window.
  * TLS handshakes / QKD key use are counted from the NF client logs in
    [T0 - 1 s, T0 + duration_s) (the gate's own post-check counts run to the end of
    VM B clean-up and are kept for reference only).
  * first registration of a run = the earliest Registration Request of the run (the
    first UE after a fresh core rebuild); it carries the first SBI connection set-up
    and, for QKD profiles, the wait for the first QKD key.  Reported separately and
    also kept inside "initial".
  * KM traffic = NF <-> KME bytes (QKDN bridge capture), never added to SBI bytes.
  * QKDN CPU = manager + 9 KME containers, never added to the 9 SBI NF CPU sum.
Statistics: two-stage cluster bootstrap (runs, then flows) for latency; Welch CI over
the 3 vs 3 run means for run-level metrics.  Pre-declared contrasts (no multiplicity
correction; read them as estimates with intervals, not as tests):
  pqc - classical, qkd - classical, pqc-qkd - classical, pqc-qkd - pqc.
Runs flagged qkd_fallback / tls_kex_mismatch / tls_cipher_mismatch / unexpected_psk
are excluded from pooling and listed.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import math
import re
import sys
from pathlib import Path

import numpy as np
import pandas as pd

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
from matplotlib.ticker import FuncFormatter  # noqa: E402
from scipy import stats  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aggregate_formal import (INK, INK2, MUTED, SURFACE, cluster_boot, header, pct,  # noqa: E402
                              save, style, utc)

PROFILES = ('classical', 'pqc', 'qkd', 'pqc-qkd')
LABEL = {'classical': 'Classical (X25519 + RSA-PSS)',
         'pqc': 'PQC (X25519MLKEM768 + ML-DSA-65)',
         'qkd': 'QKD (QKDN PSK only, psk_ke)',
         'pqc-qkd': 'PQC+QKD (PSK + X25519MLKEM768, psk_dhe_ke)'}
SHORT = {'classical': 'Classical', 'pqc': 'PQC', 'qkd': 'QKD', 'pqc-qkd': 'PQC+QKD'}
# reference palette (dataviz references/palette.md) categorical slots 1-4, light mode;
# adjacent-pair check passed (CVD worst 11.8, normal worst 23.8); contrast < 3:1 for
# slots 2-4 -> every line is direct-labelled, markers differ, tables accompany figures.
COLOR = {'classical': '#257de0', 'pqc': '#f47230', 'qkd': '#00b894', 'pqc-qkd': '#f2a600'}
MARKER = {'classical': 'o', 'pqc': 's', 'qkd': '^', 'pqc-qkd': 'D'}
CONTRASTS = (('pqc', 'classical'), ('qkd', 'classical'), ('pqc-qkd', 'classical'), ('pqc-qkd', 'pqc'))
EXCLUDE_FLAGS = {'qkd_fallback', 'tls_kex_mismatch', 'tls_cipher_mismatch', 'unexpected_psk'}
SBI_NFS = ('amf', 'ausf', 'udm', 'udr', 'pcf', 'smf', 'bsf', 'nrf', 'nssf')
CPU_ENTITIES = SBI_NFS + ('upf', 'db', 'tcpdump', 'tcpdump-km', 'host')
KEX = {'classical': 'dhe', 'pqc': 'dhe', 'qkd': 'psk_ke', 'pqc-qkd': 'psk_dhe_ke'}
KINDS = ('rereg', 'initial')
TLS_PRE_MARGIN_S = 1.0
# Latency end point (set from --endpoint in main): 'accept' = Registration Accept received,
# 'pdu' = 'PDU Session establishment is successful' (registration + PDU session). Start is always
# the first Registration Request of the flow (UE log, UE clock).
ENDPOINT = 'accept'
EP_ARROW = {'accept': 'Request → Accept', 'pdu': 'Request → PDU Session established'}
EP_ASCII = {'accept': 'Request -> Accept', 'pdu': 'Request -> PDU Session established'}
EP_DEF = {'accept': 'first Registration Request → Registration Accept received',
          'pdu': 'first Registration Request → PDU Session establishment is successful (registration + PDU session)'}
TS_RE = re.compile(r'^(\d{4}-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?Z)\s')
NEEDLES = {'keys_consumed': '[QKDN-PSK] SBI client connection key identity fingerprint=',
           'prefetched': '[QKDN-PSK] SBI client prefetched key identity fingerprint=',
           'key_request_failures': 'QKDN key request failed',
           'key_http_errors': 'QKDN key request returned HTTP',      # e.g. HTTP 400 on an expired grant
           'key_invalid_response': 'QKDN key API returned an invalid key response',
           'keys_discarded': '[QKDN-PSK] SBI client discarded expiring prefetched key',
           'no_prefetched_key': 'No prefetched QKD key',
           'certificate_refused': 'Certificate handshake refused for QKD SBI peer',
           'handshake_failed': 'SBI TLS handshake failed'}


def tag(c: tuple) -> str:
    return f'{SHORT[c[0]]} - {SHORT[c[1]]}'


# ------------------------------------------------------------------ loading
def find_dir(root: Path | None, rid: str, name: str) -> Path | None:
    if root is None:
        return None
    for cand in (root / 'vma-latency-gate' / rid / name, root / rid / name):
        if cand.is_dir():
            return cand
    return None


def load_runs(vmb: Path, vma: Path | None, plan_sha: str):
    runs, flows, problems, excluded, hs_events = [], [], [], [], []
    for summ in sorted(vmb.glob('*/ue*/rep*/*/summary.json')):
        d = summ.parent
        prof, uedir, repdir = d.parts[-4], d.parts[-3], d.parts[-2]
        if prof not in PROFILES:
            continue
        s = json.loads(summ.read_text())
        m = json.loads((d / 'metadata.json').read_text())
        st = json.loads((d / 'status.json').read_text())
        try:
            v = json.loads((d / 'vma.json').read_text())
        except FileNotFoundError:
            problems.append(f'{d.name}: no vma.json (skipped)')
            continue
        if v.get('plan_sha256') != plan_sha:
            continue                                   # another plan's run in the same tree
        ok = (st.get('status') == 'COMPLETED' and v.get('vma_ok') is True
              and s.get('valid_for_formal_analysis') is True)
        if not ok:
            problems.append(f'{d.name}: not a counted formal run (skipped)')
            continue
        flags = list(v.get('flags') or [])
        bad = sorted(EXCLUDE_FLAGS & set(flags))
        t0 = utc(m['t0_utc'])
        dur = float(m['duration_s'])
        pc = v.get('post_check') or {}
        pr = v.get('prepare') or {}
        r = {'run_id': d.name, 'profile': prof, 'ues': int(uedir[2:]), 'rep': int(repdir[3:]),
             'idx': (v.get('plan_entry') or {}).get('idx'), 't0_utc': m['t0_utc'], 't0': t0,
             'duration_s': dur, 'gate_version': (v.get('status_before') or {}).get('gate_version'),
             'tls_group_prepare': (pr.get('tls_evidence') or {}).get('group'),
             'tls_kex_prepare': (pr.get('tls_evidence') or {}).get('kex'),
             'conn_max_age_s': (pr.get('conn_policy') or {}).get('max_age_s'),
             'flags_vmb': ';'.join(s.get('flags') or []), 'flags_vma': ';'.join(flags),
             'capture_drops': pc.get('capture_drops'), 'km_capture_drops': pc.get('km_capture_drops'),
             'gate_tls_total': (pc.get('tls_handshakes') or {}).get('total'),
             'gate_keys_consumed': (pc.get('qkd') or {}).get('keys_consumed'),
             'schedule_gate_p99_ms': s['schedule_gate']['observed_p99_ms']}
        if bad:
            excluded.append({**r, 'reason': ';'.join(bad)})
            continue
        f = pd.read_csv(d / 'registrations.csv', dtype={'latency_ms': float})
        f['first_of_run'] = False
        f.loc[f['first_request_utc'].map(utc).idxmin(), 'first_of_run'] = True
        f = f[f['in_window'] == 1].copy()
        f['run_id'], f['profile'], f['ues'], f['rep'] = d.name, prof, r['ues'], r['rep']
        if ENDPOINT == 'pdu':
            # Request -> 'PDU Session establishment is successful' (UE log); a flow without it
            # (no Accept, or no PDU session) is a failure, never 0 ms.
            if 'pdu_ok_utc' not in f:
                raise SystemExit(f'{d}: registrations.csv has no pdu_ok_utc column (needed for --endpoint pdu)')
            ok = f['latency_ms'].notna() & f['pdu_ok_utc'].notna()
            f['latency_ms'] = np.where(ok, (f['pdu_ok_utc'].where(ok).map(lambda x: utc(x) if isinstance(x, str) else np.nan)
                                            - f['first_request_utc'].map(utc)) * 1000.0, np.nan)
            f['latency_ms'] = f['latency_ms'].round(3)
        f['accepted'] = f['latency_ms'].notna()
        f['retried'] = f['attempts'] > 1
        flows.append(f[['run_id', 'profile', 'ues', 'rep', 'ue', 'kind', 'slot_k', 'first_request_utc',
                        'latency_ms', 'attempts', 'accepted', 'retried', 'result', 'first_of_run']])
        rb = pd.read_csv(d / 'resources.csv')
        rb['t'] = rb['utc'].map(utc)
        rb = rb[(rb['t'] >= t0) & (rb['t'] < t0 + dur)]
        r['vmb_cpu_busy_pct_mean'] = rb['cpu_busy_pct'].mean()
        mon, win = find_dir(vma, d.name, 'monitor'), find_dir(vma, d.name, 'window')
        if mon is None or win is None:
            problems.append(f'{d.name}: VM A monitor/window evidence missing')
        else:
            r.update(load_vma(mon, win, t0, dur, prof, problems, d.name, hs_events))
        runs.append(r)
    fl = pd.concat(flows, ignore_index=True) if flows else pd.DataFrame()
    return pd.DataFrame(runs), fl, problems, pd.DataFrame(excluded), pd.DataFrame(hs_events)


def window_bins(df: pd.DataFrame, t0: float, dur: float, what: str, problems: list, rid: str):
    df = df.copy()
    df['bin'] = df['utc_bin'].map(utc).round().astype('int64')
    b0 = math.floor(t0)
    w = df[(df['bin'] >= b0) & (df['bin'] < b0 + int(dur))]
    if 'bin_coverage_s' in w and (w['bin_coverage_s'] < 0.999).any():
        problems.append(f'{rid}: {what} window contains partially covered bins')
    return w


def cpu_window(path: Path, t0: float, dur: float) -> pd.DataFrame:
    ra = pd.read_csv(path)
    ra['t'] = ra['utc'].map(utc)
    ra = ra[(ra['t'] >= t0) & (ra['t'] < t0 + dur)]
    if 'status' in ra:
        ra = ra[ra['status'] == 'ok']
    return ra


def load_vma(mon: Path, win: Path, t0: float, dur: float, prof: str, problems: list, rid: str,
             hs_events: list) -> dict:
    out = {}
    sb = window_bins(pd.read_csv(mon / 'sbi-bytes.csv'), t0, dur, 'SBI', problems, rid)
    nb = sb['bin'].nunique()
    if nb != int(dur):
        problems.append(f'{rid}: SBI window has {nb} bins, expected {int(dur)}')
    out['sbi_ip_bytes'] = int(sb['ip_bytes'].sum())
    out['sbi_packets'] = int(sb['packets'].sum())
    for nf in SBI_NFS:
        out[f'sbi_tx_{nf}'] = int(sb.loc[sb['src_nf'] == nf, 'ip_bytes'].sum())
    km_path = mon / 'km-bytes.csv'
    if km_path.is_file():
        km = pd.read_csv(km_path)
        km = window_bins(km, t0, dur, 'KM', problems, rid) if len(km) else km.assign(bin=[])
        out['km_ip_bytes'] = int(km['ip_bytes'].sum()) if len(km) else 0
        out['km_packets'] = int(km['packets'].sum()) if len(km) else 0
    else:
        problems.append(f'{rid}: km-bytes.csv missing')
    ra = cpu_window(mon / 'resources.csv', t0, dur)
    for e in CPU_ENTITIES:
        x = ra[ra['entity'] == e]
        out[f'cpu_{e}'] = x['cpu_percent'].mean() if len(x) else float('nan')
    out['cpu_core9_sum'] = sum(out[f'cpu_{nf}'] for nf in SBI_NFS)
    qp = mon / 'qkdn-resources.csv'
    if qp.is_file():
        q = cpu_window(qp, t0, dur)
        per = q.groupby('entity')['cpu_percent'].mean()
        out['cpu_qkdn_sum'] = float(per.sum())
        out['cpu_qkdn_manager'] = float(per[[e for e in per.index if 'manager' in e]].sum())
        mcol = next((c for c in ('memory_working_set_bytes', 'memory_usage_bytes') if c in q), None)
        out['mem_qkdn_mib'] = float(q.groupby('entity')[mcol].mean().sum() / 2**20) if mcol else float('nan')
    else:
        problems.append(f'{rid}: qkdn-resources.csv missing')
    # handshakes and QKD key use from the NF client logs
    want = KEX[prof]
    cnt = {'tls_hs': 0, **{f'hs_{k}': 0 for k in ('dhe', 'psk_ke', 'psk_dhe_ke', 'other')},
           'hs_psk_no': 0, **{k: 0 for k in NEEDLES}}
    for nf in SBI_NFS:
        p = win / f'{nf}.log'
        if not p.is_file():
            problems.append(f'{rid}: window/{nf}.log missing')
            continue
        for line in p.read_text(errors='replace').splitlines():
            mm = TS_RE.match(line)
            if not mm:
                continue
            t = utc(mm.group(1))
            if not (t0 - TLS_PRE_MARGIN_S <= t < t0 + dur):
                continue
            for k, needle in NEEDLES.items():
                cnt[k] += line.count(needle)
            if '[SBI-TLS] Handshake completed:' in line:
                kex = (re.search(r'KEX=([^,\s]+)', line) or [None, 'other'])[1]
                kex = kex if kex in ('dhe', 'psk_ke', 'psk_dhe_ke') else 'other'
                cnt['tls_hs'] += 1
                cnt[f'hs_{kex}'] += 1
                if re.search(r'PSK=no\b', line):
                    cnt['hs_psk_no'] += 1
                peer = (re.search(r'Peer=([^,\s]+)', line) or [None, '?'])[1]
                hs_events.append({'run_id': rid, 'profile': prof, 'nf': nf, 'peer': peer.split('.')[0],
                                  't_rel_s': t - t0, 'kex': kex})
    if cnt['tls_hs'] != cnt[f'hs_{want}']:
        problems.append(f'{rid}: {cnt["tls_hs"] - cnt["hs_" + want]} handshakes with KEX other than {want}')
    if prof in ('qkd', 'pqc-qkd') and cnt['keys_consumed'] != cnt['tls_hs']:
        problems.append(f'{rid}: keys_consumed {cnt["keys_consumed"]} != handshakes {cnt["tls_hs"]} '
                        '(failed attempts also consume keys)')
    out.update(cnt)
    return out


# ------------------------------------------------------------------ statistics
def latency_tables(flows: pd.DataFrame, B: int, seed: int):
    rng = np.random.default_rng(seed)
    rows, comp = [], []
    for kind in KINDS:
        for n in sorted(flows['ues'].unique()):
            boots = {}
            for prof in PROFILES:
                g = flows[(flows['kind'] == kind) & (flows['ues'] == n) & (flows['profile'] == prof)]
                acc = g[g['accepted']]
                if acc.empty:
                    continue
                per_run = [x['latency_ms'].to_numpy() for _, x in acc.groupby('run_id')]
                v = acc['latency_ms'].to_numpy()
                bm = cluster_boot(per_run, np.median, B, rng)
                bmean = cluster_boot(per_run, np.mean, B, rng)
                bp95 = cluster_boot(per_run, lambda a: np.percentile(a, 95), B, rng)
                boots[prof] = (bm, bmean, bp95, v)
                rows.append({'kind': kind, 'ues': n, 'profile': prof, 'runs': g['run_id'].nunique(),
                             'flows': len(g), 'accepted': int(g['accepted'].sum()),
                             'success_rate': g['accepted'].mean(), 'with_retry': int(g['retried'].sum()),
                             'mean_ms': v.mean(), 'p50_ms': pct(v, 50), 'p90_ms': pct(v, 90),
                             'p95_ms': pct(v, 95), 'p99_ms': pct(v, 99), 'max_ms': v.max(),
                             'p50_ci_lo': pct(bm, 2.5), 'p50_ci_hi': pct(bm, 97.5),
                             'mean_ci_lo': pct(bmean, 2.5), 'mean_ci_hi': pct(bmean, 97.5),
                             'p95_ci_lo': pct(bp95, 2.5), 'p95_ci_hi': pct(bp95, 97.5)})
            for a, b in CONTRASTS:
                if a not in boots or b not in boots:
                    continue
                A, Bb = boots[a], boots[b]
                row = {'kind': kind, 'ues': n, 'contrast': tag((a, b)), 'a': a, 'b': b}
                for i, stat in enumerate(('p50', 'mean', 'p95')):
                    fn = {'p50': lambda x: pct(x, 50), 'mean': np.mean, 'p95': lambda x: pct(x, 95)}[stat]
                    dd = A[i] - Bb[i]
                    row[f'diff_{stat}_ms'] = fn(A[3]) - fn(Bb[3])
                    row[f'diff_{stat}_ci_lo'], row[f'diff_{stat}_ci_hi'] = pct(dd, 2.5), pct(dd, 97.5)
                row['ci_excludes_zero_mean'] = not (row['diff_mean_ci_lo'] <= 0 <= row['diff_mean_ci_hi'])
                comp.append(row)
    return pd.DataFrame(rows), pd.DataFrame(comp)


def welch(a: pd.Series, b: pd.Series):
    a, b = a.dropna(), b.dropna()
    if len(a) < 2 or len(b) < 2:
        return float('nan'), float('nan'), float('nan')
    va, vb = a.var(ddof=1) / len(a), b.var(ddof=1) / len(b)
    se = math.sqrt(va + vb)
    d = a.mean() - b.mean()
    if se == 0:
        return d, d, d
    dfw = (va + vb) ** 2 / (va ** 2 / (len(a) - 1) + vb ** 2 / (len(b) - 1))
    tc = stats.t.ppf(0.975, dfw)
    return d, d - tc * se, d + tc * se


def run_level(runs: pd.DataFrame, cols: list[str]):
    present = [c for c in cols if c in runs]
    g = runs.groupby(['ues', 'profile'])[present]
    grp = g.mean().add_suffix('_mean').join(g.std(ddof=1).add_suffix('_sd')) \
        .join(g.min().add_suffix('_min')).join(g.max().add_suffix('_max'))
    grp['runs'] = runs.groupby(['ues', 'profile']).size()
    comp = []
    for n in sorted(runs['ues'].unique()):
        for a, b in CONTRASTS:
            A = runs[(runs['ues'] == n) & (runs['profile'] == a)]
            Bb = runs[(runs['ues'] == n) & (runs['profile'] == b)]
            for c in present:
                d, lo, hi = welch(A[c], Bb[c])
                comp.append({'ues': n, 'contrast': tag((a, b)), 'metric': c, 'a_mean': A[c].mean(),
                             'b_mean': Bb[c].mean(), 'diff': d, 'diff_ci_lo': lo, 'diff_ci_hi': hi})
    return grp.reset_index(), pd.DataFrame(comp)


def first_reg_table(flows: pd.DataFrame) -> pd.DataFrame:
    f = flows[flows['first_of_run'] & flows['accepted']]
    rows = []
    for prof in PROFILES:
        v = f[f['profile'] == prof]['latency_ms'].to_numpy()
        if len(v):
            rows.append({'profile': prof, 'runs': len(v), 'mean_ms': v.mean(), 'p50_ms': pct(v, 50),
                         'min_ms': v.min(), 'max_ms': v.max()})
    return pd.DataFrame(rows)


# ------------------------------------------------------------------ figures
def end_labels(ax, ys: dict, x):
    """Direct labels right of the line ends, spread apart in axes coordinates so they
    never overlap each other or leave the panel (the panel keeps 12 % head-room)."""
    lo, hi = ax.get_ylim()
    ax.set_ylim(lo, hi + (hi - lo) * 0.12)
    lo, hi = ax.get_ylim()
    frac = {p: (y - lo) / (hi - lo) for p, y in ys.items() if np.isfinite(y)}
    order = sorted(frac, key=frac.get)
    gap, pos = 0.075, []
    for p in order:
        pos.append(max(frac[p], pos[-1] + gap) if pos else frac[p])
    over = (pos[-1] - 0.96) if pos else 0
    if over > 0:
        pos = [max(v - over, 0.02 + i * gap) for i, v in enumerate(pos)]
    xt = x + (ax.get_xlim()[1] - x) * 0.14
    tr = ax.get_xaxis_transform()
    for p, yt in zip(order, pos):
        ax.annotate(SHORT[p], (x, frac[p]), xycoords=tr, xytext=(xt, yt), textcoords=tr, va='center',
                    ha='left', fontsize=8, color=INK2,
                    arrowprops={'arrowstyle': '-', 'color': MUTED, 'lw': 0.6, 'shrinkA': 0, 'shrinkB': 2})


def legend_handles():
    return ([Line2D([], [], color=COLOR[p], marker=MARKER[p], markeredgecolor=SURFACE, lw=2, label=LABEL[p])
             for p in PROFILES], [LABEL[p] for p in PROFILES])


def lines(df, metrics, titles, ylabel, name, out, suptitle, band=None):
    fig, axes = plt.subplots(1, len(metrics), figsize=(3.9 * len(metrics), 3.4))
    axes = np.atleast_1d(axes)
    xmax = df['ues'].max()
    for ax, col, title in zip(axes, metrics, titles):
        ys = {}
        for p in PROFILES:
            d = df[df['profile'] == p].sort_values('ues')
            if d.empty or col not in d:
                continue
            ax.plot(d['ues'], d[col], color=COLOR[p], marker=MARKER[p], markeredgecolor=SURFACE,
                    markeredgewidth=1.2, markersize=6, zorder=3)
            if band and col in band:
                ax.fill_between(d['ues'], d[band[col][0]], d[band[col][1]], color=COLOR[p], alpha=0.10,
                                linewidth=0, zorder=2)
            ys[p] = d[col].iloc[-1]
        ax.set_title(title)
        ax.set_xlabel('Concurrent UEs (N)')
        ax.set_xticks(sorted(df['ues'].unique()))
        ax.tick_params(axis='x', labelsize=8)
        ax.set_xlim(-3, xmax * 1.28 + 4)
        ax.set_ylim(bottom=min(0, ax.get_ylim()[0]))
        end_labels(ax, ys, xmax)
    axes[0].set_ylabel(ylabel)
    h, lab = legend_handles()
    fig.tight_layout(rect=(0, 0, 1, 0.76))
    fig.suptitle(suptitle, x=0.01, y=0.995, ha='left', va='top', fontsize=11, fontweight='bold')
    fig.legend(h, lab, loc='upper left', bbox_to_anchor=(0.005, 0.90), ncol=2, fontsize=8.5, handlelength=2)
    save(fig, out, name)


def diff_panels(comp, value, lo, hi, ylabel, name, out, suptitle, scale=1.0):
    fig, axes = plt.subplots(1, len(CONTRASTS), figsize=(3.1 * len(CONTRASTS), 3.0), sharey=True)
    for ax, c in zip(axes, CONTRASTS):
        d = comp[comp['contrast'] == tag(c)].sort_values('ues')
        ax.axhline(0, color=MUTED, linewidth=1)
        if not d.empty:
            ax.errorbar(d['ues'], d[value] * scale,
                        yerr=[(d[value] - d[lo]) * scale, (d[hi] - d[value]) * scale],
                        fmt='o', color=INK2, ecolor=INK2, elinewidth=1.1, capsize=2.5, markersize=4.5)
            ax.set_xticks(sorted(d['ues']))
        ax.set_title(tag(c), fontsize=9.5)
        ax.set_xlabel('N')
        ax.tick_params(axis='x', labelsize=7)
    axes[0].set_ylabel(ylabel)
    header(fig, suptitle, [], [], top=0.88)
    save(fig, out, name)


def fig_box(flows, out, kind):
    ns = sorted(flows['ues'].unique())
    fig, ax = plt.subplots(figsize=(12, 3.8))
    w = 0.19
    for j, p in enumerate(PROFILES):
        data = [flows[(flows['kind'] == kind) & (flows['ues'] == n) & (flows['profile'] == p)
                      & flows['accepted']]['latency_ms'].to_numpy() for n in ns]
        data = [x if len(x) else np.array([np.nan]) for x in data]
        pos = np.arange(len(ns)) + (j - 1.5) * (w + 0.02)
        bp = ax.boxplot(data, positions=pos, widths=w, whis=(5, 95), showfliers=False, patch_artist=True,
                        medianprops={'color': INK, 'linewidth': 1.3},
                        whiskerprops={'color': COLOR[p], 'linewidth': 1.1},
                        capprops={'color': COLOR[p], 'linewidth': 1.1}, boxprops={'linewidth': 0})
        for b in bp['boxes']:
            b.set_facecolor(COLOR[p])
    ax.set_xticks(np.arange(len(ns)), [str(n) for n in ns])
    ax.set_xlabel('Concurrent UEs (N)')
    ax.set_ylabel('Registration latency (ms)')
    ax.set_ylim(bottom=0)
    h, lab = [Line2D([], [], color=COLOR[p], lw=6) for p in PROFILES], [LABEL[p] for p in PROFILES]
    ax.legend(h, lab, loc='upper left', bbox_to_anchor=(0, 1.22), ncol=2, fontsize=8.5)
    ax.set_title(f'{"Re-registration" if kind == "rereg" else "Initial registration"} latency by load, order '
                 + ' | '.join(SHORT[p] for p in PROFILES) + ' (box = IQR, whiskers = p5-p95, 3 runs pooled)',
                 pad=40)
    fig.tight_layout()
    save(fig, out, f'latency_box_{kind}')


def fig_cdf(flows, out, ns):
    ns = [n for n in ns if n in set(flows['ues'])]
    if not ns:
        return
    fig, axes = plt.subplots(1, len(ns), figsize=(3.6 * len(ns), 3.2), sharey=True)
    axes = np.atleast_1d(axes)
    for ax, n in zip(axes, ns):
        sel = flows[(flows['kind'] == 'rereg') & (flows['ues'] == n) & flows['accepted']]
        for p in PROFILES:
            v = np.sort(sel[sel['profile'] == p]['latency_ms'].to_numpy())
            if len(v):
                ax.step(np.append(v, 1e6), np.append(np.arange(1, len(v) + 1) / len(v), 1.0), where='post',
                        color=COLOR[p])
        ax.set_title(f'N = {n}')
        ax.set_xlabel('Registration latency (ms)')
        ax.set_xlim(0, max(pct(sel['latency_ms'].to_numpy(), 99.5) * 1.15, 10))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{v:.0%}'))
    axes[0].set_ylabel('Share of re-registrations')
    h, lab = legend_handles()
    fig.tight_layout(rect=(0, 0, 1, 0.76))
    fig.suptitle('Re-registration latency CDF (x-axis cut at the 99.5th percentile)', x=0.01, y=0.995,
                 ha='left', va='top', fontsize=11, fontweight='bold')
    fig.legend(h, lab, loc='upper left', bbox_to_anchor=(0.005, 0.90), ncol=2, fontsize=8.5)
    save(fig, out, 'latency_cdf_rereg')


def fig_first(flows, out):
    f = flows[flows['first_of_run'] & flows['accepted']]
    if f.empty:
        return
    fig, ax = plt.subplots(figsize=(7, 3.4))
    rng = np.random.default_rng(1)
    for i, p in enumerate(PROFILES):
        v = f[f['profile'] == p]['latency_ms'].to_numpy()
        if not len(v):
            continue
        ax.scatter(i + rng.uniform(-0.18, 0.18, len(v)), v, s=36, color=COLOR[p], marker=MARKER[p],
                   edgecolors=SURFACE, linewidths=1.2, zorder=3)
        ax.plot([i - 0.3, i + 0.3], [np.median(v)] * 2, color=INK, lw=1.6, zorder=4)
        ax.annotate(f'median {np.median(v):.0f} ms', (i, v.max()), xytext=(0, 8), textcoords='offset points',
                    ha='center', va='bottom', fontsize=8, color=INK2)
    ax.set_xticks(range(len(PROFILES)), [SHORT[p] for p in PROFILES])
    ax.set_xlim(-0.6, len(PROFILES) - 0.4)
    ax.set_ylim(top=ax.get_ylim()[1] * 1.10)
    ax.set_ylabel('Latency (ms)')
    ax.set_ylim(bottom=0)
    ax.grid(axis='x', visible=False)
    ax.set_title('First registration after each core rebuild (one point per run, all N)')
    fig.tight_layout()
    save(fig, out, 'first_registration')


def fig_hs_timeline(ev: pd.DataFrame, runs: pd.DataFrame, out, dur):
    """Handshakes per 10-s bin of the run window, mean over runs of each profile."""
    if ev.empty:
        return
    bins = np.arange(0, dur + 10, 10)
    fig, axes = plt.subplots(1, len(PROFILES), figsize=(3.1 * len(PROFILES), 2.9), sharey=True)
    for ax, p in zip(axes, PROFILES):
        e = ev[(ev['profile'] == p) & (ev['t_rel_s'] >= 0)]
        nr = max((runs['profile'] == p).sum(), 1)
        h, _ = np.histogram(e['t_rel_s'], bins=bins)
        ax.bar(bins[:-1], h / nr, width=9.2, align='edge', color=COLOR[p], edgecolor=SURFACE, linewidth=0)
        ax.set_title(SHORT[p], fontsize=9.5)
        ax.set_xlabel('s since T0')
        ax.grid(axis='x', visible=False)
    axes[0].set_ylabel('Handshakes per run')
    header(fig, 'New SBI TLS handshakes over the run window (10-s bins, mean per run; '
                'connection max age 60 s)', [], [], top=0.86)
    save(fig, out, 'handshake_timeline')


# ------------------------------------------------------------------ summary
def fmt(v, f='{:.1f}'):
    return '–' if v is None or (isinstance(v, float) and math.isnan(v)) else f.format(v)


def write_summary(out, a, runs, excluded, lat, comp, grp, rcomp, first, problems):
    L = ['# Formal matrix: classical / PQC / QKD / PQC+QKD — aggregate results', '',
         f'Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M UTC} by `scripts/analysis/aggregate_qkd4.py` '
         f'from plan `{a.plan.name}`.', '',
         f'- Counted runs: **{len(runs)}** ('
         + ', '.join(f'{(runs.profile == p).sum()} {p}' for p in PROFILES) + f'); expected {a.expect_runs}.',
         f'- Excluded runs (flags {", ".join(sorted(EXCLUDE_FLAGS))}): **{len(excluded)}**'
         + ('' if excluded.empty else ' — ' + ', '.join(f'{r.run_id} ({r.reason})' for r in excluded.itertuples())),
         f'- Data problems found by the script: **{len(problems)}**' + ('' if not problems else ' (inputs.json)'),
         '- VM A evidence: ' + ('included' if a.vma else '**not given — VM B preview only**'),
         f'- Latency end point: **{EP_ARROW[ENDPOINT]}** (`--endpoint {ENDPOINT}`)', '']
    for kind, nm in (('rereg', 'Re-registration'), ('initial', 'Initial registration')):
        d = lat[lat.kind == kind]
        if d.empty:
            continue
        L += [f'## {nm} latency (ms, {EP_ARROW[ENDPOINT]}, UE clock)', '',
              '| N | ' + ' | '.join(f'p50 {SHORT[p]}' for p in PROFILES) + ' | '
              + ' | '.join(f'p95 {SHORT[p]}' for p in PROFILES) + ' | success (all) |',
              '|' + '---:|' * (2 * len(PROFILES) + 2)]
        for n, g in d.groupby('ues'):
            gi = g.set_index('profile')
            cell = lambda p, c: fmt(gi[c].get(p) if p in gi.index else None)  # noqa: E731
            L.append(f'| {n} | ' + ' | '.join(cell(p, 'p50_ms') for p in PROFILES) + ' | '
                     + ' | '.join(cell(p, 'p95_ms') for p in PROFILES)
                     + f' | {g["accepted"].sum()}/{g["flows"].sum()} |')
        c = comp[comp.kind == kind]
        L += ['', f'Mean difference (ms) with 95 % two-stage cluster-bootstrap CI (B = {a.bootstrap}):', '',
              '| N | ' + ' | '.join(tag(x) for x in CONTRASTS) + ' |', '|' + '---:|' * (len(CONTRASTS) + 1)]
        for n, g in c.groupby('ues'):
            gi = g.set_index('contrast')
            L.append(f'| {n} | ' + ' | '.join(
                (f'{gi.loc[tag(x), "diff_mean_ms"]:+.1f} [{gi.loc[tag(x), "diff_mean_ci_lo"]:+.1f}, '
                 f'{gi.loc[tag(x), "diff_mean_ci_hi"]:+.1f}]') if tag(x) in gi.index else '–'
                for x in CONTRASTS) + ' |')
        L.append('')
    if not first.empty:
        L += ['## First registration after each core rebuild', '',
              '| profile | runs | median ms | mean ms | min | max |', '|---|---:|---:|---:|---:|---:|']
        for r in first.itertuples():
            L.append(f'| {r.profile} | {r.runs} | {r.p50_ms:.0f} | {r.mean_ms:.0f} | {r.min_ms:.0f} | {r.max_ms:.0f} |')
        L.append('')
    if 'sbi_ip_bytes_mean' in grp:
        def tab(title, cols, f='{:.2f}'):
            out_ = [f'## {title}', '', '| N | ' + ' | '.join(f'{lab} {SHORT[p]}' for lab, _ in cols
                                                           for p in PROFILES) + ' |',
                    '|' + '---:|' * (len(cols) * len(PROFILES) + 1)]
            for n, g in grp.groupby('ues'):
                gi = g.set_index('profile')
                out_.append(f'| {n} | ' + ' | '.join(
                    fmt(gi[c + '_mean'].get(p) if (c + '_mean') in gi and p in gi.index else None, f)
                    for _, c in cols for p in PROFILES) + ' |')
            return out_ + ['']
        L += tab('SBI traffic between the 9 SBI NFs (mean of 3 runs)',
                 [('Mbit/s', 'sbi_rate_mbit_s'), ('KiB/reg', 'sbi_kib_per_registration')])
        L += tab('TLS handshakes and QKD keys in the window (mean of 3 runs)',
                 [('handshakes', 'tls_hs'), ('keys', 'keys_consumed')], '{:.1f}')
        L += tab('VM A CPU (% of one core; mean over window, mean of 3 runs)',
                 [('9 NFs', 'cpu_core9_sum'), ('QKDN', 'cpu_qkdn_sum')], '{:.1f}')
        L += tab('NF ↔ KME traffic (QKDN bridge; not part of SBI)', [('KiB/s', 'km_kib_s')], '{:.2f}')
    L += ['## Definitions and limitations', '',
          f'- Latency: {EP_DEF[ENDPOINT]} in the UE log (1 ms resolution); flows whose '
          'first Request lies in [T0, T0+300 s). Failures are counted, never set to 0 ms.',
          '- Connection max age 60 s for all four profiles (libcurl CURLOPT_MAXLIFETIME_CONN): a connection older than '
          '60 s is not reused by a new request; connections opened together expire together, so handshakes come '
          'in bursts (handshake_timeline). Registrations that hit such a burst pay a new handshake (and, for QKD '
          'profiles, use a prefetched key).',
          '- QKD profiles: the first connection to each peer waits for the first QKD key from the KME; this is in the '
          'first registration of every run (reported separately, and included in "initial").',
          '- The QKDN (BB84 simulation, ETSI GS QKD 014 key API) is a simulation and runs on the same VM as the core '
          'for all four profiles; its CPU competes with the NFs and is reported separately. Not information-'
          'theoretically secure.',
          '- qkd uses TLS 1.3 psk_ke (no (EC)DHE, no forward secrecy); pqc-qkd uses psk_dhe_ke with X25519MLKEM768. '
          'PSK handshakes carry no certificate. All four use TLS_AES_256_GCM_SHA384.',
          '- SBI bytes = IPv4 total length incl. headers, ACKs, TLS handshakes and retransmissions, counted once at '
          'the source NF; KM (NF ↔ KME) traffic is captured on the QKDN bridge and kept apart.',
          '- Contrasts are pre-declared and not corrected for multiplicity; 3 runs per group is few, CIs mainly '
          'reflect run-to-run spread.',
          '- Same build for all profiles (NF images b1dae1b, gate dfd911e); both VMs share one physical host.', '']
    (out / 'SUMMARY.md').write_text('\n'.join(L) + '\n')


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--vmb', required=True, type=Path)
    ap.add_argument('--vma', type=Path, default=None)
    ap.add_argument('--plan', required=True, type=Path)
    ap.add_argument('--out', required=True, type=Path)
    ap.add_argument('--bootstrap', type=int, default=2000)
    ap.add_argument('--seed', type=int, default=20261127)
    ap.add_argument('--expect-runs', type=int, default=132)
    ap.add_argument('--endpoint', choices=('accept', 'pdu'), default='accept',
                    help='latency end point: Registration Accept (default) or PDU Session established')
    a = ap.parse_args()
    global ENDPOINT
    ENDPOINT = a.endpoint
    plan = json.loads(a.plan.read_text())
    out = a.out
    for sub in ('tables', 'figures'):
        (out / sub).mkdir(parents=True, exist_ok=True)
    runs, flows, problems, excluded, ev = load_runs(a.vmb, a.vma, plan['sha256'])
    if runs.empty:
        print('no counted runs')
        return 1
    if len(runs) + len(excluded) != a.expect_runs:
        problems.append(f'counted {len(runs)} + excluded {len(excluded)} != expected {a.expect_runs}')
    lat, comp = latency_tables(flows, a.bootstrap, a.seed)
    first = first_reg_table(flows)
    reg = flows[flows['accepted']].groupby('run_id').size().rename('registrations_accepted')
    runs = runs.merge(reg, left_on='run_id', right_index=True, how='left').sort_values(['ues', 'profile', 'rep'])
    if 'sbi_ip_bytes' in runs:
        runs['sbi_rate_mbit_s'] = runs['sbi_ip_bytes'] * 8 / runs['duration_s'] / 1e6
        runs['sbi_kib_per_registration'] = runs['sbi_ip_bytes'] / runs['registrations_accepted'] / 1024
        runs['tls_hs_per_100_reg'] = runs['tls_hs'] / runs['registrations_accepted'] * 100
    if 'km_ip_bytes' in runs:
        runs['km_kib_s'] = runs['km_ip_bytes'] / runs['duration_s'] / 1024
        runs['km_bytes_per_key'] = runs['km_ip_bytes'] / runs['keys_consumed'].replace(0, np.nan)
    cols = ['sbi_rate_mbit_s', 'sbi_kib_per_registration', 'tls_hs', 'tls_hs_per_100_reg', 'keys_consumed',
            'prefetched', 'key_request_failures', 'cpu_core9_sum', 'cpu_host', 'cpu_upf', 'cpu_qkdn_sum',
            'mem_qkdn_mib', 'km_kib_s', 'km_bytes_per_key', 'vmb_cpu_busy_pct_mean', 'registrations_accepted']
    grp, rcomp = run_level(runs, cols)

    T = out / 'tables'
    flows.to_csv(T / 'flows_all.csv', index=False)
    runs.to_csv(T / 'runs.csv', index=False)
    excluded.to_csv(T / 'runs_excluded.csv', index=False)
    lat.to_csv(T / 'latency_by_group.csv', index=False)
    comp.to_csv(T / 'latency_contrasts.csv', index=False)
    first.to_csv(T / 'first_registration.csv', index=False)
    grp.to_csv(T / 'run_metrics_by_group.csv', index=False)
    rcomp.to_csv(T / 'run_metrics_contrasts.csv', index=False)
    ev.to_csv(T / 'handshake_events.csv', index=False)

    style()
    F = out / 'figures'
    for kind in KINDS:
        d = lat[lat.kind == kind]
        if d.empty:
            continue
        nm = 'Re-registration' if kind == 'rereg' else 'Initial registration'
        lines(d, ['p50_ms', 'p95_ms', 'p99_ms'], ['Median (p50)', 'p95', 'p99'], 'Latency (ms)',
              f'latency_vs_ues_{kind}', F,
              f'{nm} latency vs load ({EP_ASCII[ENDPOINT]}, UE clock; band on p50 = 95% cluster-bootstrap CI)',
              band={'p50_ms': ('p50_ci_lo', 'p50_ci_hi')})
        diff_panels(comp[comp.kind == kind], 'diff_mean_ms', 'diff_mean_ci_lo', 'diff_mean_ci_hi',
                    'Mean difference (ms)', f'latency_diff_mean_{kind}', F,
                    f'{nm}: mean latency difference with 95% cluster-bootstrap CI')
        fig_box(flows, F, kind)
    fig_cdf(flows, F, [1, 50, 100])
    fig_first(flows, F)
    if 'sbi_rate_mbit_s_mean' in grp:
        lines(grp, ['sbi_rate_mbit_s_mean', 'sbi_kib_per_registration_mean'],
              ['SBI data rate (Mbit/s)', 'SBI KiB per registration'], '', 'sbi_vs_ues', F,
              'Inter-NF SBI traffic (IP bytes incl. headers, ACKs, TLS; mean of 3 runs, band = min-max)',
              band={'sbi_rate_mbit_s_mean': ('sbi_rate_mbit_s_min', 'sbi_rate_mbit_s_max')})
        lines(grp, ['cpu_core9_sum_mean', 'cpu_qkdn_sum_mean', 'cpu_host_mean'],
              ['9 SBI NFs, summed (% of one core)', 'QKDN manager + 9 KME (% of one core)',
               'VM A host (% of all cores)'], 'CPU (%)', 'cpu_vs_ues', F,
              'VM A CPU vs load (mean over window, mean of 3 runs)')
        lines(grp, ['tls_hs_mean', 'km_kib_s_mean'], ['New TLS handshakes per run', 'NF <-> KME traffic (KiB/s)'],
              '', 'handshakes_km_vs_ues', F, 'Handshakes in the window and QKD key-management traffic (mean of 3 runs)')
        diff_panels(rcomp[rcomp.metric == 'sbi_rate_mbit_s'], 'diff', 'diff_ci_lo', 'diff_ci_hi',
                    'Difference (kbit/s)', 'sbi_rate_diff', F,
                    'SBI data-rate difference of run means with 95% Welch CI (3 vs 3 runs)', scale=1000)
        diff_panels(rcomp[rcomp.metric == 'cpu_core9_sum'], 'diff', 'diff_ci_lo', 'diff_ci_hi',
                    'Difference (% of one core)', 'cpu_diff', F,
                    'CPU difference of the 9 SBI NFs (run means, 95% Welch CI, 3 vs 3 runs)')
        fig_hs_timeline(ev, runs, F, float(runs['duration_s'].iloc[0]))

    inp = {'created_utc': dt.datetime.now(dt.timezone.utc).isoformat(), 'vmb': str(a.vmb),
           'vma': str(a.vma) if a.vma else None, 'plan': str(a.plan), 'plan_sha256': plan['sha256'],
           'runs': len(runs), 'excluded': len(excluded), 'flows_in_window': len(flows),
           'bootstrap': a.bootstrap, 'seed': a.seed, 'endpoint': ENDPOINT,
           'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(), 'problems': problems}
    (out / 'inputs.json').write_text(json.dumps(inp, indent=2))
    write_summary(out, a, runs, excluded, lat, comp, grp, rcomp, first, problems)
    print(json.dumps({'out': str(out), 'runs': len(runs), 'excluded': len(excluded), 'flows': len(flows),
                      'problems': problems[:20], 'problems_total': len(problems)}, indent=2))
    return 1 if problems else 0


if __name__ == '__main__':
    sys.exit(main())
