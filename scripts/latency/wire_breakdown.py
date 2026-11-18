#!/usr/bin/env python3
"""Offline auxiliary breakdown (NOT the primary metric).

For each registration attempt in registrations.csv/attempts.csv, pair the UE
log `Sending Initial Registration` with the NGAP InitialUEMessage seen on the
VM B wire (ngap-gtpu.pcap), FIFO in time order: one gNB, one SCTP association,
so InitialUEMessages leave in the order the gNB received the requests.
Counts must match or the pairing is reported as unreliable.

Output: <run>/wire-breakdown.csv and printed stats.
  ue_to_wire_ms   UE request (UE log, ms) -> InitialUEMessage frame on ens33
  wire_to_accept_ms  InitialUEMessage on wire -> UE log Registration accept
The second interval includes VM A processing, SBI/TLS, network and UE/gNB
processing; it is NOT pure core time.

usage: python3 scripts/latency/wire_breakdown.py <run_dir>
"""
import csv
import datetime as dt
import json
import subprocess
import sys
from pathlib import Path

INITIAL_UE_MESSAGE = '15'


def iso(s):
    return dt.datetime.fromisoformat(s).timestamp()


def wire_initial_ue(pcap: Path):
    out = subprocess.run(['tshark', '-r', str(pcap), '-Y', 'ngap', '-T', 'fields',
                          '-e', 'frame.time_epoch', '-e', 'ngap.procedureCode',
                          '-E', 'occurrence=a', '-E', 'aggregator=,'],
                         capture_output=True, text=True, check=True).stdout
    times = []
    for line in out.splitlines():
        parts = line.split('\t')
        t = float(parts[0])
        codes = parts[1].split(',') if len(parts) > 1 else []
        # one frame may bundle several NGAP chunks
        times += [t] * sum(1 for c in codes if c == INITIAL_UE_MESSAGE)
    return times


def pct(v, p):
    if not v:
        return None
    v = sorted(v)
    k = (len(v) - 1) * p / 100
    lo, hi = int(k), min(int(k) + 1, len(v) - 1)
    return v[lo] + (v[hi] - v[lo]) * (k - lo)


def main(run: Path):
    flows = {r['flow_id']: r for r in csv.DictReader(open(run / 'registrations.csv'))}
    reqs = []
    for a in csv.DictReader(open(run / 'attempts.csv')):
        reqs.append((iso(a['request_utc']), a['flow_id'], int(a['attempt_no'])))
    reqs.sort()
    wire = sorted(wire_initial_ue(run / 'ngap-gtpu.pcap'))
    ok = len(wire) == len(reqs)
    rows = []
    for (t_req, fid, att), t_w in zip(reqs, wire):
        f = flows[fid]
        acc = iso(f['accept_utc']) if f['accept_utc'] and att == int(f['attempts']) else None
        rows.append({'flow_id': fid, 'ue': f['ue'], 'kind': f['kind'], 'attempt_no': att,
                     'ue_request_utc': dt.datetime.fromtimestamp(t_req, dt.timezone.utc).isoformat(),
                     'wire_initial_ue_utc': dt.datetime.fromtimestamp(t_w, dt.timezone.utc).isoformat(),
                     'ue_to_wire_ms': round((t_w - t_req) * 1000, 3),
                     'wire_to_accept_ms': round((acc - t_w) * 1000, 3) if acc else '',
                     'latency_ms': f['latency_ms']})
    with open(run / 'wire-breakdown.csv', 'w', newline='') as fh:
        w = csv.DictWriter(fh, fieldnames=list(rows[0]) if rows else ['flow_id'])
        w.writeheader()
        w.writerows(rows)
    res = {'pairing': 'FIFO by time', 'ue_requests': len(reqs), 'wire_initial_ue': len(wire),
           'counts_match': ok, 'note': 'auxiliary; wire_to_accept is not pure core time'}
    for kind in ('initial', 'rereg'):
        u = [r['ue_to_wire_ms'] for r in rows if r['kind'] == kind]
        a = [r['wire_to_accept_ms'] for r in rows if r['kind'] == kind and r['wire_to_accept_ms'] != '']
        neg = sum(1 for x in u if x < -1.0)
        res[kind] = {'n': len(u),
                     'ue_to_wire_ms': {p: (round(pct(u, p), 1) if u else None) for p in (5, 50, 95, 99)},
                     'share_ue_to_wire_lt_5ms': round(sum(x < 5 for x in u) / len(u), 3) if u else None,
                     'wire_to_accept_ms': {p: (round(pct(a, p), 1) if a else None) for p in (5, 50, 95)},
                     'negative_pairs_lt_-1ms': neg}
    (run / 'wire-breakdown.json').write_text(json.dumps(res, indent=2))
    print(json.dumps(res, indent=2))


if __name__ == '__main__':
    main(Path(sys.argv[1]))
