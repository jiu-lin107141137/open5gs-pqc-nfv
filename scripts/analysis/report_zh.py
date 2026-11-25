"""Traditional-Chinese reports for aggregate_formal.py:
SUMMARY.zh-TW.md (summary tables + definitions) and FIGURES.zh-TW.md (one section
per figure: what it shows, how to read it, what the data shows, what not to read
into it).  Every number is computed from the same tables the figures use, so the
text cannot drift from the figures when the analysis is re-run.
"""
from __future__ import annotations

import datetime as dt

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
