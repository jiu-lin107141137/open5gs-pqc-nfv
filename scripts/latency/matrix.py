"""Experiment matrix: fixed, pre-written order of runs, executed with the
VM A gate around every run.  Stops on the first problem; never reorders,
retries or skips silently.

A run counts as a finished repeat only if status.json == COMPLETED **and**
vma.json has vma_ok == true (prepare + post-check accepted).
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
from pathlib import Path

from .runtime import utc_iso
from .vma import PROFILES, GateError, VmaGate, gate_minor, post_check_flags

PROFILE_PAIR = ('classical', 'pqc')
# Williams Latin square for 4 profiles: each profile once per position and each
# ordered pair adjacent exactly once over the 4 rows (carry-over balanced).
WILLIAMS4 = ((0, 1, 3, 2), (1, 2, 0, 3), (2, 3, 1, 0), (3, 0, 2, 1))


def make_plan(ues_list, repeats, duration, interval, gnb_variant, mode,
              profiles=PROFILE_PAIR, conn_max_age_s=None, resource_policy=None) -> dict:
    """Two profiles: per N, rep r runs both, order alternating C,P / P,C / C,P ...
    (ABBA-style) to spread time drift over both groups.  Four profiles: each
    (N, rep) block runs all four in the next row of a Williams Latin square,
    the row counter running on across N, so position and carry-over effects
    are spread evenly over the whole matrix."""
    profiles = tuple(profiles)
    if any(p not in PROFILES for p in profiles) or len(set(profiles)) != len(profiles):
        raise ValueError(f'bad profiles {profiles}')
    if len(profiles) not in (2, 4):
        raise ValueError('a plan has 2 or 4 profiles')
    entries = []
    block = 0
    for n in ues_list:
        for r in range(1, repeats + 1):
            if len(profiles) == 2:
                order = profiles if r % 2 == 1 else profiles[::-1]
            else:
                order = [profiles[i] for i in WILLIAMS4[block % 4]]
            block += 1
            for prof in order:
                entries.append({'idx': len(entries) + 1, 'profile': prof, 'ues': n, 'rep': r})
    if len(profiles) == 2:
        rule = f'per N: rep odd = {profiles[0]},{profiles[1]}; rep even = {profiles[1]},{profiles[0]}'
    else:
        rule = ('per (N, rep) block: Williams Latin square row (block index mod 4) over '
                + ','.join(profiles) + '; rows ' + ' / '.join(''.join('ABCD'[i] for i in w) for w in WILLIAMS4))
    body = {'version': 1, 'created_utc': utc_iso(dt.datetime.now(dt.timezone.utc).timestamp()),
            'mode': mode, 'gnb_variant': gnb_variant, 'duration_s': duration,
            'interval_s': interval, 'ues_list': list(ues_list), 'repeats': repeats,
            'order_rule': rule, 'entries': entries}
    if profiles != PROFILE_PAIR or conn_max_age_s is not None:
        body['version'] = 2
        body['profiles'] = list(profiles)
        body['conn_max_age_s'] = conn_max_age_s
    if resource_policy is not None:
        # gate >= 1.3: CPU isolation and QKDN readiness checked at every prepare
        body['version'] = 3
        body['resource_policy'] = dict(resource_policy)
    body['sha256'] = plan_hash(body)
    return body


def plan_hash(plan: dict) -> str:
    core = {k: v for k, v in plan.items() if k not in ('sha256', 'created_utc')}
    return hashlib.sha256(json.dumps(core, sort_keys=True).encode()).hexdigest()


def load_plan(path: Path) -> dict:
    plan = json.loads(path.read_text())
    if plan.get('sha256') != plan_hash(plan):
        raise ValueError('plan file was modified after creation (sha256 mismatch)')
    return plan


def run_done(run_dir: Path, plan_sha256: str | None = None) -> bool:
    """plan_sha256 given: only a run made by that plan counts (an older plan's run in
    the same <profile>/<N>/<rep> directory, e.g. a gate 1.1 trial, is not reused)."""
    try:
        st = json.loads((run_dir / 'status.json').read_text())
        v = json.loads((run_dir / 'vma.json').read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return False
    if plan_sha256 is not None and v.get('plan_sha256') != plan_sha256:
        return False
    return st.get('status') == 'COMPLETED' and v.get('vma_ok') is True


def run_matrix(plan: dict, gate: VmaGate, rep_dir_fn, run_fn, preflight_fn, log=print,
               max_runs: int | None = None) -> dict:
    """rep_dir_fn(entry)->Path; preflight_fn(entry)->list[str];
    run_fn(entry, run_id, prepare_json)->dict(status, run_dir, t0_utc, end_utc, pdu_ok_count)."""
    done_now = 0
    results = []
    for e in plan['entries']:
        d = rep_dir_fn(e)
        if any(run_done(p, plan['sha256']) for p in d.glob('*') if p.is_dir()):
            log(f'[{e["idx"]}] {e["profile"]} N={e["ues"]} rep{e["rep"]}: already done; skip')
            continue
        if max_runs is not None and done_now >= max_runs:
            log(f'max runs ({max_runs}) reached; stopping before entry {e["idx"]}')
            return {'stopped': 'max_runs', 'results': results}
        errs = preflight_fn(e)
        if errs:
            return {'stopped': 'preflight', 'entry': e, 'errors': errs, 'results': results}
        ts = dt.datetime.now().strftime('%Y%m%d-%H%M%S')
        run_id = f'{plan["mode"]}-{e["profile"]}-{plan["gnb_variant"]}-ue{e["ues"]:03d}-r{e["rep"]}-{ts}'
        log(f'[{e["idx"]}/{len(plan["entries"])}] {run_id}: status/prepare on VM A')
        try:
            st = gate.status()
        except (GateError, ValueError) as ex:
            return {'stopped': 'status', 'entry': e, 'run_id': run_id, 'error': str(ex),
                    'results': results}
        try:
            prep = gate.prepare(e['profile'], run_id, e['ues'],
                                gate_v12=gate_minor(st) >= (1, 2),
                                conn_max_age_s=plan.get('conn_max_age_s'),
                                resource_policy=plan.get('resource_policy'),
                                gate_v13=gate_minor(st) >= (1, 3))
        except (GateError, ValueError) as ex:
            # VM A may already have rebuilt the core / started monitoring for this run_id
            ab = None
            try:
                ab = gate.abort(run_id)
            except (GateError, ValueError) as ex2:
                ab = {'abort_error': str(ex2)}
            return {'stopped': 'prepare', 'entry': e, 'run_id': run_id, 'error': str(ex),
                    'abort': ab, 'results': results}
        log(f'  VM A ready {prep.get("ready_utc")} profile_verified={prep.get("profile_verified")}')
        res = run_fn(e, run_id, prep)
        run_dir = Path(res['run_dir'])
        vma = {'run_id': run_id, 'plan_sha256': plan['sha256'], 'plan_entry': e,
               'status_before': st, 'prepare': prep, 'run_status': res['status'],
               'post_check': None, 'vma_ok': False}
        done_now += 1
        if res['status'] != 'COMPLETED':
            try:
                vma['abort'] = gate.abort(run_id)
            except (GateError, ValueError) as ex:
                vma['abort_error'] = str(ex)
            (run_dir / 'vma.json').write_text(json.dumps(vma, indent=2))
            return {'stopped': 'run', 'entry': e, 'run_id': run_id, 'status': res['status'],
                    'results': results}
        try:
            vma['post_check'] = gate.post_check(run_id, res['t0_utc'], res['end_utc'],
                                                res['pdu_ok_count'])
            vma['vma_ok'] = True
            vma['flags'] = post_check_flags(st, vma['post_check'], e['profile'])
        except (GateError, ValueError) as ex:
            vma['post_check_error'] = str(ex)
            (run_dir / 'vma.json').write_text(json.dumps(vma, indent=2))
            return {'stopped': 'post-check', 'entry': e, 'run_id': run_id, 'error': str(ex),
                    'results': results}
        (run_dir / 'vma.json').write_text(json.dumps(vma, indent=2))
        results.append({'idx': e['idx'], 'run_id': run_id, 'status': 'COMPLETED', 'vma_ok': True,
                        'flags': vma['flags']})
        log(f'  done: COMPLETED + VM A post-check ok'
            + (f'; flags {vma["flags"]}' if vma['flags'] else '')
            + (f'; sbi {vma["post_check"].get("sbi_bytes_file")} drops '
               f'{vma["post_check"].get("capture_drops")}' if 'capture_drops' in vma['post_check'] else ''))
    return {'stopped': None, 'results': results}
