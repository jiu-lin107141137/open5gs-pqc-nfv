"""Traditional-Chinese reports.

Two-profile (classical / pqc), called by aggregate_formal.py:
SUMMARY.zh-TW.md (summary tables + definitions) and FIGURES.zh-TW.md (one section
per figure: what it shows, how to read it, what the data shows, what not to read
into it).  Every number is computed from the same tables the figures use, so the
text cannot drift from the figures when the analysis is re-run.

Four-profile (classical / pqc / qkd / pqc-qkd), run on the output directory of
aggregate_qkd4.py (reads only OUT/tables/*.csv):
    python3 scripts/analysis/report_zh.py --qkd4 OUT [--font FONT_FILE]
writes OUT/figures-zh/<name>.{png,svg,pdf} (Chinese labels, for the thesis) and
OUT/FIGURES-qkd4.zh-TW.md (one caption section per figure, numbers from the tables).
"""
from __future__ import annotations

import datetime as dt
import json

import numpy as np
import pandas as pd

PROFILES = ('classical', 'pqc')
ZH = {'classical': 'classical', 'pqc': 'pqc'}
KIND_ZH = {'rereg': '重新註冊', 'initial': '首次接入'}

SERIES = {
    'ctrl-on': {
        'gnb_en': 'gNB with SCTP_NODELAY=1 (self-built control gNB)',
        'gnb_zh': 'gNB 為自建、開啟 SCTP_NODELAY',
        'excluded_zh': '失敗的嘗試 formal-classical-ctrl-on-ue060-r1-20261119-161355'
                       '（prepare 被 VM A 誤判拒絕，沒有執行 UE）不計入。',
        'latency_cause_zh': '所以註冊延遲主要反映 NF 處理與網路，而非密碼學成本。',
        'hs_window_zh': '計數窗口從 T0 − 1 s 開始，因為矩陣後段 VM A 時鐘比 VM B 快到約 30 ms，核心重建後的第一批握手時間戳會略早於 T0；'
                        'VM A post-check 從 T0 起算，所以 N = 100 的場次少算了 3–4 次。',
        'clock_zh': '兩台 VM 各自向網路 NTP 校時，一天之內 VM A 由慢約 8 ms 變成快約 30 ms。'},
    'standard': {
        'gnb_en': 'standard gNB ghcr.io/borjis131/gnb:v3.2.7 (UERANSIM default, no SCTP_NODELAY)',
        'gnb_zh': 'gNB 為標準映像 ghcr.io/borjis131/gnb:v3.2.7（UERANSIM 預設，未設 SCTP_NODELAY）',
        'excluded_zh': '本系列沒有失敗或不計入的嘗試（VM A 索引 not-included 為空）。',
        'latency_cause_zh': ('本系列的延遲主要由 gNB 未設 SCTP_NODELAY 時 NGAP 訊息約 200 ms 的等待決定'
                             '（同一環境開啟 NODELAY 的系列重新註冊平均約 17 ms），PQC 的影響遠小於這個變動；'
                             '中位數隨 N 在約 40 ms 與約 220 ms 間跳動，反映的是這個等待被觸發的比例，不是核心負載。'),
        'hs_window_zh': '計數窗口從 T0 − 1 s 開始（與 ctrl-on 系列相同；該系列發現 VM A 時鐘可能比 VM B 快數十 ms，'
                        '核心重建後的第一批握手時間戳會略早於 T0）。',
        'clock_zh': '兩台 VM 各自向網路 NTP 校時；本系列沒有另外量兩者的時差（前一系列實測為數十 ms 等級）。'},
}


def _ci(lo, hi, d=1):
    return f'[{lo:+.{d}f}, {hi:+.{d}f}]'


def _rng(s: pd.Series, d=1, unit=' ms'):
    return f'{s.min():.{d}f}–{s.max():.{d}f}{unit}'


def _facts(runs, flows, lat, comp, sbi_g, sbi_comp, nf_g, cpu_g):
    """Numbers quoted in the text, computed once."""
    F = {}
    for kind in ('rereg', 'initial'):
        d = lat[lat.kind == kind]
        c = comp[comp.kind == kind]
        F[kind] = {
            'p50': {p: d[d.profile == p]['p50_ms'] for p in PROFILES},
            'p95': {p: d[d.profile == p]['p95_ms'] for p in PROFILES},
            'p99': {p: d[d.profile == p]['p99_ms'] for p in PROFILES},
            'max': {p: d[d.profile == p]['max_ms'].max() for p in PROFILES},
            'n_ci_excl': int(c['ci_excludes_zero_mean'].sum()),
            'n_total': len(c),
            'excl_ns': c[c['ci_excludes_zero_mean']]['ues'].tolist(),
            'excl_rows': c[c['ci_excludes_zero_mean']],
            'diff_mean_absmax': c['diff_mean_ms'].abs().max(),
            'diff_mean_absmax_n': int(c.loc[c['diff_mean_ms'].abs().idxmax(), 'ues']),
            'diff_mean_range': (c['diff_mean_ms'].min(), c['diff_mean_ms'].max()),
            'n_excl_pos': int((c['ci_excludes_zero_mean'] & (c['diff_mean_ms'] > 0)).sum()),
            'n_pos': int((c['diff_mean_ms'] > 0).sum()),
            'excl_pos_max': c[c['ci_excludes_zero_mean'] & (c['diff_mean_ms'] > 0)]['diff_mean_ms'].max()
            if (c['ci_excludes_zero_mean'] & (c['diff_mean_ms'] > 0)).any() else float('nan'),
            'p50_ge10': {p: d[(d.profile == p) & (d.ues >= 10)]['p50_ms'] for p in PROFILES},
            'flows': {p: int(d[d.profile == p]['flows'].sum()) for p in PROFILES},
            'accepted': {p: int(d[d.profile == p]['accepted'].sum()) for p in PROFILES},
            'retry': {p: int(d[d.profile == p]['with_retry'].sum()) for p in PROFILES},
        }
    cdf = {}
    for n in (1, 50, 100):
        for p in PROFILES:
            v = flows[(flows.kind == 'rereg') & (flows.ues == n) & (flows.profile == p) & flows.accepted]['latency_ms']
            cdf[(n, p)] = ((v <= 20).mean(), (v <= 30).mean(), v.max())
    F['cdf'] = cdf
    q = flows[(flows.kind == 'rereg') & flows.accepted].groupby(['ues', 'profile'])['latency_ms']
    F['iqr_lo'], F['iqr_hi'] = q.quantile(0.25).min(), q.quantile(0.75).max()
    g = sbi_g.set_index(['ues', 'profile'])
    nmax = int(runs.ues.max())
    F['nmax'] = nmax
    F['rate_nmax'] = {p: g.loc[(nmax, p), 'sbi_rate_mbit_s_mean'] for p in PROFILES}
    F['rate_ratio_pct'] = (F['rate_nmax']['pqc'] / F['rate_nmax']['classical'] - 1) * 100
    x = runs[runs.ues >= 10]
    F['rate_slope_kbit_per_ue'] = {p: np.polyfit(x[x.profile == p].ues, x[x.profile == p].sbi_rate_mbit_s, 1)[0] * 1000
                                   for p in PROFILES}
    F['kib_cycle_ge20'] = {p: sbi_g[(sbi_g.ues >= 20) & (sbi_g.profile == p)]['sbi_kib_per_registration_cycle_mean']
                           for p in PROFILES}
    F['kib_cycle_n1'] = {p: g.loc[(1, p), 'sbi_kib_per_registration_cycle_mean'] for p in PROFILES}
    gb = runs.groupby(['ues', 'profile'])['sbi_ip_bytes'].mean().unstack()
    extra = (gb['pqc'] - gb['classical']) / 1024
    F['extra_kib_run'] = extra
    hs = runs.groupby(['ues', 'profile'])['tls_handshakes_window'].mean().unstack()
    F['hs'] = hs
    F['extra_kib_hs'] = extra / hs['pqc']
    sc = sbi_comp[sbi_comp.metric == 'sbi_kib_per_registration_cycle']
    F['sbi_cycle_ci_excl'] = int(((sc.diff_ci_lo > 0) | (sc.diff_ci_hi < 0)).sum())
    rc = sbi_comp[sbi_comp.metric == 'sbi_rate_mbit_s']
    rx = (rc.diff_ci_lo > 0) | (rc.diff_ci_hi < 0)
    F['sbi_run_ci_excl_ns'] = rc[rx]['ues'].tolist()
    F['sbi_run_ci_incl_ns'] = rc[~rx]['ues'].tolist()
    F['sbi_cycle_pos'] = int((sc['diff'] > 0).sum())
    cc = sbi_comp[sbi_comp.metric == 'cpu_core9_sum']
    F['cpu_ci_excl'] = int(((cc.diff_ci_lo > 0) | (cc.diff_ci_hi < 0)).sum())
    F['cpu_ci_excl_ns'] = cc[(cc.diff_ci_lo > 0) | (cc.diff_ci_hi < 0)]['ues'].tolist()
    nfn = nf_g[nf_g.ues == nmax]
    order = nfn.groupby('nf')['tx_kib_s_mean'].mean().sort_values(ascending=False)
    F['nf_order'] = order
    F['nf_tx_ratio'] = {nf: (nfn[(nfn.nf == nf) & (nfn.profile == 'pqc')]['tx_kib_s_mean'].iloc[0]
                             / nfn[(nfn.nf == nf) & (nfn.profile == 'classical')]['tx_kib_s_mean'].iloc[0])
                        for nf in order.index if order[nf] > 0}
    cpu_order = nfn.groupby('nf')['cpu_pct_mean'].mean().sort_values(ascending=False)
    F['nf_cpu_order'] = cpu_order
    cg = cpu_g.set_index(['ues', 'profile'])
    F['cpu9_nmax'] = {p: cg.loc[(nmax, p), 'cpu_core9_sum_mean'] for p in PROFILES}
    F['host_nmax'] = {p: cg.loc[(nmax, p), 'cpu_host_mean'] for p in PROFILES}
    F['tcpdump_nmax'] = {p: cg.loc[(nmax, p), 'cpu_tcpdump_mean'] for p in PROFILES}
    F['vmb_busy_max'] = runs['vmb_cpu_busy_pct_mean'].max()
    F['gate'] = (runs.schedule_gate_p99_ms.min(), runs.schedule_gate_p99_ms.max(), bool(runs.schedule_gate_pass.all()))
    F['gate_versions'] = runs.groupby('gate_version')['ues'].agg(['min', 'max', 'count'])
    return F


def _ns(v):
    return ', '.join(str(int(x)) for x in v)


def _extra_sentence(F):
    e, inc = F['extra_kib_run'], F['sbi_run_ci_incl_ns']
    if not inc:
        return (f'PQC 每場固定多出約 {e.mean():.0f} KiB（各 N {e.min():.0f}–{e.max():.0f} KiB），'
                '多出的量不隨 N 增加，屬於每場大致固定的額外成本，因此 N 越大，平均到每個週期的差異越小。')
    if (e > 0).all() and e.min() >= 0.4 * e.max():
        return (f'PQC 每場都多出 bytes，約 {e.mean():.0f} KiB（各 N {e.min():.0f}–{e.max():.0f} KiB），不隨 N 增加，'
                '大致是每場固定的額外成本，因此 N 越大，平均到每個週期的差異越小；'
                f'但 N = {_ns(inc)} 時每場資料量的 Welch CI 含 0（3 場對 3 場，檢定力低）。')
    exc = F['sbi_run_ci_excl_ns']
    return (f'PQC 每場多出的量介於 {e.min():.0f}–{e.max():.0f} KiB，各 N 不一致；'
            + (f'N = {_ns(exc)} 時差值可分辨（每場資料量的 Welch CI 不含 0），' if exc else '')
            + f'N = {_ns(inc)} 時差值小於場次之間的變動（CI 含 0），不能當成每場固定的成本。')


def _diff_sentence(r):
    n, k, kp = r['n_total'], r['n_ci_excl'], r['n_excl_pos']
    exp = n * 0.05
    s = (f'{n} 個 N 中有 {k} 個的平均差 CI 不含 0'
         + (f'（N = {", ".join(str(x) for x in r["excl_ns"])}），其中 {kp} 個為正值（PQC 較慢）' if k else '')
         + f'；全部 {n} 個 N 中有 {r["n_pos"]} 個平均差為正。若兩組真的沒有差異，純屬偶然只預期約 {exp:.1f} 個不含 0。')
    if k > 2 * exp and kp >= k - 1:
        s += (f'因此資料**可能顯示 PQC 有很小的額外延遲**（CI 不含 0 者最大 {r["excl_pos_max"]:+.2f} ms），'
              '但大小未隨 N 一致增加，且每組只有 3 場，群集 bootstrap 可能低估場次之間的變異，**目前還不足以下結論**；'
              '要確認需要更多場次。')
    elif k:
        s += '方向不一致，看不出穩定趨勢。'
    else:
        s += '在現有資料下分不出差異。'
    return s


def _lat_table(lat, kind):
    d = lat[lat.kind == kind].pivot(index='ues', columns='profile')
    L = ['| N | 筆數 C / P | 成功率 C / P | p50 C | p50 P | p95 C | p95 P | p99 C | p99 P | 平均 C | 平均 P |',
         '|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for n in d.index:
        r = d.loc[n]
        L.append(f'| {n} | {r[("flows", "classical")]} / {r[("flows", "pqc")]} | '
                 f'{r[("success_rate", "classical")]:.1%} / {r[("success_rate", "pqc")]:.1%} | '
                 + ' | '.join(f'{r[(m, p)]:.1f}' for m in ('p50_ms', 'p95_ms', 'p99_ms', 'mean_ms') for p in PROFILES)
                 + ' |')
    return L


def _comp_table(comp, kind):
    L = ['| N | Δ p50 | 95% CI | Δ 平均 | 95% CI | Δ p95 | 95% CI | 平均差的 CI 不含 0 |',
         '|---:|---:|---:|---:|---:|---:|---:|:---:|']
    for _, r in comp[comp.kind == kind].iterrows():
        L.append(f'| {r.ues} | {r.diff_p50_ms:+.1f} | {_ci(r.diff_p50_ci_lo, r.diff_p50_ci_hi)} | '
                 f'{r.diff_mean_ms:+.2f} | {_ci(r.diff_mean_ci_lo, r.diff_mean_ci_hi)} | '
                 f'{r.diff_p95_ms:+.1f} | {_ci(r.diff_p95_ci_lo, r.diff_p95_ci_hi)} | '
                 f'{"是" if r.ci_excludes_zero_mean else "否"} |')
    return L


def write_summary_zh(out, runs, flows, lat, comp, sbi_g, sbi_comp, nf_g, cpu_g, problems, a):
    F = _facts(runs, flows, lat, comp, sbi_g, sbi_comp, nf_g, cpu_g)
    rr, ii = F['rereg'], F['initial']
    nmax = F['nmax']
    gv = F['gate_versions']
    L = ['# 正式矩陣：classical 與 PQC 彙總結果', '',
         f'產生時間 {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M UTC}，由 `scripts/analysis/aggregate_formal.py` 產生。'
         '本文件的所有數字都在執行時從資料計算；資料或腳本改變後重新執行即會同步更新。英文版為 `SUMMARY.md`，'
         '各圖說明見 `FIGURES.zh-TW.md`。', '',
         '## 1. 資料範圍', '',
         f'- 計入的正式場次：**{len(runs)}** 場（classical {(runs.profile == "classical").sum()} 場、'
         f'pqc {(runs.profile == "pqc").sum()} 場）。',
         f'- UE 數 N = {", ".join(str(n) for n in sorted(runs.ues.unique()))}；每個 N、每組各 3 次；每場量測 300 秒；'
         '每台 UE 每 10 秒解除註冊後重新註冊一次，開機錯開 10/N 秒。',
         f'- 註冊總數：classical 首次接入 {ii["flows"]["classical"]:,}、重新註冊 {rr["flows"]["classical"]:,}；'
         f'pqc 首次接入 {ii["flows"]["pqc"]:,}、重新註冊 {rr["flows"]["pqc"]:,}。',
         f'- 成功：classical {ii["accepted"]["classical"] + rr["accepted"]["classical"]:,}／'
         f'{ii["flows"]["classical"] + rr["flows"]["classical"]:,}、pqc '
         f'{ii["accepted"]["pqc"] + rr["accepted"]["pqc"]:,}／{ii["flows"]["pqc"] + rr["flows"]["pqc"]:,}；'
         f'有重試的註冊：classical {ii["retry"]["classical"] + rr["retry"]["classical"]}、'
         f'pqc {ii["retry"]["pqc"] + rr["retry"]["pqc"]}。',
         f'- 觸發排程門檻（UE 實際開始解除註冊 − 預定時間，p99 < 50 ms）：各場 {F["gate"][0]:.1f}–{F["gate"][1]:.1f} ms，'
         f'{"全部通過" if F["gate"][2] else "有未通過的場次（已照實記錄）"}。',
         f'- 腳本檢查到的資料問題：**{len(problems)}** 項' + ('' if not problems else '（見 inputs.json）') + '。', '']
    L += ['## 2. 重新註冊延遲（ms；Request → Accept；UE 時鐘）', ''] + _lat_table(lat, 'rereg')
    L += ['', f'PQC − classical（重新註冊），95% 兩階段群集 bootstrap 信賴區間（B = {a.bootstrap}）：', '']
    L += _comp_table(comp, 'rereg')
    L += ['', '## 3. 首次接入延遲（ms）', '',
          '首次接入包含「每場核心剛重建後的第一筆註冊」（核心內部建立 SBI 連線），照實保留。'
          'N = 1 每組只有 3 筆首次接入，統計量很不穩定。', ''] + _lat_table(lat, 'initial')
    L += ['', 'PQC − classical（首次接入）：', ''] + _comp_table(comp, 'initial')
    d = sbi_g.pivot(index='ues', columns='profile')
    L += ['', '## 4. SBI 流量（VM A 擷取 9 個 SBI NF 之間的流量；窗口 [T0, T0+300 s)）', '',
          '| N | 資料率 C（Mbit/s） | 資料率 P | 每週期 KiB C | 每週期 KiB P | 新 TLS 握手 C | 新 TLS 握手 P |',
          '|---:|---:|---:|---:|---:|---:|---:|']
    for n in d.index:
        r = d.loc[n]
        L.append(f'| {n} | {r[("sbi_rate_mbit_s_mean", "classical")]:.3f} ± {r[("sbi_rate_mbit_s_sd", "classical")]:.3f} | '
                 f'{r[("sbi_rate_mbit_s_mean", "pqc")]:.3f} ± {r[("sbi_rate_mbit_s_sd", "pqc")]:.3f} | '
                 f'{r[("sbi_kib_per_registration_cycle_mean", "classical")]:.2f} | '
                 f'{r[("sbi_kib_per_registration_cycle_mean", "pqc")]:.2f} | '
                 f'{r[("tls_handshakes_window_mean", "classical")]:.1f} | {r[("tls_handshakes_window_mean", "pqc")]:.1f} |')
    L += ['', '「每週期」= 窗口內 SBI 總 bytes ÷ 窗口內成功註冊數；一個週期包含解除註冊、註冊、PDU Session 建立與釋放。'
          '「±」為 3 場的標準差。', '',
          'PQC 每場比 classical 多出的 SBI bytes（3 場平均相減）：', '',
          '| N | 每場多出 KiB | 每場新 TLS 握手 | 每次握手平均多出 KiB |', '|---:|---:|---:|---:|']
    for n in F['extra_kib_run'].index:
        L.append(f'| {n} | {F["extra_kib_run"][n]:.1f} | {F["hs"].loc[n, "pqc"]:.0f} | {F["extra_kib_hs"][n]:.1f} |')
    L += ['', _extra_sentence(F) + '把它歸因於 PQC TLS 握手較大（ML-DSA-65 憑證與簽章、ML-KEM 金鑰交換）是**推論**，'
          '尚未逐封包驗證（可從各場 `monitor/sbi.pcap` 驗證）。']
    d = cpu_g.pivot(index='ues', columns='profile')
    L += ['', '## 5. VM A CPU（窗口內平均；3 場平均）', '',
          '| N | 9 個 SBI NF 合計 C（% 單核） | 9 個 NF 合計 P | 整機 C（% 全部核心） | 整機 P | tcpdump C | tcpdump P |',
          '|---:|---:|---:|---:|---:|---:|---:|']
    for n in d.index:
        r = d.loc[n]
        L.append(f'| {n} | {r[("cpu_core9_sum_mean", "classical")]:.1f} | {r[("cpu_core9_sum_mean", "pqc")]:.1f} | '
                 f'{r[("cpu_host_mean", "classical")]:.1f} | {r[("cpu_host_mean", "pqc")]:.1f} | '
                 f'{r[("cpu_tcpdump_mean", "classical")]:.2f} | {r[("cpu_tcpdump_mean", "pqc")]:.2f} |')
    ex = rr['excl_rows']
    L += ['', '## 6. 初步觀察（不是最終結論）', '',
          f'1. **註冊延遲兩組差異很小。** 重新註冊中位數 classical {_rng(rr["p50"]["classical"])}、pqc {_rng(rr["p50"]["pqc"])}；'
          f'各 N 的平均差介於 {rr["diff_mean_range"][0]:+.2f} 與 {rr["diff_mean_range"][1]:+.2f} ms 之間。'
          + _diff_sentence(rr),
          '2. **原因推測：註冊時幾乎不包含 TLS 握手。** SBI 連線大多沿用，每場只有約 '
          f'{F["hs"]["pqc"].median():.0f} 次新握手（集中在第一個 UE 註冊時），' + SERIES[a.series]['latency_cause_zh'],
          '3. **SBI 流量：** ' + _extra_sentence(F) +
          f'N = {nmax} 時資料率 classical {F["rate_nmax"]["classical"]:.3f}、pqc {F["rate_nmax"]["pqc"]:.3f} Mbit/s。',
          f'4. **VM A CPU 兩組相近。** N = {nmax} 時 9 個 NF 合計 classical {F["cpu9_nmax"]["classical"]:.1f}%、'
          f'pqc {F["cpu9_nmax"]["pqc"]:.1f}%（單核百分比）；11 個 N 之中有 {F["cpu_ci_excl"]} 個的差值 CI 不含 0。',
          '', '## 7. 定義與限制', '',
          '- **延遲**：UE 日誌中第一次「Sending Initial Registration」到「Registration accept received」，解析度 1 ms。'
          '只計入第一次 Request 落在 [T0, T0+300 s) 的註冊；沒有收到 Accept 的會計為失敗，不會當成 0 ms（本矩陣沒有失敗）。',
          '- **註冊延遲不等於 TLS 握手時間**：每次註冊不一定建立新的 TCP/TLS 連線；新握手數另外列出。',
          '- **首次接入**包含每場核心重建後的第一筆註冊，照實保留、不刪除。',
          '- **SBI bytes** = IPv4 總長度（含 IP/TCP 標頭、ACK、TLS 握手與重傳），每個封包只在來源 NF 計一次；'
          '不是 HTTP/2 應用層資料量。各 NF 的 TX、RX 是不同視角，全網總量不能把 TX 與 RX 相加。',
          '- **新 TLS 握手**來自 NF 客戶端的握手完成日誌，不分完整／恢復握手，也無法對應到個別註冊。'
          + SERIES[a.series]['hs_window_zh'],
          '- **時鐘**：' + SERIES[a.series]['clock_zh'] +
          'SBI 以每秒為單位、窗口 300 秒，影響可忽略；但不做跨 VM 的細部時間相減。',
          '- **信賴區間**：先重抽場次、再重抽場次內的註冊（兩階段群集 bootstrap），因為同一場的註冊共用同一個核心實例，'
          '彼此不獨立。每組只有 3 場，CI 主要反映場次之間的差異。CSV 中的 Mann-Whitney p 值假設註冊彼此獨立，僅供參考。'
          'SBI 與 CPU 的差值用 3 場對 3 場的 Welch t 信賴區間。',
          f'- **環境**：{SERIES[a.series]["gnb_zh"]}；UE 映像 ueransim-ue:v3.2.7-rereg-startup-fix。'
          + '；'.join(f'gate {v} 用於 N = {r["min"]}–{r["max"]}（{r["count"]} 場）' for v, r in gv.iterrows())
          + ('，兩版差別只在 VM A 驗證 TLS 時的輸出判讀。' if len(gv) > 1 else '。'),
          '- 兩台 VM 在同一台實體主機上（VMware），不是論文中兩台實體主機的重現。',
          f'- {SERIES[a.series]["excluded_zh"]}', '',
          '## 8. 檔案', '',
          '- `tables/`：flows_all（每筆註冊）、runs（每場）、latency_by_group、latency_by_run、latency_comparison、'
          'sbi_by_group、sbi_cpu_comparison、sbi_cpu_by_nf、cpu_by_group、sbi_pairs_by_run',
          '- `figures/`：11 張圖，PNG 與 SVG 各一份；說明見 `FIGURES.zh-TW.md`']
    (out / 'SUMMARY.zh-TW.md').write_text('\n'.join(L) + '\n')
    write_figures_zh(out, F, comp, lat)


def write_figures_zh(out, F, comp, lat):
    rr, ii, nmax = F['rereg'], F['initial'], F['nmax']
    cdf = F['cdf']
    common = ('**共同規則**：藍色 = classical（X25519 + RSA-PSS），橘色 = pqc（X25519MLKEM768 + ML-DSA-65）；'
              '線尾另有文字標籤，不只靠顏色分辨。橫軸「Concurrent UEs (N)」是同時在線的 UE 數，刻度 1、10、20 … 100 依實際數值排列。'
              '每張圖都有 PNG（簡報、文件）與 SVG（論文、可無損縮放）。')
    S = []

    def sec(fn, title, what, read, data, caveat):
        S.extend([f'## {title}', '', f'檔案：`figures/{fn}.png`、`figures/{fn}.svg`', '',
                  f'**畫什麼**：{what}', '', f'**怎麼讀**：{read}', '', f'**目前資料顯示**：{data}', '',
                  f'**注意**：{caveat}', ''])

    x = comp[(comp.kind == 'rereg') & (comp.ues == rr['diff_mean_absmax_n'])].iloc[0]
    sec('latency_vs_ues_rereg', '圖 1　重新註冊延遲 vs. UE 數',
        '每個 N 下、3 場合併的重新註冊延遲的中位數（左）、p95（中）、p99（右）。',
        '點與線是 3 場合併後的百分位數；左、中兩格的淺色帶是 95% 兩階段群集 bootstrap 信賴區間。'
        'p99 只依賴最慢的 1% 樣本，波動大，所以不畫信賴帶。三格的縱軸刻度不同，不能跨格比高低。',
        f'中位數 classical {_rng(rr["p50"]["classical"])}、pqc {_rng(rr["p50"]["pqc"])}，兩條線大多重疊；'
        f'p95 classical {_rng(rr["p95"]["classical"])}、pqc {_rng(rr["p95"]["pqc"])}；'
        f'p99 classical {_rng(rr["p99"]["classical"])}、pqc {_rng(rr["p99"]["pqc"])}。'
        f'最明顯的偏離在 N = {int(x.ues)}（pqc p95 {lat[(lat.kind == "rereg") & (lat.ues == x.ues) & (lat.profile == "pqc")]["p95_ms"].iloc[0]:.0f} ms），'
        '但相鄰的 N 沒有同樣現象。',
        '延遲以 UE 日誌 1 ms 解析度記錄，中位數會呈現整數階梯；相差 1–2 ms 的差別在解析度附近，不宜過度解讀。'
        '帶狀區重疊代表在現有 3 場下分不出差異，不代表「證明相同」。')
    sec('latency_vs_ues_initial', '圖 2　首次接入延遲 vs. UE 數',
        '與圖 1 相同的版面，對象換成每台 UE 開機後的第一次註冊（每場 N 筆，3 場共 3N 筆）。',
        '同圖 1。樣本數比重新註冊少很多（N = 1 每組只有 3 筆），信賴帶較寬。',
        f'N ≥ 10 時中位數 classical {_rng(ii["p50_ge10"]["classical"])}、pqc {_rng(ii["p50_ge10"]["pqc"])}'
        f'（重新註冊中位數 classical {_rng(rr["p50"]["classical"])}）；N = 1 的中位數 classical '
        f'{ii["p50"]["classical"].iloc[0]:.0f} ms、pqc {ii["p50"]["pqc"].iloc[0]:.0f} ms。'
        f'最大值 classical {ii["max"]["classical"]:.0f} ms、pqc {ii["max"]["pqc"]:.0f} ms。',
        '每場核心剛重建，第一個註冊的 UE 要讓核心內部建立 SBI 連線，所以較慢；N 越小，這一筆佔的比例越大，'
        'N = 1 的首次接入幾乎就是「重建後第一筆」。這一筆照實保留，不能解讀為 TLS 演算法成本。')
    sec('latency_box_rereg', '圖 3　重新註冊延遲箱形圖', '每個 N 下兩組的分布：箱子 = 第 25–75 百分位（IQR），黑線 = 中位數，鬚 = p5–p95。',
        '同一個 N 的兩個箱子並排比較；箱子越高代表中間一半的註冊越分散。為了看清主體，p5–p95 以外的點不畫，'
        '尾端請看圖 5 或表格的 p99／max。',
        f'所有 N、兩組的箱子（IQR）都落在 {F["iqr_lo"]:.0f}–{F["iqr_hi"]:.0f} ms 之間，兩組的箱子大多重疊；鬚的上端（p95）classical {_rng(rr["p95"]["classical"])}、'
        f'pqc {_rng(rr["p95"]["pqc"])}。',
        '這是 3 場合併的分布；場次之間的差異（例如某一場整體偏慢）會混在一起，要看場次差異請用 `tables/latency_by_run.csv`。')
    sec('latency_box_initial', '圖 4　首次接入延遲箱形圖', '同圖 3，對象為首次接入。', '同圖 3。',
        '低 N 的箱子較寬、鬚較長，因為樣本少且包含重建後第一筆；與重新註冊的比較請對照圖 3。',
        'N = 1 每組只有 3 筆，箱形圖只是 3 個點的摘要，僅供參考。')
    sec('latency_cdf_rereg', '圖 5　重新註冊延遲累積分布（CDF）',
        f'N = 1、50、{nmax} 三種負載下，延遲 ≤ x ms 的註冊所佔比例。',
        '曲線越靠左代表越快；同一個高度（例如 50%）對應的橫軸值就是該百分位數。兩條曲線水平距離就是兩組在該百分位的差距。'
        '橫軸截在 99.5 百分位，讓主體看得清楚；最慢的 0.5% 不在畫面內。',
        '；'.join(f'N = {n}：≤ 20 ms 的比例 classical {cdf[(n, "classical")][0]:.1%}、pqc {cdf[(n, "pqc")][0]:.1%}，'
                 f'最大值 {cdf[(n, "classical")][2]:.0f} / {cdf[(n, "pqc")][2]:.0f} ms' for n in (1, 50, nmax)) + '。',
        '曲線呈階梯狀是因為延遲解析度 1 ms。N = 1 每組只有 87 筆，曲線較粗糙。')
    sec('latency_diff_mean', '圖 6　平均延遲差（PQC − classical）與 95% 信賴區間',
        '每個 N 的平均延遲差（點）與兩階段群集 bootstrap 95% 信賴區間（誤差條）。左：重新註冊；右：首次接入（不畫 N = 1）。',
        '0 的水平線代表「沒有差別」。誤差條跨過 0 = 在現有資料下分不出差異；整條在 0 之上 = PQC 較慢；整條在 0 之下 = PQC 較快。',
        f'重新註冊：差值介於 {rr["diff_mean_range"][0]:+.2f} 至 {rr["diff_mean_range"][1]:+.2f} ms。' + _diff_sentence(rr)
        + ' '
        f'首次接入（N ≥ 10）：{int(comp[(comp.kind == "initial") & (comp.ues > 1)]["ci_excludes_zero_mean"].sum())} 個 N 的誤差條不跨 0。',
        '同時看 11 個 N 是多重比較：單一 N 不跨 0 不應單獨當成結論，要看不跨 0 的數量是否明顯多於偶然預期、方向是否一致。'
        '誤差條是 3 場資料的 bootstrap，場次少時可能偏窄。N = 1 的首次接入每組 3 筆，CI 約 ±80 ms，數字見表格。')
    rate = F['rate_nmax']
    kc = F['kib_cycle_ge20']
    sec('sbi_vs_ues', '圖 7　SBI 流量 vs. UE 數',
        '左：9 個 SBI NF 之間的總資料率（Mbit/s，窗口 300 秒）；右：平均每個註冊週期的 SBI bytes（KiB）。點為 3 場平均，淺色帶為 3 場最小–最大。',
        '左圖斜率代表每多一台 UE 增加多少流量；右圖接近水平代表每個週期的流量固定、總量與註冊數成正比。',
        f'資料率隨 N 線性增加，每增加 1 台 UE 約多 {F["rate_slope_kbit_per_ue"]["classical"]:.1f} kbit/s（classical）／'
        f'{F["rate_slope_kbit_per_ue"]["pqc"]:.1f} kbit/s（pqc）；N = {nmax} 時 {rate["classical"]:.3f} / {rate["pqc"]:.3f} Mbit/s。'
        f'每週期 bytes 在 N ≥ 20 時 classical {_rng(kc["classical"], 2, " KiB")}、pqc {_rng(kc["pqc"], 2, " KiB")}；'
        f'N = 1 較高（{F["kib_cycle_n1"]["classical"]:.1f} / {F["kib_cycle_n1"]["pqc"]:.1f} KiB），'
        '因為每場固定的背景與握手流量只分攤給 30 個週期。',
        f'N = {nmax} 時兩組資料率只差 {F["rate_ratio_pct"]:.2f}%，在這個刻度下兩條線看起來完全重疊；差異請看圖 8。'
        'bytes 為 IP 層總長度（含標頭、ACK、TLS 握手、重傳），不是 HTTP/2 應用資料量。')
    sec('sbi_cpu_diff', '圖 8　SBI bytes 與 CPU 的差值（PQC − classical）',
        '左：每個註冊週期的 SBI bytes 差（bytes）；右：9 個 SBI NF CPU 合計的差（% 單核）。點為 3 場平均相減，誤差條為 3 對 3 場的 Welch 95% 信賴區間。',
        '讀法同圖 6：誤差條不跨 0 代表有可分辨的差異。',
        f'SBI：{F["sbi_cycle_pos"]}/11 個 N 的 PQC 每週期 bytes 較多，{F["sbi_cycle_ci_excl"]}/11 個 N 的誤差條不跨 0；N = 1 約 '
        f'{(F["kib_cycle_n1"]["pqc"] - F["kib_cycle_n1"]["classical"]) * 1024:.0f} bytes，N 越大越小。'
        '換算成每場總量：' + _extra_sentence(F)
        + (f'平均約每次新握手 {F["extra_kib_hs"].mean():.1f} KiB。'
           if (F['extra_kib_run'] > 0).all() and F['extra_kib_run'].min() >= 0.4 * F['extra_kib_run'].max() else '')
        + f'CPU：{F["cpu_ci_excl"]}/11 個 N 的誤差條不跨 0'
        + (f'（N = {", ".join(str(n) for n in F["cpu_ci_excl_ns"])}）' if F['cpu_ci_excl'] else '') + '，N 大時誤差條變寬。',
        '「多出的 bytes 來自 PQC 握手較大」是推論，尚未逐封包驗證。每組只有 3 場，Welch CI 的自由度很小，區間偏寬。')
    order = F['nf_order']
    sec('sbi_nf_tx_rate', f'圖 9　N = {nmax} 時各 NF 的 SBI 傳送速率',
        f'N = {nmax} 時，每個 NF 發出的 SBI 流量（KiB/s，窗口 300 秒）；長條為 3 場平均，細線為標準差。',
        '依流量由大到小排列。這是「傳送」視角；同一個封包在接收端也會出現在另一個 NF 的接收量，所以各 NF 的長條不能和全網總量直接比較。',
        '由大到小：' + '、'.join(f'{nf.upper()} {order[nf]:.1f}' for nf in order.index) + ' KiB/s（兩組平均）。'
        '兩組比值（pqc ÷ classical）：' + '、'.join(f'{nf.upper()} {r:.3f}' for nf, r in F['nf_tx_ratio'].items()) + '。',
        '量測窗口內 NRF、NSSF 幾乎沒有流量（核心重建時的 NF 註冊與探索發生在 T0 之前，不在窗口內）。每個 NF 的收、送明細與每對 NF 之間的流量見 `tables/sbi_cpu_by_nf.csv`、`tables/sbi_pairs_by_run.csv`。')
    co = F['nf_cpu_order']
    sec('cpu_nf', f'圖 10　N = {nmax} 時 VM A 各 NF 的 CPU',
        f'N = {nmax} 時每個 SBI NF 容器的 CPU 使用率（窗口內每秒取樣的平均），長條為 3 場平均，細線為標準差。',
        'CPU 以「一個邏輯核心 = 100%」計，所以可以超過 100%，各 NF 之間可以相加。',
        '由高到低：' + '、'.join(f'{nf.upper()} {co[nf]:.1f}%' for nf in co.index) + '（兩組平均）。',
        'VM A 的 UPF、MongoDB、tcpdump 不在這張圖，數字見 `tables/cpu_by_group.csv`。CPU 取樣每秒一次，是平均負載，看不到短暫尖峰。')
    sec('cpu_vs_ues', '圖 11　VM A CPU vs. UE 數',
        '左：9 個 SBI NF 的 CPU 合計（% 單核）；右：VM A 整機 CPU（% 全部核心）。點為 3 場平均，淺色帶為 3 場最小–最大。',
        '左右兩格單位不同（單核百分比 vs. 整機百分比），不能直接比數值；看的是隨 N 的走勢與兩組是否分開。',
        f'兩者都隨 N 大致線性上升；N = {nmax} 時 9 個 NF 合計 classical {F["cpu9_nmax"]["classical"]:.1f}%、pqc '
        f'{F["cpu9_nmax"]["pqc"]:.1f}%，整機 {F["host_nmax"]["classical"]:.1f}% / {F["host_nmax"]["pqc"]:.1f}%。兩組的線大多落在彼此的帶狀範圍內。',
        f'整機 CPU 也包含 VM A 上的 tcpdump（N = {nmax} 時約 {F["tcpdump_nmax"]["classical"]:.1f}% 單核）與監測程式。'
        f'VM B（UE／gNB）整機 CPU 各場平均最高 {F["vmb_busy_max"]:.1f}%，遠低於飽和。兩台 VM 共用同一台實體主機。')
    head = ['# 各圖說明', '',
            f'產生時間 {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M UTC}，由 `scripts/analysis/aggregate_formal.py` 產生；'
            '文中數字都在執行時從資料計算。數值表與定義見 `SUMMARY.zh-TW.md`。', '', common, '',
            '| 圖 | 檔名 | 主題 |', '|---:|---|---|']
    titles = [s for s in S if s.startswith('## ')]
    files = [s for s in S if s.startswith('檔案：')]
    for t, f in zip(titles, files):
        no, name = t[3:].split('　', 1)
        head.append(f'| {no} | `{f.split("`")[1].replace("figures/", "").replace(".png", "")}` | {name} |')
    head.append('')
    (out / 'FIGURES.zh-TW.md').write_text('\n'.join(head + S) + '\n')


# ============================================================================
# Four-profile thesis figures (aggregate_qkd4.py output) — Chinese labels
# ============================================================================
Q4_PROFILES = ('classical', 'pqc', 'qkd', 'pqc-qkd')
Q4_SHORT = {'classical': 'Classical', 'pqc': 'PQC', 'qkd': 'QKD', 'pqc-qkd': 'PQC+QKD'}
Q4_LABEL = {'classical': 'Classical（X25519 + RSA-PSS 憑證）',
            'pqc': 'PQC（X25519MLKEM768 + ML-DSA-65 憑證）',
            'qkd': 'QKD（QKD 金鑰作 PSK，psk_ke）',
            'pqc-qkd': 'PQC+QKD（QKD PSK + X25519MLKEM768，psk_dhe_ke）'}
# Same categorical slots 1-4 as aggregate_qkd4.py (dataviz reference palette, light mode,
# adjacent-pair check passed). Marker and dash differ per profile so the figures stay
# readable in grayscale print and for colour-vision deficiency; text never uses series colour.
Q4_COLOR = {'classical': '#257de0', 'pqc': '#f47230', 'qkd': '#00b894', 'pqc-qkd': '#f2a600'}
Q4_MARKER = {'classical': 'o', 'pqc': 's', 'qkd': '^', 'pqc-qkd': 'D'}
Q4_DASH = {'classical': '-', 'pqc': '--', 'qkd': ':', 'pqc-qkd': '-.'}
Q4_CONTRASTS = ('PQC - Classical', 'QKD - Classical', 'PQC+QKD - Classical', 'PQC+QKD - PQC')
Q4_INK, Q4_INK2, Q4_MUTED, Q4_GRID, Q4_SURFACE = '#0b0b0b', '#52514e', '#8a8984', '#e4e3df', '#ffffff'
Q4_FONT_FAMILY = 'Noto Sans CJK TC'
# Latency end point of the aggregate being plotted (read from OUT/inputs.json 'endpoint').
Q4_EP = 'accept'
Q4_EP_ZH = {'accept': 'Registration Request → Registration Accept',
            'pdu': 'Registration Request → PDU Session 建立成功'}
Q4_EP_SHORT = {'accept': '終點 Registration Accept', 'pdu': '終點 PDU Session 建立'}
Q4_TTC = ('/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc',
          '/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc')


def _zh_contrast(c: str) -> str:
    return c.replace(' - ', ' − ')


def q4_font(font_file=None):
    """Register a Traditional-Chinese font with matplotlib and return its family name.

    matplotlib only indexes the first face of a .ttc (the JP face of Noto CJK, which draws
    some characters in Japanese forms), so the TC face is extracted once with fontTools
    into ~/.cache/report_zh/ and registered from there."""
    from pathlib import Path
    import matplotlib.font_manager as fm
    if font_file:
        fm.fontManager.addfont(str(font_file))
        return fm.FontProperties(fname=str(font_file)).get_name()
    if any(f.name == Q4_FONT_FAMILY for f in fm.fontManager.ttflist):
        return Q4_FONT_FAMILY
    cache = Path.home() / '.cache' / 'report_zh' / 'NotoSansCJKtc-Regular.otf'
    if not cache.is_file():
        src = next((Path(p) for p in Q4_TTC if Path(p).is_file()), None)
        if src is None:
            raise SystemExit('No Traditional-Chinese font found; install fonts-noto-cjk or pass --font FILE')
        from fontTools.ttLib import TTCollection
        cache.parent.mkdir(parents=True, exist_ok=True)
        for face in TTCollection(str(src)).fonts:
            if face['name'].getDebugName(1) == Q4_FONT_FAMILY:
                face.save(str(cache))
                break
        else:
            raise SystemExit(f'{Q4_FONT_FAMILY} face not found in {src}')
    fm.fontManager.addfont(str(cache))
    return Q4_FONT_FAMILY


def q4_style(family):
    import matplotlib.pyplot as plt
    plt.rcParams.update({
        'figure.facecolor': Q4_SURFACE, 'axes.facecolor': Q4_SURFACE, 'savefig.facecolor': Q4_SURFACE,
        'font.family': [family, 'DejaVu Sans'], 'font.size': 9.5, 'axes.titlesize': 10.5,
        'axes.titleweight': 'bold', 'axes.titlelocation': 'left', 'axes.labelcolor': Q4_INK2,
        'axes.edgecolor': Q4_GRID, 'axes.linewidth': 0.8, 'axes.grid': True, 'grid.color': Q4_GRID,
        'grid.linewidth': 0.6, 'axes.axisbelow': True, 'xtick.color': Q4_INK2, 'ytick.color': Q4_INK2,
        'xtick.major.size': 0, 'ytick.major.size': 0, 'axes.spines.top': False,
        'axes.spines.right': False, 'legend.frameon': False, 'text.color': Q4_INK,
        'lines.linewidth': 2, 'lines.markersize': 5.5, 'axes.unicode_minus': False,
        'svg.fonttype': 'path', 'pdf.fonttype': 3})


def _q4_save(fig, out, name):
    import matplotlib.pyplot as plt
    for ext in ('png', 'svg', 'pdf'):
        fig.savefig(out / f'{name}.{ext}', dpi=220, bbox_inches='tight')
    plt.close(fig)


def _q4_legend(fig, y=0.90, ncol=2):
    from matplotlib.lines import Line2D
    h = [Line2D([], [], color=Q4_COLOR[p], marker=Q4_MARKER[p], ls=Q4_DASH[p], markeredgecolor=Q4_SURFACE,
                lw=2, label=Q4_LABEL[p]) for p in Q4_PROFILES]
    fig.legend(h, [Q4_LABEL[p] for p in Q4_PROFILES], loc='upper left', bbox_to_anchor=(0.005, y), ncol=ncol,
               fontsize=8.5, handlelength=3)


def _q4_head(fig, title, legend=True, top=0.76):
    fig.tight_layout(rect=(0, 0, 1, top))
    fig.suptitle(title, x=0.01, y=0.995, ha='left', va='top', fontsize=11.5, fontweight='bold')
    if legend:
        _q4_legend(fig, y=top + 0.14)


def _q4_end_labels(ax, ys, x):
    """Profile names right of the line ends, spread apart so they never collide."""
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
        ax.annotate(Q4_SHORT[p], (x, frac[p]), xycoords=tr, xytext=(xt, yt), textcoords=tr, va='center',
                    ha='left', fontsize=8, color=Q4_INK2,
                    arrowprops={'arrowstyle': '-', 'color': Q4_MUTED, 'lw': 0.6, 'shrinkA': 0, 'shrinkB': 2})


def _q4_lines(df, metrics, titles, ylabel, name, out, title, band=None, scale=None):
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, len(metrics), figsize=(3.9 * len(metrics), 3.5))
    axes = np.atleast_1d(axes)
    xmax = df['ues'].max()
    for ax, col, ttl in zip(axes, metrics, titles):
        ys = {}
        k = (scale or {}).get(col, 1.0)
        for p in Q4_PROFILES:
            d = df[df['profile'] == p].sort_values('ues')
            if d.empty or col not in d:
                continue
            ax.plot(d['ues'], d[col] * k, color=Q4_COLOR[p], marker=Q4_MARKER[p], ls=Q4_DASH[p],
                    markeredgecolor=Q4_SURFACE, markeredgewidth=1.2, markersize=6, zorder=3)
            if band and col in band:
                ax.fill_between(d['ues'], d[band[col][0]] * k, d[band[col][1]] * k, color=Q4_COLOR[p],
                                alpha=0.10, linewidth=0, zorder=2)
            ys[p] = d[col].iloc[-1] * k
        ax.set_title(ttl)
        ax.set_xlabel('同時在線 UE 數（N）')
        ax.set_xticks(sorted(df['ues'].unique()))
        ax.tick_params(axis='x', labelsize=8)
        ax.set_xlim(-3, xmax * 1.28 + 4)
        ax.set_ylim(bottom=min(0, ax.get_ylim()[0]))
        _q4_end_labels(ax, ys, xmax)
    axes[0].set_ylabel(ylabel)
    _q4_head(fig, title)
    _q4_save(fig, out, name)


def _q4_diff(comp, value, lo, hi, ylabel, name, out, title, scale=1.0, clip_n=None):
    """Contrast panels. clip_n: scale the y-axis to the points with N >= clip_n; points with
    smaller N that fall outside are drawn as an arrow at the panel edge with their value."""
    import matplotlib.pyplot as plt
    fig, axes = plt.subplots(1, len(Q4_CONTRASTS), figsize=(3.1 * len(Q4_CONTRASTS), 3.1), sharey=True)
    ylim = None
    if clip_n is not None:
        k = comp[comp['ues'] >= clip_n]
        a, b = k[lo].min() * scale, k[hi].max() * scale
        pad = (b - a) * 0.12
        ylim = (min(a - pad, -pad), b + pad * 2.5)
    for ax, c in zip(axes, Q4_CONTRASTS):
        d = comp[comp['contrast'] == c].sort_values('ues')
        ax.axhline(0, color=Q4_MUTED, linewidth=1)
        if not d.empty:
            inside = d if ylim is None else d[(d[value] * scale >= ylim[0]) & (d[value] * scale <= ylim[1])]
            ax.errorbar(inside['ues'], inside[value] * scale,
                        yerr=[(inside[value] - inside[lo]) * scale, (inside[hi] - inside[value]) * scale],
                        fmt='o', color=Q4_INK2, ecolor=Q4_INK2, elinewidth=1.1, capsize=2.5, markersize=4.5)
            if ylim is not None:
                for _, r in d.drop(inside.index).iterrows():
                    up = r[value] * scale > ylim[1]
                    y = ylim[1] if up else ylim[0]
                    ax.annotate(f'N = {int(r["ues"])}：{r[value] * scale:+.0f}\n[{r[lo] * scale:+.0f}, {r[hi] * scale:+.0f}]',
                                (r['ues'], y), xytext=(max(d['ues']) * 0.32, y - (ylim[1] - ylim[0]) * (0.12 if up else -0.12)),
                                fontsize=7.5, color=Q4_INK2, ha='left', va='center',
                                arrowprops={'arrowstyle': '->' if up else '<-', 'color': Q4_INK2, 'lw': 1})
                ax.set_ylim(*ylim)
            ax.set_xticks(sorted(d['ues']))
        ax.set_title(_zh_contrast(c), fontsize=9.5)
        ax.set_xlabel('N')
        ax.tick_params(axis='x', labelsize=7)
    axes[0].set_ylabel(ylabel)
    _q4_head(fig, title, legend=False, top=0.88)
    _q4_save(fig, out, name)


def _q4_cdf(flows, out, ns):
    import matplotlib.pyplot as plt
    from matplotlib.ticker import FuncFormatter
    ns = [n for n in ns if n in set(flows['ues'])]
    fig, axes = plt.subplots(1, len(ns), figsize=(3.7 * len(ns), 3.3), sharey=True)
    axes = np.atleast_1d(axes)
    for ax, n in zip(axes, ns):
        sel = flows[(flows['kind'] == 'rereg') & (flows['ues'] == n) & flows['accepted']]
        for p in Q4_PROFILES:
            v = np.sort(sel[sel['profile'] == p]['latency_ms'].to_numpy())
            if len(v):
                ax.step(np.append(v, 1e6), np.append(np.arange(1, len(v) + 1) / len(v), 1.0), where='post',
                        color=Q4_COLOR[p], ls=Q4_DASH[p])
        ax.set_title(f'N = {n}')
        ax.set_xlabel('註冊延遲（ms）')
        ax.set_xlim(0, max(float(np.percentile(sel['latency_ms'], 99.5)) * 1.15, 10))
        ax.yaxis.set_major_formatter(FuncFormatter(lambda v, _: f'{v:.0%}'))
    axes[0].set_ylabel('累積比例')
    _q4_head(fig, f'重新註冊延遲的累積分布（CDF；{Q4_EP_SHORT[Q4_EP]}；橫軸截在第 99.5 百分位）')
    _q4_save(fig, out, 'zh_latency_cdf_rereg')


def _q4_first(flows, out):
    import matplotlib.pyplot as plt
    f = flows[flows['first_of_run'] & flows['accepted']]
    fig, ax = plt.subplots(figsize=(7.2, 3.6))
    rng = np.random.default_rng(1)
    for i, p in enumerate(Q4_PROFILES):
        v = f[f['profile'] == p]['latency_ms'].to_numpy()
        if not len(v):
            continue
        ax.scatter(i + rng.uniform(-0.18, 0.18, len(v)), v, s=36, color=Q4_COLOR[p], marker=Q4_MARKER[p],
                   edgecolors=Q4_SURFACE, linewidths=1.2, zorder=3)
        ax.plot([i - 0.3, i + 0.3], [np.median(v)] * 2, color=Q4_INK, lw=1.6, zorder=4)
        ax.annotate(f'中位數 {np.median(v):.0f} ms', (i, v.max()), xytext=(0, 8), textcoords='offset points',
                    ha='center', va='bottom', fontsize=8.5, color=Q4_INK2)
    ax.set_xticks(range(len(Q4_PROFILES)), [Q4_SHORT[p] for p in Q4_PROFILES])
    ax.set_xlim(-0.6, len(Q4_PROFILES) - 0.4)
    ax.set_ylim(0, ax.get_ylim()[1] * 1.12)
    ax.set_ylabel('延遲（ms）')
    ax.grid(axis='x', visible=False)
    ax.set_title(f'核心網重建後第一次註冊的延遲（{Q4_EP_SHORT[Q4_EP]}；每點一個 run，涵蓋所有 N；橫線為中位數）')
    fig.tight_layout()
    _q4_save(fig, out, 'zh_first_registration')


def _q4_timeline(ev, runs, out, dur):
    import matplotlib.pyplot as plt
    bins = np.arange(0, dur + 10, 10)
    fig, axes = plt.subplots(1, len(Q4_PROFILES), figsize=(3.1 * len(Q4_PROFILES), 3.0), sharey=True)
    for ax, p in zip(axes, Q4_PROFILES):
        e = ev[(ev['profile'] == p) & (ev['t_rel_s'] >= 0)]
        nr = max(int((runs['profile'] == p).sum()), 1)
        h, _ = np.histogram(e['t_rel_s'], bins=bins)
        ax.bar(bins[:-1], h / nr, width=9.2, align='edge', color=Q4_COLOR[p], edgecolor=Q4_SURFACE, linewidth=0)
        ax.set_title(Q4_SHORT[p], fontsize=9.5)
        ax.set_xlabel('距 T0 秒數')
        ax.grid(axis='x', visible=False)
    axes[0].set_ylabel('每個 run 的握手數')
    _q4_head(fig, '量測窗口內新建 SBI TLS 握手的時間分布（10 秒一格，各方案 run 平均；連線存活上限 60 秒）',
             legend=False, top=0.86)
    _q4_save(fig, out, 'zh_handshake_timeline')


def _q4_facts(lat, comp, first, flows, grp, rcomp, ev, runs):
    F = {'nmax': int(lat['ues'].max())}
    rr = lat[lat.kind == 'rereg']
    F['rr_p50'] = (rr['p50_ms'].min(), rr['p50_ms'].max())
    F['rr_p95'] = {p: (rr[rr.profile == p]['p95_ms'].min(), rr[rr.profile == p]['p95_ms'].max()) for p in Q4_PROFILES}
    for kind in ('rereg', 'initial'):
        c = comp[comp.kind == kind]
        F[kind + '_absmax'] = c.loc[c['diff_mean_ms'].abs().idxmax()]
        F[kind + '_excl'] = int(c['ci_excludes_zero_mean'].astype(str).str.lower().eq('true').sum())
        F[kind + '_n'] = len(c)
    ci = comp[comp.kind == 'initial']
    F['init_n1'] = {c: ci[(ci.ues == 1) & (ci.contrast == c)].iloc[0] for c in Q4_CONTRASTS
                    if not ci[(ci.ues == 1) & (ci.contrast == c)].empty}
    big = ci[ci.ues >= 30]
    F['init_qkd_ge30'] = ({c: (big[big.contrast == c]['diff_mean_ms'].min(), big[big.contrast == c]['diff_mean_ms'].max())
                           for c in ('QKD - Classical', 'PQC+QKD - Classical', 'PQC - Classical')}
                          if not big.empty else None)
    F['first'] = first.set_index('profile')
    fm_ = F['first']['p50_ms']
    q = [fm_[p] for p in ('qkd', 'pqc-qkd') if p in fm_]
    F['first_extra'] = (min(q) - fm_['classical'], max(q) - fm_['classical']) if q and 'classical' in fm_ else None
    F['dur'] = float(runs['duration_s'].iloc[0])
    F['ns'] = sorted(int(x) for x in lat['ues'].unique())
    F['reps'] = int(runs['rep'].max())
    F['cdf_ns'] = [x for x in (1, 50, 100) if x in F['ns']]
    cdf, cnt = {}, {}
    # threshold for the 'share at or below' sentence: pooled re-registration median rounded up to 10 ms
    allr = flows[(flows.kind == 'rereg') & flows.accepted]['latency_ms']
    F['cdf_thr'] = int(10 * np.ceil(allr.median() / 10)) if len(allr) else 20
    for nn in F['cdf_ns']:
        for p in Q4_PROFILES:
            v = flows[(flows.kind == 'rereg') & (flows.ues == nn) & (flows.profile == p) & flows.accepted]['latency_ms']
            if len(v):
                cdf[(nn, p)] = ((v <= F['cdf_thr']).mean(), (v <= F['cdf_thr'] + 10).mean())
                cnt[(nn, p)] = len(v)
    F['cdf'] = cdf
    F['cdf_cnt_min'] = {nn: min(v for (m, _), v in cnt.items() if m == nn) for nn in F['cdf_ns']}
    if 'sbi_rate_mbit_s_mean' in grp:
        g = grp.set_index(['ues', 'profile'])
        n = F['nmax']
        F['sbi_nmax'] = {p: g.loc[(n, p), 'sbi_rate_mbit_s_mean'] for p in Q4_PROFILES}
        F['kib_nmax'] = {p: g.loc[(n, p), 'sbi_kib_per_registration_mean'] for p in Q4_PROFILES}
        F['kib_n1'] = {p: g.loc[(1, p), 'sbi_kib_per_registration_mean'] for p in Q4_PROFILES}
        F['slope'] = {p: np.polyfit(grp[grp.profile == p]['ues'], grp[grp.profile == p]['sbi_rate_mbit_s_mean'], 1)[0]
                      for p in Q4_PROFILES}
        rs = rcomp[rcomp.metric == 'sbi_rate_mbit_s']
        F['sbi_diff'] = {c: (rs[rs.contrast == c]['diff'].min() * 1000, rs[rs.contrast == c]['diff'].max() * 1000)
                         for c in Q4_CONTRASTS}
        F['hs'] = {p: (grp[grp.profile == p]['tls_hs_mean'].min(), grp[grp.profile == p]['tls_hs_mean'].max())
                   for p in Q4_PROFILES}
        F['cpu9_nmax'] = {p: g.loc[(n, p), 'cpu_core9_sum_mean'] for p in Q4_PROFILES}
        F['qkdn'] = {p: (grp[grp.profile == p]['cpu_qkdn_sum_mean'].min(), grp[grp.profile == p]['cpu_qkdn_sum_mean'].max())
                     for p in Q4_PROFILES}
        F['host_max'] = grp['cpu_host_mean'].max()
        rc = rcomp[rcomp.metric == 'cpu_core9_sum']
        F['cpu_diff'] = {c: (rc[rc.contrast == c]['diff'].min(), rc[rc.contrast == c]['diff'].max()) for c in Q4_CONTRASTS}
        F['km'] = {p: (grp[grp.profile == p]['km_kib_s_mean'].min(), grp[grp.profile == p]['km_kib_s_mean'].max())
                   for p in ('qkd', 'pqc-qkd')}
        F['km_key'] = {p: grp[grp.profile == p]['km_bytes_per_key_mean'].mean() for p in ('qkd', 'pqc-qkd')}
        # extra bytes per handshake ≈ mean rate difference × window / mean handshakes per run (an estimate)
        hs_all = grp['tls_hs_mean'].mean()
        F['hs_bytes'] = {c: rs[rs.contrast == c]['diff'].mean() * 1e6 / 8 * F['dur'] / hs_all
                         for c in ('PQC - Classical', 'QKD - Classical', 'PQC+QKD - Classical')} if hs_all > 0 else {}
    if not ev.empty:
        e = ev[ev['t_rel_s'] >= 0]
        h, b = np.histogram(e['t_rel_s'], bins=np.arange(0, float(runs['duration_s'].iloc[0]) + 10, 10))
        top = sorted(np.argsort(h)[-5:])
        F['hs_peaks'] = [int(b[i]) for i in top]
        F['hs_share_peaks'] = h[top].sum() / max(h.sum(), 1)
    return F


def write_qkd4_zh(out, font_file=None):
    """Chinese thesis figures + captions from an aggregate_qkd4.py output directory."""
    from pathlib import Path
    import matplotlib
    matplotlib.use('Agg')
    global Q4_EP
    out = Path(out)
    T = out / 'tables'
    try:
        Q4_EP = json.loads((out / 'inputs.json').read_text()).get('endpoint') or 'accept'
    except (OSError, ValueError):
        Q4_EP = 'accept'
    lat = pd.read_csv(T / 'latency_by_group.csv')
    comp = pd.read_csv(T / 'latency_contrasts.csv')
    first = pd.read_csv(T / 'first_registration.csv')
    flows = pd.read_csv(T / 'flows_all.csv')
    runs = pd.read_csv(T / 'runs.csv')
    grp = pd.read_csv(T / 'run_metrics_by_group.csv')
    rcomp = pd.read_csv(T / 'run_metrics_contrasts.csv')
    ev = pd.read_csv(T / 'handshake_events.csv') if (T / 'handshake_events.csv').stat().st_size > 1 else pd.DataFrame()
    for col in ('accepted', 'first_of_run'):
        flows[col] = flows[col].astype(str).str.lower().eq('true')
    fam = q4_font(font_file)
    q4_style(fam)
    FZ = out / 'figures-zh'
    FZ.mkdir(parents=True, exist_ok=True)
    made = []
    for kind, nm in (('rereg', '重新註冊'), ('initial', '首次接入')):
        d = lat[lat.kind == kind]
        _q4_lines(d, ['p50_ms', 'p95_ms', 'p99_ms'], ['中位數（p50）', 'p95', 'p99'], '延遲（ms）',
                  f'zh_latency_vs_ues_{kind}', FZ,
                  f'{nm}延遲 vs. UE 數（{Q4_EP_ZH[Q4_EP]}，UE 時鐘；p50 色帶 = 95% cluster bootstrap 信賴區間）',
                  band={'p50_ms': ('p50_ci_lo', 'p50_ci_hi')})
        _q4_diff(comp[comp.kind == kind], 'diff_mean_ms', 'diff_mean_ci_lo', 'diff_mean_ci_hi', '平均延遲差（ms）',
                 f'zh_latency_diff_{kind}', FZ,
                 f'{nm}（{Q4_EP_SHORT[Q4_EP]}）：平均延遲差與 95% cluster bootstrap 信賴區間'
                 + ('（縱軸以 N ≥ 10 為範圍；N = 1 超出範圍者以箭頭標示數值）' if kind == 'initial' else ''),
                 clip_n=10 if kind == 'initial' else None)
        made += [f'zh_latency_vs_ues_{kind}', f'zh_latency_diff_{kind}']
    _q4_cdf(flows, FZ, [1, 50, 100])
    _q4_first(flows, FZ)
    made += ['zh_latency_cdf_rereg', 'zh_first_registration']
    has_vma = 'sbi_rate_mbit_s_mean' in grp and grp['sbi_rate_mbit_s_mean'].notna().any()
    if has_vma:
        _q4_lines(grp, ['sbi_rate_mbit_s_mean', 'sbi_kib_per_registration_mean'],
                  ['SBI 資料速率（Mbit/s）', '每次註冊的 SBI 流量（KiB）'], '', 'zh_sbi_vs_ues', FZ,
                  'NF 之間的 SBI 流量（IP bytes，含 header、ACK、TLS；3 個 run 平均，色帶 = 最小–最大）',
                  band={'sbi_rate_mbit_s_mean': ('sbi_rate_mbit_s_min', 'sbi_rate_mbit_s_max')})
        _q4_diff(rcomp[rcomp.metric == 'sbi_rate_mbit_s'], 'diff', 'diff_ci_lo', 'diff_ci_hi', '差值（kbit/s）',
                 'zh_sbi_rate_diff', FZ, 'SBI 資料速率差（run 平均，95% Welch 信賴區間，3 vs. 3 個 run）', scale=1000)
        _q4_lines(grp, ['cpu_core9_sum_mean', 'cpu_qkdn_sum_mean', 'cpu_host_mean'],
                  ['9 個 SBI NF 合計（% 單核）', 'QKDN manager + 9 KME（% 單核）', 'VM1 整機（% 全部核心）'],
                  'CPU（%）', 'zh_cpu_vs_ues', FZ, 'VM1 CPU 使用率 vs. UE 數（窗口平均，3 個 run 平均）')
        _q4_diff(rcomp[rcomp.metric == 'cpu_core9_sum'], 'diff', 'diff_ci_lo', 'diff_ci_hi', '差值（% 單核）',
                 'zh_cpu_diff', FZ, '9 個 SBI NF 的 CPU 差（run 平均，95% Welch 信賴區間）')
        _q4_lines(grp, ['tls_hs_mean', 'km_kib_s_mean'], ['每個 run 的新 TLS 握手數', 'NF ↔ KME 流量（KiB/s）'],
                  '', 'zh_handshakes_km_vs_ues', FZ, '量測窗口內的 TLS 握手數與 QKD 金鑰管理流量（3 個 run 平均）')
        made += ['zh_sbi_vs_ues', 'zh_sbi_rate_diff', 'zh_cpu_vs_ues', 'zh_cpu_diff', 'zh_handshakes_km_vs_ues']
        if not ev.empty:
            _q4_timeline(ev, runs, FZ, float(runs['duration_s'].iloc[0]))
            made.append('zh_handshake_timeline')
    F = _q4_facts(lat, comp, first, flows, grp if has_vma else pd.DataFrame(), rcomp, ev if has_vma else pd.DataFrame(),
                  runs)
    _q4_write_captions(out, F, made, runs)
    return made


def _q4_write_captions(out, F, made, runs):
    n = F['nmax']
    S = []
    k = 0

    def sec(fn, title, what, read, data, caveat):
        nonlocal k
        if fn not in made:
            return
        k += 1
        S.extend([f'## 圖 {k}　{title}', '', f'檔案：`figures-zh/{fn}.png`、`.svg`、`.pdf`', '',
                  f'**圖中內容**：{what}', '', f'**閱讀方式**：{read}', '', f'**資料結果**：{data}', '',
                  f'**注意**：{caveat}', ''])

    rr_ab = F['rereg_absmax']
    dur, R = F['dur'], F['reps']
    ns_txt = '、'.join(str(x) for x in F['ns'])
    sec('zh_latency_vs_ues_rereg', '重新註冊延遲 vs. UE 數',
        f'每個 UE 每 10 秒執行一次 deregister 後重新註冊，量 {Q4_EP_ZH[Q4_EP]} 的時間'
        + ('（包含註冊後的 PDU Session 建立）' if Q4_EP == 'pdu' else '（不含 PDU Session 建立）') + '；'
        f'三格依序為 p50、p95、p99，每點合併 {R} 個 run 的所有註冊。',
        '四條線的線型與標記都不同，線尾另有文字標籤；p50 的淺色帶是 95% cluster bootstrap 信賴區間（先抽 run 再抽註冊）。',
        f'四種方案的 p50 都落在 {F["rr_p50"][0]:.0f}–{F["rr_p50"][1]:.0f} ms；p95 範圍：'
        + '、'.join(f'{Q4_SHORT[p]} {a:.1f}–{b:.1f} ms' for p, (a, b) in F['rr_p95'].items()) + '。',
        '延遲解析度為 1 ms（UERANSIM log 時間戳）；重新註冊大多重用已建立的 SBI 連線，量到的是連線重用情境。')
    sec('zh_latency_diff_rereg', '重新註冊：平均延遲差',
        '四個事先宣告的比較（PQC − Classical、QKD − Classical、PQC+QKD − Classical、PQC+QKD − PQC），每個 N 一個點，誤差棒為 95% 信賴區間。',
        '誤差棒跨過 0 表示在這個資料量下分不出差異；點在 0 以上表示前者較慢。',
        f'最大的絕對差為 {rr_ab["diff_mean_ms"]:+.1f} ms（{_zh_contrast(rr_ab["contrast"])}，N = {int(rr_ab["ues"])}）；'
        f'{F["rereg_n"]} 組比較中有 {F["rereg_excl"]} 組的信賴區間不含 0。',
        f'沒有做多重比較校正，應視為帶區間的估計值而非顯著性檢定；每組只有 {R} 個 run。')
    n1 = F['init_n1']
    q30 = F['init_qkd_ge30']
    sec('zh_latency_vs_ues_initial', '首次接入延遲 vs. UE 數',
        '每個 UE 在 run 內的第一次註冊；三格依序為 p50、p95、p99。',
        '同圖 1。每個 run 的第一次註冊發生在核心網剛重建、所有 SBI 連線都要新建的時候（見「核心網重建後第一次註冊」圖），'
        '它會落在首次接入分布的尾端，N 越小影響越大。',
        'N = 1 時首次接入只有每個 run 那一次，所以 p50 直接反映冷啟動；N 增加後 p50 由已建立連線的註冊決定，'
        'QKD 類方案的冷啟動只留在 p95／p99。',
        f'N = 1 每組只有 {R} 次首次接入（{R} 個 run），數值變動大。')
    if n1:
        d1 = '、'.join(f'{_zh_contrast(c)} {r["diff_mean_ms"]:+.1f} ms' for c, r in n1.items())
        d30 = ('；N ≥ 30 時 ' + '、'.join(f'{_zh_contrast(c)} {lo:+.1f} 至 {hi:+.1f} ms' for c, (lo, hi) in q30.items())
               if q30 else '')
        sec('zh_latency_diff_initial', '首次接入：平均延遲差',
            '同上一張差值圖，對象為首次接入。',
            '縱軸以 N ≥ 10 的點為範圍；N = 1 的差值超出範圍時，以箭頭和文字標出平均值與信賴區間。',
            f'N = 1 時 {d1}{d30}。',
            '推論（未逐 hop 驗證）：QKD 類方案每條新 SBI 連線都要先向 KME 取得 QKD 金鑰（ETSI GS QKD 014），成本集中在新建連線。')
    cdf = F['cdf']
    if F['cdf_ns']:
        sec('zh_latency_cdf_rereg', '重新註冊延遲的累積分布（CDF）',
            f'N = {"、".join(str(x) for x in F["cdf_ns"])} 下，重新註冊延遲的累積比例。',
            '曲線越靠左越快；曲線重疊表示分布幾乎相同。橫軸截在第 99.5 百分位，最長的尾端不在圖內。',
            '；'.join(f'N = {nn}：≤ {F["cdf_thr"]} ms 的比例 ' + '、'.join(f'{Q4_SHORT[p]} {cdf[(nn, p)][0]:.0%}' for p in Q4_PROFILES
                                                              if (nn, p) in cdf) for nn in F['cdf_ns']) + '。',
            f'N = {F["cdf_ns"][0]} 每方案只有 {F["cdf_cnt_min"][F["cdf_ns"][0]]} 次重新註冊，曲線呈階梯狀。')
    fr = F['first']
    ex = F['first_extra']
    sec('zh_first_registration', '核心網重建後第一次註冊的延遲',
        '每個 run 開始前 gate 都會重建核心網；圖中每點是一個 run 的第一次註冊（所有 N 合併，每方案 '
        + '、'.join(f'{Q4_SHORT[p]} {int(fr.loc[p, "runs"])}' for p in Q4_PROFILES if p in fr.index) + ' 個 run），橫線為中位數。',
        '這是「所有 SBI 連線都要新建」的最壞情況。',
        '中位數：' + '、'.join(f'{Q4_SHORT[p]} {fr.loc[p, "p50_ms"]:.0f} ms' for p in Q4_PROFILES if p in fr.index)
        + (f'；QKD 類方案的中位數比 Classical 多 {ex[0]:.0f}–{ex[1]:.0f} ms。' if ex else '。'),
        '推論：多出的時間來自新連線等待 KME 回傳第一把 QKD 金鑰；實際部署時 NF 啟動後即可預取，影響只在冷啟動。')
    if 'sbi_nmax' in F:
        sec('zh_sbi_vs_ues', 'SBI 流量 vs. UE 數',
            '左：9 個 SBI NF 之間的資料速率；右：除以註冊次數後的每次註冊流量。',
            '左圖的線幾乎平行，差距就是各方案固定的握手流量差；右圖在 N 小時差距大，因為握手流量被較少的註冊分攤。',
            f'速率隨 N 線性成長（Classical 斜率約 {F["slope"]["classical"] * 1000:.2f} kbit/s／UE）；N = {n} 時 '
            + '、'.join(f'{Q4_SHORT[p]} {F["sbi_nmax"][p]:.3f}' for p in Q4_PROFILES) + ' Mbit/s。'
            '每次註冊的流量在 N = 1 時 ' + '、'.join(f'{Q4_SHORT[p]} {F["kib_n1"][p]:.1f}' for p in Q4_PROFILES)
            + f' KiB，N = {n} 時 ' + '、'.join(f'{Q4_SHORT[p]} {F["kib_nmax"][p]:.1f}' for p in Q4_PROFILES) + ' KiB。',
            'SBI bytes 含 IP／TCP header、ACK、TLS 握手與重傳，每個封包只在來源 NF 計一次；NF ↔ KME 流量不計入。')
        sd = F['sbi_diff']
        hb = F.get('hs_bytes', {})
        hb_txt = ('、'.join(f'{_zh_contrast(c)} 約 {v / 1000:+.1f} KB' for c, v in hb.items()) if hb else '')
        sec('zh_sbi_rate_diff', 'SBI 資料速率差',
            f'四個比較的 run 平均速率差（kbit/s），誤差棒為 95% Welch 信賴區間（{R} vs. {R} 個 run）。',
            '差值若不隨 N 變化，表示來源是固定次數的握手而不是每次註冊的訊息。',
            '；'.join(f'{_zh_contrast(c)} {a:+.1f} 至 {b:+.1f} kbit/s' for c, (a, b) in sd.items()) + '。'
            + (f'以每個 run 的平均握手數換算，每次握手的流量差：{hb_txt}。' if hb_txt else ''),
            '每次握手的流量差是由速率差除以握手數推估（PQC 的差異預期來自 ML-DSA-65 憑證鏈與 ML-KEM key share），尚未用 pcap 逐連線驗證。')
        sec('zh_cpu_vs_ues', 'VM1 CPU 使用率 vs. UE 數',
            '左：9 個 SBI NF CPU 合計（% 單核）；中：QKDN 模擬器（manager + 9 KME，% 單核）；右：VM1 整機（% 全部核心）。',
            '三格單位不同，不能互相比數值；看的是隨 N 的走勢與方案間是否分開。',
            f'N = {n} 時 9 個 NF 合計 ' + '、'.join(f'{Q4_SHORT[p]} {F["cpu9_nmax"][p]:.1f}%' for p in Q4_PROFILES)
            + '；QKDN ' + '、'.join(f'{Q4_SHORT[p]} {a:.0f}–{b:.0f}%' for p, (a, b) in F['qkdn'].items())
            + f'；整機最高 {F["host_max"]:.1f}%。',
            'QKDN 在四種方案下都持續運作（模擬 BB84 產生金鑰）；本實驗以 cpuset 把它與 NF 隔離。CPU 每秒取樣一次，看不到短暫尖峰。')
        cd = F['cpu_diff']
        sec('zh_cpu_diff', '9 個 SBI NF 的 CPU 差',
            '四個比較的 run 平均 CPU 差（% 單核），誤差棒為 95% Welch 信賴區間。',
            '誤差棒跨過 0 表示分不出差異。',
            '；'.join(f'{_zh_contrast(c)} {a:+.2f} 至 {b:+.2f}' for c, (a, b) in cd.items()) + ' 個百分點。',
            f'每組只有 {R} 個 run，信賴區間主要反映 run 之間的差異。')
        kk = F['km_key']
        sec('zh_handshakes_km_vs_ues', 'TLS 握手數與 QKD 金鑰管理流量',
            f'左：每個 run {dur:.0f} 秒窗口內新建的 SBI TLS 握手數；右：NF ↔ KME 的流量（只有 QKD 類方案非零）。',
            '兩者若不隨 N 增加，表示握手數由 NF 之間的連線池決定（連線存活上限 60 秒），而不是由 UE 數決定。',
            '握手數：' + '、'.join(f'{Q4_SHORT[p]} {a:.0f}–{b:.0f}' for p, (a, b) in F['hs'].items())
            + '；KM 流量：' + '、'.join(f'{Q4_SHORT[p]} {a:.1f}–{b:.1f} KiB/s' for p, (a, b) in F['km'].items())
            + '；平均每把金鑰 ' + '、'.join(f'{Q4_SHORT[p]} {v / 1024:.1f} KiB' for p, v in kk.items()) + '。',
            '每把金鑰的 KM 流量遠大於 256-bit 金鑰本身，推論主要是每次 ETSI 014 呼叫的 mTLS 連線與憑證交換開銷，未用 pcap 拆解驗證。')
    if 'hs_peaks' in F:
        sec('zh_handshake_timeline', 'TLS 握手的時間分布',
            f'{dur:.0f} 秒窗口切成 10 秒一格，每格為該方案各 run 平均的新握手數。',
            '連線存活上限為 60 秒：同一批建立的連線會在同一時間到期並重建，所以握手集中在約每 60 秒一次的尖峰。',
            f'握手最多的 {len(F["hs_peaks"])} 格起點為 {", ".join(str(x) for x in F["hs_peaks"])} 秒，合計佔全部握手的 {F["hs_share_peaks"]:.0%}。',
            '碰到重建尖峰的註冊需要付一次新握手（QKD 類方案還要用一把預取的金鑰），這是重新註冊延遲尾端（p99）的來源之一。')
    head = ['# 四種方案論文圖表說明（中文版）', '',
            f'產生時間 {dt.datetime.now(dt.timezone.utc):%Y-%m-%d %H:%M UTC}，由 `scripts/analysis/report_zh.py --qkd4` '
            '從 `aggregate_qkd4.py` 的 `tables/` 產生；文中數字都在執行時從表格計算，重跑分析即同步更新。', '',
            f'- 延遲定義：{Q4_EP_ZH[Q4_EP]}（UE log，UE 時鐘，1 ms 解析度）。',
            f'- 計入的正式 run：{len(runs)} 個（' + '、'.join(f'{Q4_SHORT[p]} {(runs.profile == p).sum()}' for p in Q4_PROFILES)
            + f'），N = {ns_txt}，每組 {R} 個 run，每個 run {dur:.0f} 秒。',
            '- **共同規則**：藍色實線圓點 = Classical、橘色虛線方塊 = PQC、綠色點線三角 = QKD、黃色點劃線菱形 = PQC+QKD；'
            '線尾另有文字標籤，黑白列印或色覺差異時仍可分辨。',
            '- 每張圖有 PNG（簡報、Word）、SVG 與 PDF（LaTeX `\\includegraphics`，向量、可無損縮放）；中文字型為 Noto Sans CJK TC。',
            '', '| 圖 | 檔名 | 主題 |', '|---:|---|---|']
    for s in S:
        if s.startswith('## 圖 '):
            no, name = s[3:].split('　', 1)
            fn = S[S.index(s) + 2].split('`')[1].replace('figures-zh/', '').replace('.png', '')
            head.append(f'| {no.replace("圖 ", "")} | `{fn}` | {name} |')
    head.append('')
    (out / 'FIGURES-qkd4.zh-TW.md').write_text('\n'.join(head + S) + '\n')


if __name__ == '__main__':
    import argparse
    import sys
    ap = argparse.ArgumentParser(description='Traditional-Chinese thesis figures for aggregate_qkd4.py output')
    ap.add_argument('--qkd4', required=True, help='aggregate_qkd4.py --out directory (reads OUT/tables)')
    ap.add_argument('--font', default=None, help='font file with Traditional-Chinese glyphs (default: Noto Sans CJK TC)')
    a = ap.parse_args()
    made = write_qkd4_zh(a.qkd4, a.font)
    print(f'{len(made)} figures -> {a.qkd4}/figures-zh/, captions -> {a.qkd4}/FIGURES-qkd4.zh-TW.md')
    sys.exit(0)
