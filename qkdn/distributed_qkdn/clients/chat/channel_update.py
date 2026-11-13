"""Live AB channel changes with bounded chat traffic and restoration of policy."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import subprocess
import threading
import uuid

from .client import ChatParty
from .controller_restart import manager_status


class ChannelCheckError(ValueError):
    pass


def agreement(reports, controller, link, endpoints):
    desired=reports[controller]['desired_links'][link]
    if desired['pending'] or desired['blocked'] or desired['mode']!='running':
        raise ChannelCheckError('link agreement is pending, blocked or not running')
    if any(reports[node]['link_control'][link]!=desired for node in endpoints):
        raise ChannelCheckError('endpoint channel agreement differs from controller')
    return desired


def validate_round(result, phase, version, threshold):
    if result.get('configuration_version')!=version:
        raise ChannelCheckError('round used a different configuration version')
    if phase=='loss':
        detected,raw=result.get('detected_bits',0),result.get('raw_bits',0)
        if not raw or not .6<detected/raw<.9 or result.get('state')!='complete' or result.get('kma_state')!='available':
            raise ChannelCheckError('moderate-loss round did not show expected detection and usable key')
    elif phase=='noise':
        if result.get('state')!='aborted' or result.get('reason')!='qber' or result.get('estimated_qber',0)<=threshold:
            raise ChannelCheckError('high-noise round did not fail above the QBER threshold')
    elif (result.get('state')!='aborted' or result.get('reason')!='insufficient_sifted_bits'
          or result.get('detected_bits')!=0):
        raise ChannelCheckError('complete-loss round did not fail for insufficient detections')


def check_channel_update(bundle):
    root=Path(bundle).resolve()
    configs=[json.loads((root/name/'chat.json').read_text()) for name in ('alice','bob')]
    compose=Path(configs[0]['compose']).resolve()
    if Path(configs[1]['compose']).resolve()!=compose:
        raise ChannelCheckError('chat parties must use the same project')
    config=json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    if ({n['id'] for n in config['nodes']}!={'A','B','C'} or configs[0]['peer_sae']!='SAE-C'
            or configs[1]['peer_sae']!='SAE-A'):
        raise ChannelCheckError('requires the supplied A-B-C chat deployment')
    controller=config['controller']['id']
    link=next((l for l in config['links'] if l['id']=='AB'),None)
    if link is None: raise ChannelCheckError('AB link required')
    endpoints=(link['tx'],link['rx'])
    base=['docker','compose','-f',str(compose)]
    def docker(*args):
        try: result=subprocess.run(base+list(args),capture_output=True,text=True,timeout=60)
        except (OSError,subprocess.SubprocessError):
            raise ChannelCheckError('channel-check Docker operation timed out or failed') from None
        if result.returncode: raise ChannelCheckError('channel-check Docker operation rejected; inspect link agreement')
        return result.stdout
    def admin(*args): return docker('exec','-T','manager','bash','/bundle/admin.sh',*args)
    def status(): return manager_status(admin('status'))
    def configure(parameters):
        admin('control-link','--link-id','AB','--action','configure','--parameters',json.dumps(parameters))
        return agreement(status(),controller,'AB',endpoints)
    initial=agreement(status(),controller,'AB',endpoints)
    original=dict(initial['parameters'])
    if (original['raw_bits']<4096 or original['output_bits']>256
            or original['noise_probability']>.05 or original['loss_probability']>.1):
        raise ChannelCheckError('baseline must use at least 4096 raw bits, at most 256 output bits and a healthy channel')
    snapshot=root/('channel-check-original-'+uuid.uuid4().hex+'.json')
    with os.fdopen(os.open(snapshot,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600),'w') as stream:
        json.dump({'link':'AB','controller':controller,'record':initial},stream,indent=2)
        stream.flush(); os.fsync(stream.fileno())
    print('Saved original channel policy: '+str(snapshot),flush=True)
    lock=threading.Lock()
    stop=threading.Event()
    received=[set(),set()]
    expected=[set(),set()]
    duplicates=[]
    outcomes=[]
    def notify(index,text):
        with lock:
            if text not in expected[index] or text in received[index]: duplicates.append(True)
            received[index].add(text)
    parties=[ChatParty(root/name,lambda text,i=i:notify(i,text)) for i,name in enumerate(('alice','bob'))]
    def send(sender,label):
        text=label+':'+uuid.uuid4().hex
        with lock: expected[1-sender].add(text)
        try:
            parties[sender].send(text)
            success=True
        except (OSError,RuntimeError,ValueError): success=False
        with lock: outcomes.append((sender,text,success))
        return success
    def traffic():
        for index in range(50):
            if stop.is_set(): break
            send(index%2,'active-channel-change')
            if stop.wait(.05): break
    def no_ingestion(session):
        source="import sqlite3,sys; db=sqlite3.connect('file:/state/'+sys.argv[1]+'/km.sqlite3?mode=ro',uri=True); print(db.execute('SELECT COUNT(*) FROM keys WHERE id=?',(sys.argv[2],)).fetchone()[0])"
        for node in endpoints:
            count=docker('exec','-T','node-'+node.lower(),'/opt/python/bin/python3','-c',source,node,session)
            if int(count.strip())!=0: raise ChannelCheckError('aborted round contributed a KMA key record')
    changed=False
    try:
        for party in parties: party.start()
        if not send(0,'baseline'): raise ChannelCheckError('baseline chat delivery failed')
        with ThreadPoolExecutor(max_workers=1) as executor:
            future=executor.submit(traffic)
            previous_version=initial['version']
            try:
                for phase,patch in [('loss',{'loss_probability':.25,'noise_probability':0}),
                                    ('noise',{'loss_probability':0,'noise_probability':1}),
                                    ('complete_loss',{'loss_probability':1,'noise_probability':0})]:
                    changed=True
                    record=configure({**original,'noise_model':'bit_flip','qber_threshold':.11,**patch})
                    if record['version']<=previous_version: raise ChannelCheckError('configuration version did not advance')
                    previous_version=record['version']
                    result=json.loads(admin('run-link','--link-id','AB'))['result']
                    validate_round(result,phase,record['version'],record['parameters']['qber_threshold'])
                    if phase!='loss': no_ingestion(result['session'])
                    print('PASS: '+phase+' applied at both endpoints; versioned round outcome verified'+
                          ('; no KMA key ingested' if phase!='loss' else ''),flush=True)
            finally:
                stop.set()
                if changed:
                    current=status()[controller]['desired_links']['AB']
                    if current['pending'] or current['blocked']:
                        admin('control-link','--link-id','AB','--action','reconcile')
                    restored=configure(original)
                    if restored['parameters']!=original: raise ChannelCheckError('original channel settings were not restored')
                future.result(timeout=90)
        # The diagnostic is a new round, not a retry of any failed session.
        restored_rounds=[json.loads(admin('run-link','--link-id','AB'))['result'] for _ in range(3)]
        if not any(result.get('state')=='complete' and result.get('kma_state')=='available' for result in restored_rounds):
            raise ChannelCheckError('restored channel did not generate a usable key')
        if not send(0,'fresh-after-channel-restore') or not send(1,'fresh-reply-after-channel-restore'):
            raise ChannelCheckError('fresh chat failed after channel restoration')
        with lock:
            if duplicates or any(ok and text not in received[1-sender] for sender,text,ok in outcomes):
                raise ChannelCheckError('unexpected chat receipt or missing acknowledged message')
            acknowledged=sum(ok for _,_,ok in outcomes)
            observed=sum(text in received[1-sender] for sender,text,_ in outcomes)
        print(f'PASS: channel restored; generation and fresh bidirectional chat work; {acknowledged}/{len(outcomes)} acknowledged, {observed} observed; no failed message retried',flush=True)
    finally:
        stop.set()
        for party in reversed(parties): party.close()
