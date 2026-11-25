#!/usr/bin/python3 -I
"""Local administrator incident audit; preserves evidence, never recreates core."""
from pathlib import Path
import collections
import datetime
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess

ROOT=Path(__file__).resolve().parents[2]
BASE=Path('/var/log/vma-latency-gate')
RID='formal-classical-ctrl-on-ue060-r1-20261119-161355'

def main():
    if os.geteuid()!=0:raise SystemExit('Run with sudo')
    spec=importlib.util.spec_from_file_location('gate',ROOT/'scripts/vma_latency_gate.py')
    gate=importlib.util.module_from_spec(spec);spec.loader.exec_module(gate)
    out=BASE/'incident-tls-20261119-081355'
    out.mkdir(mode=0o755,exist_ok=True)
    # Never overwrite the original failed run or a previous preservation snapshot.
    preserved=out/'preserved'
    if not preserved.exists():
        preserved.mkdir(mode=0o700)
        shutil.copytree(BASE/RID,preserved/'failed-run')
        for src in [Path('/usr/local/libexec/vma-latency-gate-root'),
                    Path('/opt/vma-latency-gate/runtime/scripts/restart-classical-core.sh'),
                    Path('/opt/vma-latency-gate/manifest.json')]:
            shutil.copyfile(src,preserved/src.name)
        for src in Path('/opt/vma-latency-gate/runtime/validation-results').glob('*20261119-161*'):
            if src.is_dir():shutil.copytree(src,preserved/src.name)
    rows=[]
    for p in sorted(BASE.glob('formal-*')):
        prep=p/'prepare-response.json';post=p/'post-check-response.json';tls=p/'tls-evidence.txt'
        if not post.exists():continue
        a=json.loads(prep.read_text());b=json.loads(post.read_text());t=tls.read_text(errors='replace')
        profile=a['profile'];group='x25519' if profile=='classical' else 'x25519mlkem768'
        meta=json.loads((p/'monitor/metadata.json').read_text())
        actual=set(re.findall(r'Group=([^,\s]+)',(p/'monitor/tls-handshakes.log').read_text(),re.I))
        state=json.loads((Path('/var/lib/vma-latency-gate/runs')/(p.name+'.json')).read_text())
        rows.append({'run_id':p.name,'profile':profile,'created_utc':state['created_utc'],
            'tls_strict_verified':bool(gate.verify_tls(t,profile)),
            'cipher_expected':'Ciphersuite: TLS_AES_256_GCM_SHA384' in t,
            'tls_has_binary_application_data':any(ord(c)<32 and c not in '\n\r\t' for c in t),
            'observed_client_tls_groups':sorted(actual),'observed_groups_match':bool(actual) and {x.lower() for x in actual}=={group},
            'post_ok':b['ok'],'sessions_match':b['sessions']['match'],'counters_zero':b['counters_after']['zero'],
            'monitor_errors':meta['errors'],'container_ids':state['container_ids']})
    rows.sort(key=lambda x:x['created_utc'])
    changes=[]
    for before,after in zip(rows,rows[1:]):
        if before['profile']=='pqc' and after['profile']=='classical':
            changes.append({'previous_run':before['run_id'],'next_run':after['run_id'],
                'all_containers_recreated':all(before['container_ids'][n]!=after['container_ids'][n] for n in before['container_ids']),
                'tls_verified':after['tls_strict_verified'],'observed_client_groups':after['observed_client_tls_groups']})
    live=json.loads(subprocess.check_output(['docker','inspect',*gate.NAMES],text=True))
    prior=json.loads((Path('/var/lib/vma-latency-gate/runs')/'formal-pqc-ctrl-on-ue050-r3-20261119-160812.json').read_text())
    current=[{'name':x['Name'],'id':x['Id'],'running':x['State']['Running'],
              'profile':[v for v in x['Config'].get('Env',[]) if v.startswith('OGS_TLS_PROFILE=')],
              'tls_mounts':[m['Source'] for m in x['Mounts'] if m['Destination']=='/etc/open5gs/tls'],
              'recreated_since_previous':prior['container_ids'].get(x['Name'])!=x['Id']} for x in live]
    failed=(BASE/RID/'tls-evidence.txt').read_bytes()
    summary={'audited_utc':datetime.datetime.now(datetime.timezone.utc).isoformat(),
             'completed_runs':len(rows),'profile_counts':dict(collections.Counter(r['profile'] for r in rows)),
             'all_completed_tls_verified':all(r['tls_strict_verified'] and r['cipher_expected'] for r in rows),
             'all_observed_client_groups_match':all(r['observed_groups_match'] for r in rows),
             'all_post_checks_match_zero':all(r['post_ok'] and r['sessions_match'] and r['counters_zero'] for r in rows),
             'prior_pqc_to_classical_transitions':changes,'runs':rows,'current_containers':current,
             'failed_raw_sha256':hashlib.sha256(failed).hexdigest(),'failed_raw_repr':repr(failed),
             'failed_old_strict_verifier':bool(gate.verify_tls(failed.decode(errors='replace'),'classical')),
             'source_of_failure':'HTTP/2 binary application output prefixed the Verification: OK line in merged stdout/stderr'}
    (out/'audit.json').write_text(json.dumps(summary,indent=2)+'\n');(out/'audit.json').chmod(0o644)
    print(json.dumps({k:v for k,v in summary.items() if k not in ('runs','current_containers')},indent=2))
    print('CURRENT',json.dumps(current))
    print('PRESERVED_AT',out)

if __name__=='__main__':main()
