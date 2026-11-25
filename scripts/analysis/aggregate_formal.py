#!/usr/bin/env python3
"""Aggregate the formal classical-vs-PQC matrix (VM B latency + VM A SBI/CPU)
into tables, figures and a Markdown summary.

Inputs (read-only):
  --vmb   VM B formal tree   validation-results/latency/uev2/sctpctrl-ctrl-on/formal
          <profile>/ueNNN/repR/<run_id>/{registrations.csv,summary.json,metadata.json,
          vma.json,resources.csv}
  --vma   VM A evidence extracted from vma-evidence.tar.gz
          vma-latency-gate/<run_id>/monitor/{sbi-bytes.csv,resources.csv,
          tls-handshakes.log,metadata.json}
Output: --out <dir>/{tables/*.csv, figures/*.png|svg, SUMMARY.md, inputs.json}

Definitions (kept identical to the run tool):
  * window      = [T0, T0 + duration_s) on the UE clock; a flow belongs to the window
                  if its FIRST Registration Request is inside it (in_window == 1).
  * latency     = UE log "Sending Initial Registration" (first attempt) ->
                  "Registration accept received" (ms, UE log resolution 1 ms).
                  Flows without Accept are counted as failures, never as 0 ms.
  * kind        = initial (first attach after UE power-on) | rereg (after normal
                  de-registration, every 10 s).
  * SBI bytes   = VM A capture, IPv4 total length (headers, ACKs, TLS handshakes and
                  retransmissions included), each packet counted once at its source.
                  Window = the 1-s UTC bins whose start lies in
                  [floor(T0), floor(T0) + duration_s) -> exactly duration_s bins.
                  VM A / VM B clocks differ by tens of ms (measured ~28 ms); with 1-s
                  bins over 300 s this is negligible and is reported as a limitation.
  * CPU         = VM A resources.csv cpu_percent (100 % = one logical core) mean over
                  samples whose UTC lies in the same window.
Statistics:
  * Percentiles: linear interpolation (numpy default, same as the run tool).
  * 95 % CI of pooled median / mean and of the PQC-classical difference: two-stage
    cluster bootstrap (resample runs within the group, then flows within each run),
    because flows of one run share a core instance and are not independent.
  * Mann-Whitney U on pooled flows is reported for reference only (independence
    assumption is violated); conclusions should rest on the bootstrap CI and on the
    run-to-run spread.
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
from matplotlib.ticker import FuncFormatter  # noqa: E402
from scipy import stats  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from report_zh import SERIES, write_summary_zh  # noqa: E402

PROFILES = ('classical', 'pqc')
LABEL = {'classical': 'Classical (X25519 + RSA-PSS)', 'pqc': 'PQC (X25519MLKEM768 + ML-DSA-65)'}
SHORT = {'classical': 'Classical', 'pqc': 'PQC'}
# reference palette, categorical slots 1-2 (validated pair, light mode)
COLOR = {'classical': '#2a78d6', 'pqc': '#eb6834'}
INK, INK2, MUTED, GRID, SURFACE = '#0b0b0b', '#52514e', '#8a8984', '#e4e3df', '#ffffff'
SBI_NFS = ('amf', 'ausf', 'udm', 'udr', 'pcf', 'smf', 'bsf', 'nrf', 'nssf')
CPU_ENTITIES = ('amf', 'ausf', 'udm', 'udr', 'pcf', 'smf', 'bsf', 'nrf', 'nssf', 'upf', 'db',
                'tcpdump', 'host')
KINDS = ('rereg', 'initial')
B_DEFAULT = 2000
TLS_RE = re.compile(r'^(\S+)\s+(\S+Z)\s')
# VM A clock was measured 7-30 ms ahead of VM B late in the matrix; the first
# handshakes of a freshly rebuilt core then carry VM A times slightly before T0.
# No NF client handshake can precede the first UE request, so count from T0 - 1 s.
TLS_PRE_MARGIN_S = 1.0




def utc(s: str) -> float:
    s = s.strip().replace('Z', '+00:00')
    # VM A writes nanoseconds; Python keeps microseconds
    m = re.match(r'^(.*\.\d{6})\d*(\+00:00)$', s)
    if m:
        s = m.group(1) + m.group(2)
    return dt.datetime.fromisoformat(s).timestamp()


def pct(v, p):
    return float(np.percentile(v, p)) if len(v) else float('nan')


# ------------------------------------------------------------------ loading
def load_runs(vmb: Path, vma: Path):
    runs, flows, problems, pairs = [], [], [], {}
    for summ in sorted(vmb.glob('*/ue*/rep*/*/summary.json')):
        d = summ.parent
        prof, uedir, repdir = d.parts[-4], d.parts[-3], d.parts[-2]
        s = json.loads(summ.read_text())
        m = json.loads((d / 'metadata.json').read_text())
        v = json.loads((d / 'vma.json').read_text())
        st = json.loads((d / 'status.json').read_text())
        ok = (st.get('status') == 'COMPLETED' and v.get('vma_ok') is True
              and s.get('valid_for_formal_analysis') is True)
        if not ok:
            problems.append(f'{d.name}: not a counted formal run (skipped)')
            continue
        t0 = utc(m['t0_utc'])
        dur = float(m['duration_s'])
        r = {'run_id': d.name, 'profile': prof, 'ues': int(uedir[2:]), 'rep': int(repdir[3:]),
             't0_utc': m['t0_utc'], 't0': t0, 'duration_s': dur,
             'gate_version': v['status_before'].get('gate_version'),
             'tls_group_prepare': (v['prepare'].get('tls_evidence') or {}).get('group'),
             'schedule_gate_p99_ms': s['schedule_gate']['observed_p99_ms'],
             'schedule_gate_pass': s['schedule_gate']['pass'],
             'flags_vmb': ';'.join(s.get('flags') or []), 'flags_vma': ';'.join(v.get('flags') or []),
             'sessions_paired': v['post_check']['sessions'].get('paired'),
             'capture_drops': v['post_check'].get('capture_drops'),
             'tls_new_handshakes_postcheck': v['post_check'].get('tls_new_handshakes')}
        f = pd.read_csv(d / 'registrations.csv', dtype={'latency_ms': float})
        f = f[f['in_window'] == 1].copy()
        f['run_id'], f['profile'], f['ues'], f['rep'] = d.name, prof, r['ues'], r['rep']
        f['accepted'] = f['latency_ms'].notna()
        f['retried'] = f['attempts'] > 1
        flows.append(f[['run_id', 'profile', 'ues', 'rep', 'ue', 'kind', 'slot_k', 'first_request_utc',
                        'latency_ms', 'attempts', 'accepted', 'retried', 'result', 'timers']])
        # VM B host resources in window
        rb = pd.read_csv(d / 'resources.csv')
        rb['t'] = rb['utc'].map(utc)
        rb = rb[(rb['t'] >= t0) & (rb['t'] < t0 + dur)]
        r['vmb_cpu_busy_pct_mean'] = rb['cpu_busy_pct'].mean()
        r['vmb_nr_ue_cpu_pct_mean'] = rb['nr_ue_cpu_pct_of_one_core'].mean()
        r['vmb_nr_gnb_cpu_pct_mean'] = rb['nr_gnb_cpu_pct_of_one_core'].mean()
        # VM A evidence
        mon = vma / 'vma-latency-gate' / d.name / 'monitor'
        if not mon.is_dir():
            problems.append(f'{d.name}: VM A monitor dir missing')
        else:
            r.update(load_vma(mon, t0, dur, problems, d.name))
            pairs[d.name] = r.pop('_pairs')
        runs.append(r)
    return pd.DataFrame(runs), pd.concat(flows, ignore_index=True), problems, pairs


def load_vma(mon: Path, t0: float, dur: float, problems: list, rid: str) -> dict:
    out = {}
    sb = pd.read_csv(mon / 'sbi-bytes.csv')
    sb['bin'] = sb['utc_bin'].map(utc).round().astype('int64')
    b0 = math.floor(t0)
    w = sb[(sb['bin'] >= b0) & (sb['bin'] < b0 + int(dur))]
    nbins = w['bin'].nunique()
    if nbins != int(dur):
        problems.append(f'{rid}: SBI window has {nbins} bins, expected {int(dur)}')
    if (w['bin_coverage_s'] < 0.999).any():
        problems.append(f'{rid}: SBI window contains partially covered bins')
    out['sbi_bins'] = nbins
    out['sbi_ip_bytes'] = int(w['ip_bytes'].sum())
    out['sbi_tcp_payload_bytes'] = int(w['tcp_payload_bytes'].sum())
    out['sbi_packets'] = int(w['packets'].sum())
    out['sbi_tcp_payload_unknown_packets'] = int(w['tcp_payload_unknown_packets'].sum())
    for nf in SBI_NFS:
        out[f'sbi_tx_{nf}'] = int(w.loc[w['src_nf'] == nf, 'ip_bytes'].sum())
        out[f'sbi_rx_{nf}'] = int(w.loc[w['dst_nf'] == nf, 'ip_bytes'].sum())
    pairs = w.groupby(['src_nf', 'dst_nf'])['ip_bytes'].sum()
    out['_pairs'] = {f'{a}->{b}': int(x) for (a, b), x in pairs.items() if x > 0}
    # CPU / memory
    ra = pd.read_csv(mon / 'resources.csv')
    ra['t'] = ra['utc'].map(utc)
    ra = ra[(ra['t'] >= t0) & (ra['t'] < t0 + dur) & (ra['status'] == 'ok')]
    for e in CPU_ENTITIES:
        x = ra[ra['entity'] == e]
        out[f'cpu_{e}'] = x['cpu_percent'].mean()
        out[f'memws_mib_{e}'] = x['memory_working_set_bytes'].mean() / 2**20
    out['cpu_core9_sum'] = sum(out[f'cpu_{nf}'] for nf in SBI_NFS)
    out['vma_cpu_samples_host'] = int((ra['entity'] == 'host').sum())
    # TLS handshakes (client callback) in window, by NF
    cnt = {nf: 0 for nf in SBI_NFS}
    groups = set()
    for line in (mon / 'tls-handshakes.log').read_text(errors='replace').splitlines():
        mm = TLS_RE.match(line)
        if not mm:
            continue
        t = utc(mm.group(2))
        if t0 - TLS_PRE_MARGIN_S <= t < t0 + dur and mm.group(1) in cnt:
            cnt[mm.group(1)] += 1
            g = re.search(r'Group=([^,\s]+)', line)
            if g:
                groups.add(g.group(1))
    out['tls_handshakes_window'] = sum(cnt.values())
    for nf in SBI_NFS:
        out[f'tls_hs_{nf}'] = cnt[nf]
    out['tls_groups_window'] = ';'.join(sorted(groups))
    return out


# ------------------------------------------------------------------ statistics
def cluster_boot(groups: list[np.ndarray], fn, B: int, rng) -> np.ndarray:
    """groups: one array of flow values per run.  Returns B bootstrap statistics."""
    k = len(groups)
    res = np.empty(B)
    for b in range(B):
        pick = rng.integers(0, k, k)
        parts = [groups[i][rng.integers(0, len(groups[i]), len(groups[i]))] for i in pick]
        res[b] = fn(np.concatenate(parts))
    return res


def latency_tables(flows: pd.DataFrame, B: int, seed: int):
    rng = np.random.default_rng(seed)
    rows, comp, runrows = [], [], []
    for kind in KINDS:
        for n in sorted(flows['ues'].unique()):
            boots = {}
            for prof in PROFILES:
                g = flows[(flows['kind'] == kind) & (flows['ues'] == n) & (flows['profile'] == prof)]
                acc = g[g['accepted']]
                v = acc['latency_ms'].to_numpy()
                per_run = [x['latency_ms'].to_numpy() for _, x in acc.groupby('run_id')]
                run_med = [float(np.median(x)) for x in per_run]
                run_p95 = [pct(x, 95) for x in per_run]
                bm = cluster_boot(per_run, np.median, B, rng)
                bmean = cluster_boot(per_run, np.mean, B, rng)
                bp95 = cluster_boot(per_run, lambda a: np.percentile(a, 95), B, rng)
                boots[prof] = (bm, bmean, bp95, v)
                rows.append({'kind': kind, 'ues': n, 'profile': prof, 'runs': g['run_id'].nunique(),
                             'flows': len(g), 'accepted': int(g['accepted'].sum()),
                             'success_rate': g['accepted'].mean(), 'with_retry': int(g['retried'].sum()),
                             'mean_ms': v.mean(), 'sd_ms': v.std(ddof=1) if len(v) > 1 else float('nan'),
                             'min_ms': v.min(), 'p50_ms': pct(v, 50), 'p90_ms': pct(v, 90),
                             'p95_ms': pct(v, 95), 'p99_ms': pct(v, 99), 'max_ms': v.max(),
                             'p50_ci_lo': pct(bm, 2.5), 'p50_ci_hi': pct(bm, 97.5),
                             'mean_ci_lo': pct(bmean, 2.5), 'mean_ci_hi': pct(bmean, 97.5),
                             'p95_ci_lo': pct(bp95, 2.5), 'p95_ci_hi': pct(bp95, 97.5),
                             'run_p50_min': min(run_med), 'run_p50_max': max(run_med),
                             'run_p95_min': min(run_p95), 'run_p95_max': max(run_p95)})
                for (rid, x), med, p95 in zip(acc.groupby('run_id'), run_med, run_p95):
                    runrows.append({'kind': kind, 'ues': n, 'profile': prof, 'run_id': rid,
                                    'rep': int(x['rep'].iloc[0]), 'accepted': len(x),
                                    'p50_ms': med, 'p95_ms': p95, 'mean_ms': x['latency_ms'].mean()})
            c, p = boots['classical'], boots['pqc']
            dmed, dmean, dp95 = p[0] - c[0], p[1] - c[1], p[2] - c[2]
            try:
                mw = stats.mannwhitneyu(p[3], c[3], alternative='two-sided')
                mwp = float(mw.pvalue)
            except ValueError:
                mwp = float('nan')
            comp.append({'kind': kind, 'ues': n,
                         'classical_p50_ms': pct(c[3], 50), 'pqc_p50_ms': pct(p[3], 50),
                         'diff_p50_ms': pct(p[3], 50) - pct(c[3], 50),
                         'diff_p50_ci_lo': pct(dmed, 2.5), 'diff_p50_ci_hi': pct(dmed, 97.5),
                         'classical_mean_ms': c[3].mean(), 'pqc_mean_ms': p[3].mean(),
                         'diff_mean_ms': p[3].mean() - c[3].mean(),
                         'diff_mean_ci_lo': pct(dmean, 2.5), 'diff_mean_ci_hi': pct(dmean, 97.5),
                         'classical_p95_ms': pct(c[3], 95), 'pqc_p95_ms': pct(p[3], 95),
                         'diff_p95_ms': pct(p[3], 95) - pct(c[3], 95),
                         'diff_p95_ci_lo': pct(dp95, 2.5), 'diff_p95_ci_hi': pct(dp95, 97.5),
                         'ratio_mean_pqc_over_classical': p[3].mean() / c[3].mean(),
                         'mannwhitney_p_reference_only': mwp,
                         'ci_excludes_zero_mean': not (pct(dmean, 2.5) <= 0 <= pct(dmean, 97.5))})
    return pd.DataFrame(rows), pd.DataFrame(comp), pd.DataFrame(runrows)


def per_group(runs: pd.DataFrame, cols: list[str]) -> pd.DataFrame:
    g = runs.groupby(['ues', 'profile'])[cols]
    out = g.mean().add_suffix('_mean').join(g.std(ddof=1).add_suffix('_sd')) \
        .join(g.min().add_suffix('_min')).join(g.max().add_suffix('_max'))
    out['runs'] = runs.groupby(['ues', 'profile']).size()
    return out.reset_index()


# ------------------------------------------------------------------ figures
def style():
    plt.rcParams.update({
        'figure.facecolor': SURFACE, 'axes.facecolor': SURFACE, 'savefig.facecolor': SURFACE,
        'font.family': 'DejaVu Sans', 'font.size': 9.5, 'axes.titlesize': 10.5,
        'axes.titleweight': 'bold', 'axes.titlelocation': 'left', 'axes.labelcolor': INK2,
        'axes.edgecolor': GRID, 'axes.linewidth': 0.8, 'axes.grid': True, 'grid.color': GRID,
        'grid.linewidth': 0.6, 'axes.axisbelow': True, 'xtick.color': INK2, 'ytick.color': INK2,
        'xtick.major.size': 0, 'ytick.major.size': 0, 'axes.spines.top': False,
        'axes.spines.right': False, 'legend.frameon': False, 'text.color': INK,
        'lines.linewidth': 2, 'lines.markersize': 5.5})


def header(fig, title, handles, labels, top=0.80):
    """Title + legend in a fixed band above the panels (figure coordinates)."""
    fig.tight_layout(rect=(0, 0, 1, top))
    fig.suptitle(title, x=0.01, y=0.995, ha='left', va='top', fontsize=11.5, fontweight='bold')
    if handles:
        fig.legend(handles, labels, loc='upper left', bbox_to_anchor=(0.005, top + 0.115), ncol=2,
                   fontsize=9, handlelength=1.6)


def save(fig, out: Path, name: str):
    for ext in ('png', 'svg'):
        fig.savefig(out / f'{name}.{ext}', dpi=200, bbox_inches='tight')
    plt.close(fig)


def end_label(ax, x, y, prof, dy=0):
    ax.annotate(SHORT[prof], (x, y), xytext=(6, dy), textcoords='offset points',
                va='center', ha='left', fontsize=8.5, color=INK2)


def line_panels(df, metrics, titles, ylabel, name, out, suptitle, xs=None, band=None):
    fig, axes = plt.subplots(1, len(metrics), figsize=(3.6 * len(metrics), 3.3), sharey=False)
    axes = np.atleast_1d(axes)
    for ax, mcol, title in zip(axes, metrics, titles):
        for prof in PROFILES:
            d = df[df['profile'] == prof].sort_values('ues')
            x = d['ues'].to_numpy()
            ax.plot(x, d[mcol], color=COLOR[prof], marker='o', label=LABEL[prof],
                    markeredgecolor=SURFACE, markeredgewidth=1.2, zorder=3)
            if band and band.get(mcol):
                lo, hi = band[mcol]
                ax.fill_between(x, d[lo], d[hi], color=COLOR[prof], alpha=0.14, linewidth=0, zorder=2)
        ys = {p: df[(df['profile'] == p)].sort_values('ues')[mcol].iloc[-1] for p in PROFILES}
        gap = (ys['pqc'] - ys['classical'])
        for p in PROFILES:
            end_label(ax, df['ues'].max(), ys[p], p, dy=(5 if (p == 'pqc') == (gap >= 0) else -5))
        ax.set_title(title)
        ax.set_xlabel('Concurrent UEs (N)')
        ax.set_xticks(sorted(df['ues'].unique()))
        ax.tick_params(axis='x', labelsize=8)
        ax.set_xlim(-3, df['ues'].max() + 14)
        lo_y = min(0, ax.get_ylim()[0])
        ax.set_ylim(bottom=lo_y)
    axes[0].set_ylabel(ylabel)
    header(fig, suptitle, *axes[0].get_legend_handles_labels())
    save(fig, out, name)


def fig_cdf(flows, out, kind, ns):
    fig, axes = plt.subplots(1, len(ns), figsize=(3.4 * len(ns), 3.1), sharey=True)
    for ax, n in zip(axes, ns):
        for prof in PROFILES:
            v = np.sort(flows[(flows['kind'] == kind) & (flows['ues'] == n) & (flows['profile'] == prof)
                              & flows['accepted']]['latency_ms'].to_numpy())
            y = np.arange(1, len(v) + 1) / len(v)
            # extend the last step to the axis edge so a short tail does not look truncated
            ax.step(np.append(v, 1e6), np.append(y, 1.0), where='post', color=COLOR[prof],
                    label=LABEL[prof])
        ax.set_title(f'N = {n}')
        ax.set_xlabel('Registration latency (ms)')
        hi = np.percentile(flows[(flows['kind'] == kind) & (flows['ues'] == n) & flows['accepted']]
                           ['latency_ms'], 99.5)
        ax.set_xlim(0, max(hi * 1.15, 10))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{v:.0%}'))
    axes[0].set_ylabel('Share of registrations')
    header(fig, f'{"Re-registration" if kind == "rereg" else "Initial registration"} latency CDF '
           '(x-axis cut at the 99.5th percentile)', *axes[0].get_legend_handles_labels())
    save(fig, out, f'latency_cdf_{kind}')


def fig_box(flows, out, kind):
    ns = sorted(flows['ues'].unique())
    fig, ax = plt.subplots(figsize=(10, 3.6))
    w = 0.36
    for j, prof in enumerate(PROFILES):
        data = [flows[(flows['kind'] == kind) & (flows['ues'] == n) & (flows['profile'] == prof)
                      & flows['accepted']]['latency_ms'].to_numpy() for n in ns]
        pos = np.arange(len(ns)) + (j - 0.5) * (w + 0.04)
        bp = ax.boxplot(data, positions=pos, widths=w, whis=(5, 95), showfliers=False,
                        patch_artist=True, medianprops={'color': INK, 'linewidth': 1.4},
                        whiskerprops={'color': COLOR[prof], 'linewidth': 1.2},
                        capprops={'color': COLOR[prof], 'linewidth': 1.2},
                        boxprops={'linewidth': 0})
        for b in bp['boxes']:
            b.set_facecolor(COLOR[prof])
            b.set_alpha(0.85)
        ax.plot([], [], color=COLOR[prof], linewidth=6, label=LABEL[prof])
    ax.set_xticks(np.arange(len(ns)), [str(n) for n in ns])
    ax.set_xlabel('Concurrent UEs (N)')
    ax.set_ylabel('Registration latency (ms)')
    ax.set_ylim(bottom=0)
    ax.legend(loc='upper left', bbox_to_anchor=(0, 1.13), ncol=2, fontsize=9)
    ax.set_title(f'{"Re-registration" if kind == "rereg" else "Initial registration"} latency by load '
                 '(box = IQR, line = median, whiskers = p5-p95; 3 runs pooled)', pad=26)
    fig.tight_layout()
    save(fig, out, f'latency_box_{kind}')


def fig_nf_bars(nfdf, out, n, value_col, ylabel, title, name):
    d = nfdf[nfdf['ues'] == n]
    order = (d.groupby('nf')[value_col].mean().sort_values(ascending=False).index.tolist())
    fig, ax = plt.subplots(figsize=(8.5, 3.4))
    w = 0.38
    x = np.arange(len(order))
    for j, prof in enumerate(PROFILES):
        dd = d[d['profile'] == prof].set_index('nf').reindex(order)
        ax.bar(x + (j - 0.5) * (w + 0.03), dd[value_col], width=w, color=COLOR[prof],
               label=LABEL[prof], edgecolor=SURFACE, linewidth=1)
        sd = dd.get(value_col.replace('_mean', '_sd'))
        if sd is not None:
            ax.errorbar(x + (j - 0.5) * (w + 0.03), dd[value_col], yerr=sd, fmt='none',
                        ecolor=INK2, elinewidth=0.9, capsize=2)
    ax.set_xticks(x, [o.upper() for o in order])
    ax.set_ylabel(ylabel)
    ax.legend(loc='upper right', fontsize=9)
    ax.set_title(title)
    ax.grid(axis='x', visible=False)
    fig.tight_layout()
    save(fig, out, name)


# ------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--vmb', required=True, type=Path)
    ap.add_argument('--vma', required=True, type=Path)
    ap.add_argument('--out', required=True, type=Path)
    ap.add_argument('--bootstrap', type=int, default=B_DEFAULT)
    ap.add_argument('--seed', type=int, default=20261119)
    ap.add_argument('--expect-runs', type=int, default=66)
    ap.add_argument('--series', choices=sorted(SERIES), default='ctrl-on',
                    help='gNB series of the input tree (only changes the environment notes)')
    a = ap.parse_args()

    out = a.out
    (out / 'tables').mkdir(parents=True, exist_ok=True)
    (out / 'figures').mkdir(parents=True, exist_ok=True)
    runs, flows, problems, pairs = load_runs(a.vmb, a.vma)
    if len(runs) != a.expect_runs:
        problems.append(f'counted runs {len(runs)} != expected {a.expect_runs}')

    # ---- latency
    lat, comp, lat_runs = latency_tables(flows, a.bootstrap, a.seed)
    # ---- SBI / CPU per run derived
    runs['sbi_rate_mbit_s'] = runs['sbi_ip_bytes'] * 8 / runs['duration_s'] / 1e6
    reg = flows[flows['accepted']].groupby('run_id').size().rename('registrations_accepted_window')
    runs = runs.merge(reg, left_on='run_id', right_index=True, how='left')
    runs['sbi_kib_per_registration_cycle'] = runs['sbi_ip_bytes'] / runs['registrations_accepted_window'] / 1024
    runs['tls_handshakes_per_100_reg'] = runs['tls_handshakes_window'] / runs['registrations_accepted_window'] * 100
    runs = runs.sort_values(['ues', 'profile', 'rep'])

    sbi_cols = ['sbi_ip_bytes', 'sbi_tcp_payload_bytes', 'sbi_packets', 'sbi_rate_mbit_s',
                'sbi_kib_per_registration_cycle', 'registrations_accepted_window',
                'tls_handshakes_window', 'tls_handshakes_per_100_reg']
    sbi_g = per_group(runs, sbi_cols)
    cpu_cols = [f'cpu_{e}' for e in CPU_ENTITIES] + ['cpu_core9_sum'] + \
               [f'memws_mib_{e}' for e in CPU_ENTITIES if e not in ('host',)] + \
               ['vmb_cpu_busy_pct_mean', 'vmb_nr_ue_cpu_pct_mean', 'vmb_nr_gnb_cpu_pct_mean']
    cpu_g = per_group(runs, cpu_cols)

    nf_rows = []
    for _, r in runs.iterrows():
        for nf in SBI_NFS:
            nf_rows.append({'run_id': r['run_id'], 'ues': r['ues'], 'profile': r['profile'], 'nf': nf,
                            'tx_kib_s': r[f'sbi_tx_{nf}'] / r['duration_s'] / 1024,
                            'rx_kib_s': r[f'sbi_rx_{nf}'] / r['duration_s'] / 1024,
                            'tx_kib_per_reg': r[f'sbi_tx_{nf}'] / r['registrations_accepted_window'] / 1024,
                            'rx_kib_per_reg': r[f'sbi_rx_{nf}'] / r['registrations_accepted_window'] / 1024,
                            'cpu_pct': r[f'cpu_{nf}'], 'tls_handshakes': r[f'tls_hs_{nf}']})
    nf_runs = pd.DataFrame(nf_rows)
    gq = nf_runs.groupby(['ues', 'profile', 'nf'])
    nf_g = gq.mean(numeric_only=True).add_suffix('_mean').join(
        gq.std(ddof=1, numeric_only=True).add_suffix('_sd')).reset_index()

    # sbi comparison per N (run-level, 3 vs 3)
    sbi_comp = []
    for n in sorted(runs['ues'].unique()):
        c = runs[(runs['ues'] == n) & (runs['profile'] == 'classical')]
        p = runs[(runs['ues'] == n) & (runs['profile'] == 'pqc')]
        for col in ('sbi_rate_mbit_s', 'sbi_kib_per_registration_cycle', 'cpu_core9_sum'):
            cm, pm = c[col].mean(), p[col].mean()
            t = stats.ttest_ind(p[col], c[col], equal_var=False)
            vc, vp = c[col].var(ddof=1) / len(c), p[col].var(ddof=1) / len(p)
            se = math.sqrt(vc + vp)
            dfw = (vc + vp) ** 2 / (vc ** 2 / (len(c) - 1) + vp ** 2 / (len(p) - 1)) if se > 0 else 1
            tc = stats.t.ppf(0.975, dfw)
            sbi_comp.append({'diff_ci_lo': pm - cm - tc * se, 'diff_ci_hi': pm - cm + tc * se, 'welch_df': dfw,'ues': n, 'metric': col, 'classical_mean': cm, 'pqc_mean': pm,
                             'diff': pm - cm, 'ratio_pqc_over_classical': pm / cm if cm else float('nan'),
                             'classical_sd': c[col].std(ddof=1), 'pqc_sd': p[col].std(ddof=1),
                             'welch_p_n3_vs_3': float(t.pvalue)})
    sbi_comp = pd.DataFrame(sbi_comp)

    # ---- write tables
    T = out / 'tables'
    flows.to_csv(T / 'flows_all.csv', index=False)
    runs.to_csv(T / 'runs.csv', index=False)
    lat.to_csv(T / 'latency_by_group.csv', index=False)
    lat_runs.to_csv(T / 'latency_by_run.csv', index=False)
    comp.to_csv(T / 'latency_comparison.csv', index=False)
    sbi_g.to_csv(T / 'sbi_by_group.csv', index=False)
    sbi_comp.to_csv(T / 'sbi_cpu_comparison.csv', index=False)
    nf_g.to_csv(T / 'sbi_cpu_by_nf.csv', index=False)
    cpu_g.to_csv(T / 'cpu_by_group.csv', index=False)
    pd.DataFrame([{'run_id': rid, 'pair': k, 'ip_bytes': v} for rid, d in pairs.items()
                  for k, v in d.items()]).to_csv(T / 'sbi_pairs_by_run.csv', index=False)

    # ---- figures
    style()
    F = out / 'figures'
    for kind in KINDS:
        d = lat[lat['kind'] == kind]
        nm = 'Re-registration' if kind == 'rereg' else 'Initial registration'
        line_panels(d, ['p50_ms', 'p95_ms', 'p99_ms'], ['Median (p50)', 'p95', 'p99'],
                    'Latency (ms)', f'latency_vs_ues_{kind}', F,
                    f'{nm} latency vs load (Request -> Accept, UE clock; band = 95% cluster-bootstrap CI)',
                    band={'p50_ms': ('p50_ci_lo', 'p50_ci_hi'), 'p95_ms': ('p95_ci_lo', 'p95_ci_hi')})
        fig_box(flows, F, kind)
    fig_cdf(flows, F, 'rereg', [1, 50, 100])
    # difference plot
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.2))
    for ax, kind in zip(axes, KINDS):
        d = comp[comp['kind'] == kind].sort_values('ues')
        if kind == 'initial':
            d = d[d['ues'] > 1]   # N = 1: 3 initial registrations per group, CI spans ±80 ms (see table)
        ax.axhline(0, color=MUTED, linewidth=1)
        ax.errorbar(d['ues'], d['diff_mean_ms'],
                    yerr=[d['diff_mean_ms'] - d['diff_mean_ci_lo'], d['diff_mean_ci_hi'] - d['diff_mean_ms']],
                    fmt='o', color=INK2, ecolor=INK2, elinewidth=1.2, capsize=3, markersize=5)
        ax.set_title('Re-registration' if kind == 'rereg' else 'Initial registration (N = 1 omitted: 3 samples)')
        ax.set_xlabel('Concurrent UEs (N)')
        ax.set_xticks(sorted(d['ues']))
        ax.tick_params(axis='x', labelsize=8)
    axes[0].set_ylabel('PQC - Classical, mean (ms)')
    header(fig, 'Mean latency difference PQC - Classical with 95% cluster-bootstrap CI', [], [], top=0.90)
    save(fig, F, 'latency_diff_mean')

    # SBI / CPU differences (run level, Welch 95% CI, 3 vs 3 runs)
    fig, axes = plt.subplots(1, 2, figsize=(9, 3.2))
    for ax, (col, ttl, scale, unit) in zip(axes, (
            ('sbi_kib_per_registration_cycle', 'SBI bytes per registration cycle', 1024, 'bytes'),
            ('cpu_core9_sum', 'CPU of the 9 SBI NFs (summed)', 1, '% of one core'))):
        d = sbi_comp[sbi_comp['metric'] == col].sort_values('ues')
        ax.axhline(0, color=MUTED, linewidth=1)
        ax.errorbar(d['ues'], d['diff'] * scale,
                    yerr=[(d['diff'] - d['diff_ci_lo']) * scale, (d['diff_ci_hi'] - d['diff']) * scale],
                    fmt='o', color=INK2, ecolor=INK2, elinewidth=1.2, capsize=3, markersize=5)
        ax.set_title(ttl)
        ax.set_ylabel(f'PQC - Classical ({unit})')
        ax.set_xlabel('Concurrent UEs (N)')
        ax.set_xticks(sorted(d['ues']))
        ax.tick_params(axis='x', labelsize=8)
    header(fig, 'PQC - Classical difference of run means with 95% Welch CI (3 vs 3 runs)', [], [], top=0.90)
    save(fig, F, 'sbi_cpu_diff')

    line_panels(sbi_g, ['sbi_rate_mbit_s_mean', 'sbi_kib_per_registration_cycle_mean'],
                ['SBI data rate (Mbit/s)', 'SBI bytes per registration cycle (KiB)'], '',
                'sbi_vs_ues', F,
                'Inter-NF SBI traffic (IP bytes incl. headers, ACKs, TLS; mean of 3 runs, band = min-max)',
                band={'sbi_rate_mbit_s_mean': ('sbi_rate_mbit_s_min', 'sbi_rate_mbit_s_max'),
                      'sbi_kib_per_registration_cycle_mean': ('sbi_kib_per_registration_cycle_min',
                                                              'sbi_kib_per_registration_cycle_max')})
    nmax = int(runs['ues'].max())
    fig_nf_bars(nf_g, F, nmax, 'tx_kib_s_mean', 'TX rate (KiB/s)',
                f'SBI transmit rate per NF at N = {nmax} (mean of 3 runs, bar = SD)', 'sbi_nf_tx_rate')
    fig_nf_bars(nf_g, F, nmax, 'cpu_pct_mean', 'CPU (% of one core)',
                f'VM A CPU per NF at N = {nmax} (mean over window, mean of 3 runs, bar = SD)', 'cpu_nf')
    line_panels(cpu_g, ['cpu_core9_sum_mean', 'cpu_host_mean'],
                ['9 SBI NFs, summed (% of one core)', 'VM A host (% of all cores)'], 'CPU (%)',
                'cpu_vs_ues', F, 'VM A CPU vs load (mean over window; band = min-max of 3 runs)',
                band={'cpu_core9_sum_mean': ('cpu_core9_sum_min', 'cpu_core9_sum_max'),
                      'cpu_host_mean': ('cpu_host_min', 'cpu_host_max')})

    # ---- inputs record
    inp = {'created_utc': dt.datetime.now(dt.timezone.utc).isoformat(), 'vmb': str(a.vmb),
           'vma': str(a.vma), 'runs': len(runs), 'flows_in_window': len(flows),
           'bootstrap': a.bootstrap, 'seed': a.seed, 'series': a.series,
           'script_sha256': hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
           'problems': problems}
    (out / 'inputs.json').write_text(json.dumps(inp, indent=2))
    write_summary(out, runs, lat, comp, sbi_g, sbi_comp, nf_g, cpu_g, problems, a)
    write_summary_zh(out, runs, flows, lat, comp, sbi_g, sbi_comp, nf_g, cpu_g, problems, a)
    print(json.dumps({'out': str(out), 'runs': len(runs), 'flows': len(flows), 'problems': problems}, indent=2))
    return 1 if problems else 0


def md_table(df: pd.DataFrame, cols: list[str], fmt: dict) -> str:
    head = '| ' + ' | '.join(fmt.get(c, (c, None))[0] for c in cols) + ' |'
    sep = '|' + '|'.join('---:' for _ in cols) + '|'
    lines = [head, sep]
    for _, r in df.iterrows():
        cells = []
        for c in cols:
            f = fmt.get(c, (c, None))[1]
            v = r[c]
            cells.append(f(v) if f else str(v))
        lines.append('| ' + ' | '.join(cells) + ' |')
    return '\n'.join(lines)


def write_summary(out, runs, lat, comp, sbi_g, sbi_comp, nf_g, cpu_g, problems, a):
    f1 = lambda v: f'{v:.1f}'  # noqa: E731
    f0 = lambda v: f'{v:.0f}'  # noqa: E731
    f2 = lambda v: f'{v:.2f}'  # noqa: E731
    ci = lambda lo, hi: f'[{lo:+.1f}, {hi:+.1f}]'  # noqa: E731
    L = ['# Formal matrix: classical vs PQC — aggregate results', '',
         f'Generated {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M UTC} by '
         '`scripts/analysis/aggregate_formal.py`.', '',
         f'- Counted runs: **{len(runs)}** '
         f'({(runs.profile == "classical").sum()} classical, {(runs.profile == "pqc").sum()} pqc); '
         f'N = {", ".join(str(n) for n in sorted(runs.ues.unique()))}; 3 repeats each; 300 s per run.',
         f'- Data problems found by the script: **{len(problems)}**'
         + ('' if not problems else ' — see inputs.json'), '']
    for kind, nm in (('rereg', 'Re-registration'), ('initial', 'Initial registration')):
        d = lat[lat.kind == kind].pivot(index='ues', columns='profile')
        L += [f'## {nm} latency (ms, Request → Accept, UE clock)', '',
              '| N | flows C / P | success C / P | p50 C | p50 P | p95 C | p95 P | p99 C | p99 P | mean C | mean P |',
              '|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
        for n in d.index:
            r = d.loc[n]
            L.append(f'| {n} | {r[("flows","classical")]} / {r[("flows","pqc")]} | '
                     f'{r[("success_rate","classical")]:.1%} / {r[("success_rate","pqc")]:.1%} | '
                     + ' | '.join(f'{r[(m, p)]:.1f}' for m in ('p50_ms', 'p95_ms', 'p99_ms', 'mean_ms')
                                  for p in PROFILES) + ' |')
        cc = comp[comp.kind == kind]
        L += ['', f'PQC − classical ({nm.lower()}), 95 % two-stage cluster-bootstrap CI '
              f'(B = {a.bootstrap}):', '',
              '| N | Δ p50 | CI | Δ mean | CI | Δ p95 | CI | CI(mean) excludes 0 |',
              '|---:|---:|---:|---:|---:|---:|---:|:---:|']
        for _, r in cc.iterrows():
            L.append(f'| {r.ues} | {r.diff_p50_ms:+.1f} | {ci(r.diff_p50_ci_lo, r.diff_p50_ci_hi)} | '
                     f'{r.diff_mean_ms:+.2f} | {ci(r.diff_mean_ci_lo, r.diff_mean_ci_hi)} | '
                     f'{r.diff_p95_ms:+.1f} | {ci(r.diff_p95_ci_lo, r.diff_p95_ci_hi)} | '
                     f'{"yes" if r.ci_excludes_zero_mean else "no"} |')
        L.append('')
    d = sbi_g.pivot(index='ues', columns='profile')
    L += ['## SBI traffic between the 9 SBI NFs (VM A capture, window [T0, T0+300 s))', '',
          '| N | rate C (Mbit/s) | rate P | KiB/cycle C | KiB/cycle P | TLS handshakes C | TLS handshakes P |',
          '|---:|---:|---:|---:|---:|---:|---:|']
    for n in d.index:
        r = d.loc[n]
        L.append(f'| {n} | {r[("sbi_rate_mbit_s_mean","classical")]:.3f} ± {r[("sbi_rate_mbit_s_sd","classical")]:.3f} | '
                 f'{r[("sbi_rate_mbit_s_mean","pqc")]:.3f} ± {r[("sbi_rate_mbit_s_sd","pqc")]:.3f} | '
                 f'{r[("sbi_kib_per_registration_cycle_mean","classical")]:.2f} | '
                 f'{r[("sbi_kib_per_registration_cycle_mean","pqc")]:.2f} | '
                 f'{r[("tls_handshakes_window_mean","classical")]:.1f} | {r[("tls_handshakes_window_mean","pqc")]:.1f} |')
    g = runs.groupby(['ues', 'profile']).agg(b=('sbi_ip_bytes', 'mean'), hs=('tls_handshakes_window', 'mean')).unstack()
    L += ['', 'PQC − classical SBI bytes per run (mean of 3 vs 3 runs). The excess does not grow with N, i.e. it is '
          'a roughly fixed per-run cost, which is why the per-cycle excess shrinks as N grows. Attributing it to the '
          'larger PQC TLS handshakes (ML-DSA-65 certificates/signatures, ML-KEM key shares) is an inference that '
          'has not been verified packet by packet (possible from monitor/sbi.pcap).', '',
          '| N | extra KiB per run | TLS handshakes | extra KiB per handshake |', '|---:|---:|---:|---:|']
    for n in g.index:
        ex = (g.loc[n, ('b', 'pqc')] - g.loc[n, ('b', 'classical')]) / 1024
        L.append(f'| {n} | {ex:.1f} | {g.loc[n, ("hs", "pqc")]:.0f} | {ex / g.loc[n, ("hs", "pqc")]:.1f} |')
    d = cpu_g.pivot(index='ues', columns='profile')
    L += ['', '## VM A CPU (mean over window; mean of 3 runs)', '',
          '| N | 9 SBI NFs C (% core) | 9 SBI NFs P | host C (% all) | host P | tcpdump C | tcpdump P |',
          '|---:|---:|---:|---:|---:|---:|---:|']
    for n in d.index:
        r = d.loc[n]
        L.append(f'| {n} | {r[("cpu_core9_sum_mean","classical")]:.1f} | {r[("cpu_core9_sum_mean","pqc")]:.1f} | '
                 f'{r[("cpu_host_mean","classical")]:.1f} | {r[("cpu_host_mean","pqc")]:.1f} | '
                 f'{r[("cpu_tcpdump_mean","classical")]:.2f} | {r[("cpu_tcpdump_mean","pqc")]:.2f} |')
    L += ['', '## Definitions and limitations', '',
          '- Latency: first Registration Request → Registration Accept in the UE log (1 ms resolution); '
          'only flows whose first Request lies in [T0, T0+300 s). Failures would be counted, not set to 0 ms '
          '(there were none).',
          '- Registration is not a TLS handshake measurement: SBI connections are mostly reused; new '
          'handshakes per window are reported separately (NF client callback log, counted from T0 − 1 s '
          'because the VM A clock ran up to ~30 ms ahead late in the matrix; VM A post-check counts from T0 '
          'and therefore under-counts N = 100 by 3-4).',
          '- "Initial" includes the first registration after a fresh core rebuild in every run '
          '(connection set-up inside the core); it is kept as measured.',
          '- SBI bytes = IPv4 total length incl. IP/TCP headers, ACKs, TLS handshakes and retransmissions, '
          'each packet counted once at its source NF; not HTTP/2 application bytes. A registration cycle '
          'also contains de-registration and PDU session set-up / release traffic.',
          '- VM A and VM B clocks differ by tens of ms (VM A from ≈8 ms behind to ≈30 ms ahead over the day); 1-s SBI bins over 300 s make this '
          'negligible, but cross-VM sub-interval decomposition is not done.',
          '- CI: two-stage cluster bootstrap over runs then flows (3 runs per group is few; CIs mainly reflect '
          'run-to-run spread). Mann-Whitney p-values in the CSV assume independent flows and are for reference only.',
          f'- {SERIES[a.series]["gnb_en"]}; UE image ueransim-ue:v3.2.7-rereg-startup-fix. '
          + ('Gate 1.1.0 for N ≤ 50, 1.1.1 for N ≥ 60 (TLS-verification parsing fix only).'
             if a.series == 'ctrl-on' else 'Gate 1.1.1 for all runs.'),
          '- Both VMs share one physical host (VMware); not a two-host reproduction.', '',
          '## Files', '', '- tables/: flows_all, runs, latency_by_group, latency_by_run, latency_comparison, '
          'sbi_by_group, sbi_cpu_comparison, sbi_cpu_by_nf, cpu_by_group, sbi_pairs_by_run',
          '- figures/: latency_vs_ues_{rereg,initial}, latency_box_{rereg,initial}, latency_cdf_rereg, '
          'latency_diff_mean, sbi_cpu_diff, sbi_vs_ues, sbi_nf_tx_rate, cpu_nf, cpu_vs_ues (PNG + SVG)']
    (out / 'SUMMARY.md').write_text('\n'.join(L) + '\n')


if __name__ == '__main__':
    sys.exit(main())
