#!/usr/bin/env python3
"""ETSI 014 API checks through existing SAE PQC HTTPS clients; no keys printed."""
import base64
import hmac
import json
from pathlib import Path
import sys
import uuid

from test_docker_simulation import Runner, TestFailure
from test_docker_alternate_route import PLAN

CONSERVATION='''
import json,sqlite3,sys
node=sys.argv[1]; plan=json.loads(sys.argv[2])
db=sqlite3.connect('file:/state/'+node+'/km.sqlite3?mode=ro',uri=True)
pos=plan['nodes'].index(node)
checks=[]
for edge in (pos-1,pos):
 if not 0<=edge<len(plan['links']):continue
 ids=plan['ids'][edge]; consumed=0; tails=0
 for ident in ids:
  row=db.execute('SELECT state,material FROM keys WHERE id=?',(ident,)).fetchone()
  consumed+=int(bool(row) and row[0]=='consumed' and row[1] is None)
  tails+=db.execute("SELECT COALESCE(sum(bits),0) FROM keys WHERE json_extract(metadata,'$.parent')=? AND state='available'",(ident,)).fetchone()[0]
 needed=len(plan['outputs'])*plan.get('size',256)*(2 if edge==0 else 1)
 checks.append(consumed==len(ids) and tails==sum(plan['input_bits'][edge])-needed)
print(json.dumps({'conserved':all(checks)}))
'''


def run(compose):
    config=json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    if ({n['id'] for n in config['nodes']}!={'A','B','C'}
        or config['controller']['id']!='controller'
        or {s['id']:s['node'] for s in config['saes']}!={'SAE-A':'A','SAE-C':'C'}):
        raise TestFailure('requires the A-B-C relay topology with SAE-A and SAE-C')
    runner=Runner(compose,180)
    runner.wait_network()
    def call(service,command,*args,status=200):
        code,response=runner.sae(service,command,*args)
        if response.get('status')!=status or bool(code)!=(status!=200):
            raise TestFailure('unexpected ETSI API status; check bundle sources and inventory')
        if status!=200 and 'keys' in response.get('result',{}):
            raise TestFailure('error response contained keys')
        return response['result']
    status=call('sae-sae-a','status','--peer-sae','SAE-C')
    required={'source_KME_ID','target_KME_ID','master_SAE_ID','slave_SAE_ID','key_size',
              'stored_key_count','max_key_count','max_key_per_request','max_key_size','min_key_size','max_SAE_ID_count'}
    if (not required<=status.keys() or status['key_size']!=256 or status['max_SAE_ID_count']!=0
            or status['min_key_size']!=128 or status['max_key_size']!=4096):
        raise TestFailure('ETSI status capabilities invalid')
    for method in ('GET','POST'):
        call('sae-sae-a','get','--peer-sae','SAE-C','--method',method,'--size','257',status=400)
        call('sae-sae-a','get','--peer-sae','SAE-C','--method',method,'--number','17',status=400)
    print('PASS: status capabilities and invalid size/batch requests',flush=True)
    for method,number in [('GET',1),('POST',2)]:
        master=call('sae-sae-a','get','--peer-sae','SAE-C','--method',method,'--number',str(number))
        keys=master['keys']
        if len(keys)!=number or len({k['key_ID'] for k in keys})!=number:
            raise TestFailure('incorrect key container batch')
        for key in keys:
            uuid.UUID(key['key_ID'])
            if len(base64.b64decode(key['key'],validate=True))!=32:raise TestFailure('incorrect key length')
        ids=[k['key_ID'] for k in keys]
        # A mixed missing/valid batch must fail before consuming the valid grant.
        call('sae-sae-c','retrieve','--peer-sae','SAE-A','--key-id',ids[0],
             '--key-id',str(uuid.uuid4()),status=400)
        args=[item for ident in ids for item in ('--key-id',ident)]
        slave=call('sae-sae-c','retrieve','--peer-sae','SAE-A','--method',method,*args)
        if not hmac.compare_digest(json.dumps(master,sort_keys=True),json.dumps(slave,sort_keys=True)):
            raise TestFailure('ETSI endpoint containers do not match')
        call('sae-sae-c','retrieve','--peer-sae','SAE-A','--key-id',ids[0],status=400)
        print('PASS: '+method+' key delivery, UUID/base64 container, atomic missing batch and one-time retrieval',flush=True)
    for size in (128,264,512,4096):
        master=call('sae-sae-a','get','--peer-sae','SAE-C','--size',str(size))
        ident=master['keys'][0]['key_ID']
        if len(base64.b64decode(master['keys'][0]['key'],validate=True))!=size//8:
            raise TestFailure('incorrect variable key length')
        slave=call('sae-sae-c','retrieve','--peer-sae','SAE-A','--key-id',ident)
        if not hmac.compare_digest(json.dumps(master,sort_keys=True),json.dumps(slave,sort_keys=True)):
            raise TestFailure('variable endpoint keys do not match')
        record=json.loads(runner.checked('exec','-T','manager','/opt/python/bin/python3','-c',PLAN,ident).stdout)
        plan=record['plan']
        if 'input_bits' not in plan:raise TestFailure('refresh all nodes and manager for fragment allocation')
        for node in plan['nodes']:
            result=runner.checked('exec','-T','node-'+node.lower(),'/opt/python/bin/python3','-c',
                                  CONSERVATION,node,json.dumps(plan))
            if not json.loads(result.stdout)['conserved']:raise TestFailure('relay material conservation failed')
        print('PASS: matched '+str(size)+'-bit application key',flush=True)
    print('PASS: exact relay bit consumption and preserved tails at every hop',flush=True)
    print('PASS: ETSI 014 variable-size unicast profile checks completed. No keys printed.')


if __name__=='__main__':
    import argparse
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose',type=Path,default=Path(__file__).resolve().parents[1]/'dist/qkdn-docker/compose.json')
    args=parser.parse_args()
    try:run(args.compose.resolve())
    except (TestFailure,OSError,ValueError,KeyError,TypeError):
        print('FAIL: ETSI API check failed; inspect project health, refreshed sources and paired inventory.',file=sys.stderr)
        sys.exit(1)
