#!/usr/bin/env python3
"""Compare two gNB series (ctrl-on = SCTP_NODELAY on, standard = UERANSIM default).

Reads the tables written by aggregate_formal.py for each series and writes
  <out>/compare_series.csv, compare_rereg_latency.{png,svg}, compare_sbi_cpu.{png,svg},
  COMPARE.zh-TW.md
The two series ran on different days with the same order file; the series is not
randomised against time, so differences between series are confounded with
day-to-day state of the host (stated in the output).

  python scripts/analysis/compare_series.py \
    --ctrl-on validation-results/latency/analysis/formal-ctrl-on \
    --standard validation-results/latency/analysis/formal-standard \
    --out validation-results/latency/analysis/compare-series
"""
from __future__ import annotations

import argparse
import datetime as dt
import sys
from pathlib import Path

import matplotlib
matplotlib.use('Agg')
import matplotlib.pyplot as plt  # noqa: E402
from matplotlib.lines import Line2D  # noqa: E402
import pandas as pd  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parent))
from aggregate_formal import COLOR, PROFILES, SHORT, SURFACE, header, save, style  # noqa: E402

SERIES = ('ctrl-on', 'standard')
SLABEL = {'ctrl-on': 'SCTP_NODELAY on (self-built gNB)', 'standard': 'Standard gNB (UERANSIM default)'}
SZH = {'ctrl-on': 'NODELAY 開', 'standard': '標準 gNB'}
LS = {'ctrl-on': '-', 'standard': '--'}
MK = {'ctrl-on': 'o', 'standard': 's'}


def load(d: Path) -> pd.DataFrame:
    lat = pd.read_csv(d / 'tables' / 'latency_by_group.csv')
    lat = lat[lat.kind == 'rereg'][['ues', 'profile', 'flows', 'mean_ms', 'p50_ms', 'p95_ms', 'p99_ms']]
    sbi = pd.read_csv(d / 'tables' / 'sbi_by_group.csv')[['ues', 'profile', 'sbi_rate_mbit_s_mean',
                                                          'sbi_kib_per_registration_cycle_mean',
                                                          'registrations_accepted_window_mean']]
    cpu = pd.read_csv(d / 'tables' / 'cpu_by_group.csv')[['ues', 'profile', 'cpu_core9_sum_mean', 'cpu_host_mean']]
    return lat.merge(sbi, on=['ues', 'profile']).merge(cpu, on=['ues', 'profile'])


def panels(df, metrics, titles, ylabel, name, out, suptitle):
    fig, axes = plt.subplots(1, len(metrics), figsize=(3.7 * len(metrics), 3.4))
    for ax, m, t in zip(axes, metrics, titles):
        for s in SERIES:
            for p in PROFILES:
                d = df[(df.series == s) & (df.profile == p)].sort_values('ues')
                ax.plot(d.ues, d[m], color=COLOR[p], ls=LS[s], marker=MK[s], markeredgecolor=SURFACE,
                        markeredgewidth=1.0, zorder=3)
        ax.set_title(t)
        ax.set_xlabel('Concurrent UEs (N)')
        ax.set_xticks(sorted(df.ues.unique()))
        ax.tick_params(axis='x', labelsize=8)
        ax.set_ylim(bottom=0)
    axes[0].set_ylabel(ylabel)
    h = ([Line2D([], [], color=COLOR[p], lw=2, label=SHORT[p]) for p in PROFILES]
         + [Line2D([], [], color='#52514e', ls=LS[s], marker=MK[s], lw=1.6, label=SLABEL[s]) for s in SERIES])
    header(fig, suptitle, h, [x.get_label() for x in h], top=0.76)
    save(fig, out, name)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--ctrl-on', required=True, type=Path)
    ap.add_argument('--standard', required=True, type=Path)
    ap.add_argument('--out', required=True, type=Path)
    a = ap.parse_args()
    a.out.mkdir(parents=True, exist_ok=True)
    df = pd.concat([load(a.ctrl_on).assign(series='ctrl-on'), load(a.standard).assign(series='standard')])
    df.to_csv(a.out / 'compare_series.csv', index=False)
    style()
    panels(df, ['mean_ms', 'p50_ms', 'p95_ms'], ['Mean', 'Median (p50)', 'p95'], 'Re-registration latency (ms)',
           'compare_rereg_latency', a.out, 'Re-registration latency: SCTP_NODELAY on vs standard gNB')
    panels(df, ['sbi_rate_mbit_s_mean', 'cpu_core9_sum_mean'], ['SBI data rate (Mbit/s)', 'CPU of 9 SBI NFs (% of one core)'],
           '', 'compare_sbi_cpu', a.out, 'VM A load: SCTP_NODELAY on vs standard gNB')
    write_md(df, a)
    return 0


def write_md(df, a):
    w = df.pivot_table(index='ues', columns=['series', 'profile'])
    L = ['# 兩個 gNB 系列的比較：SCTP_NODELAY 開 vs. 標準 gNB', '',
         f'產生時間 {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M} UTC，由 `scripts/analysis/compare_series.py` 從兩個系列的'
         f' `tables/` 計算（`{a.ctrl_on}`、`{a.standard}`）。', '',
         '## 重新註冊延遲（ms；3 場合併）', '',
         '| N | 平均 開 C / P | 平均 標準 C / P | p50 開 C / P | p50 標準 C / P | p95 開 C / P | p95 標準 C / P |',
         '|---:|---:|---:|---:|---:|---:|---:|']
    for n in w.index:
        r = w.loc[n]
        c = [f'{r[(m, s, "classical")]:.1f} / {r[(m, s, "pqc")]:.1f}'
             for m in ('mean_ms', 'p50_ms', 'p95_ms') for s in SERIES]
        L.append(f'| {n} | ' + ' | '.join(c) + ' |')
    L += ['', '## VM A 負載（3 場平均）', '',
          '| N | SBI Mbit/s 開 C / P | SBI Mbit/s 標準 C / P | 每週期 KiB 開 C / P | 每週期 KiB 標準 C / P | '
          '9 NF CPU % 開 C / P | 9 NF CPU % 標準 C / P |', '|---:|---:|---:|---:|---:|---:|---:|']
    for n in w.index:
        r = w.loc[n]
        c = []
        for m, f in (('sbi_rate_mbit_s_mean', '.3f'), ('sbi_kib_per_registration_cycle_mean', '.2f'),
                     ('cpu_core9_sum_mean', '.1f')):
            c += [f'{r[(m, s, "classical")]:{f}} / {r[(m, s, "pqc")]:{f}}' for s in SERIES]
        L.append(f'| {n} | ' + ' | '.join(c) + ' |')
    wsum = (df.mean_ms * df.flows).groupby(df.series).sum() / df.flows.groupby(df.series).sum()
    mean = wsum.to_frame('mean_ms')
    nmax = int(df.ues.max())
    m = df[df.ues == nmax].groupby('series')[['sbi_rate_mbit_s_mean', 'sbi_kib_per_registration_cycle_mean',
                                               'cpu_core9_sum_mean']].mean()
    L += ['', '## 觀察', '',
          f'- 重新註冊延遲（所有 N、兩組合併的加權平均）：{SZH["ctrl-on"]} {mean.loc["ctrl-on"].iloc[0]:.1f} ms，'
          f'{SZH["standard"]} {mean.loc["standard"].iloc[0]:.1f} ms。兩個系列唯一刻意的差別是 gNB 是否設 SCTP_NODELAY。',
          f'- 每週期 SBI bytes（N = {nmax}）：{SZH["ctrl-on"]} {m.loc["ctrl-on"].iloc[1]:.2f} KiB，'
          f'{SZH["standard"]} {m.loc["standard"].iloc[1]:.2f} KiB；9 NF CPU：{m.loc["ctrl-on"].iloc[2]:.1f}% 與 '
          f'{m.loc["standard"].iloc[2]:.1f}%。這兩項的系列間差異沒有預先的假設，原因未查證。',
          '', '## 限制', '',
          '- 兩個系列在不同日期執行（ctrl-on 2026-11-19、standard 2026-11-21），順序檔相同，但系列本身沒有和時間交錯或隨機化；'
          '系列之間的差異會混入主機當天的狀態（其他負載、VM 排程、時鐘），只有延遲的量級差異（約 ' + f'{mean.loc["standard"].iloc[0] / mean.loc["ctrl-on"].iloc[0]:.1f}' + ' 倍）遠大於這類干擾。',
          '- 兩台 VM 在同一台實體主機上。每個系列內 PQC 與 classical 的比較請看各系列自己的 SUMMARY。', '',
          '圖：`compare_rereg_latency.png|svg`（顏色 = TLS 組別，實線圓點 = NODELAY 開，虛線方塊 = 標準 gNB）、'
          '`compare_sbi_cpu.png|svg`。數值：`compare_series.csv`。']
    (a.out / 'COMPARE.zh-TW.md').write_text('\n'.join(L) + '\n')


if __name__ == '__main__':
    sys.exit(main())
