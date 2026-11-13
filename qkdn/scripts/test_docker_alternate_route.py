#!/usr/bin/env python3
"""New SAE allocations route around offline B in the isolated four-node project."""
import argparse
import json
from pathlib import Path
import sys
import time

from test_docker_simulation import Runner, TestFailure, matching_keys


INVENTORY = '''
import json, sqlite3, sys, time
db=sqlite3.connect('file:/state/'+sys.argv[1]+'/km.sqlite3?mode=ro',uri=True)
print(json.dumps({link:[r[0] for r in db.execute("SELECT id FROM keys WHERE link=? AND state='available' AND expires>? ORDER BY created,id LIMIT 128",(link,time.time()+60))]
                  for link in ('AB','BC','AD','DC')}))
'''

PLAN = '''
import json, sys
from pathlib import Path
for path in sorted(Path('/state/controller/relays').glob('*.json'),key=lambda p:p.stat().st_mtime,reverse=True):
    record=json.loads(path.read_text())
    if sys.argv[1] in record['plan']['outputs']:
        print(json.dumps(record));break
else: raise ValueError('no matching controller plan')
'''

AUDIT = '''
import json, sqlite3, sys
db=sqlite3.connect('file:/state/'+sys.argv[1]+'/km.sqlite3?mode=ro',uri=True)
rows=db.execute('SELECT link,state,material IS NULL FROM keys WHERE reservation=?',(sys.argv[2],)).fetchall()
grants=db.execute('SELECT state,material IS NULL FROM grants WHERE reservation=?',(sys.argv[2],)).fetchall()
print(json.dumps({'keys':[list(r) for r in rows],'grants':[list(r) for r in grants]}))
'''


def paired_ready(pools, route):
    for index,(a,b) in enumerate(zip(route,route[1:])):
        link={frozenset(('A','B')):'AB',frozenset(('B','C')):'BC',
              frozenset(('A','D')):'AD',frozenset(('D','C')):'DC'}[frozenset((a,b))]
        if len(set(pools[a].get(link,[])) & set(pools[b].get(link,[]))) < (2 if index==0 else 1):
            return False
    return True


def check_plan(record, route):
    expected=['AB','BC'] if route==['A','B','C'] else ['AD','DC']
    if record['state']!='done' or record['plan']['nodes']!=route or record['plan']['links']!=expected:
        raise TestFailure('controller did not complete the expected alternate route')


def run(compose):
    config=json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    edges={frozenset((l['tx'],l['rx'])) for l in config['links']}
    if (json.loads(compose.read_text())['name']!='qkdn-diamond'
            or {n['id'] for n in config['nodes']}!={'A','B','C','D'}
            or edges!={frozenset(e) for e in [('A','B'),('B','C'),('A','D'),('D','C')]}):
        raise TestFailure('requires the isolated qkdn-diamond deployment')
    runner=Runner(compose,180)
    runner.wait_network()
    def metadata(node,code,*args):
        result=runner.checked('exec','-T','node-'+node.lower(),'/opt/python/bin/python3','-c',code,node,*args)
        return json.loads(result.stdout)
    def ready(routes):
        deadline=time.monotonic()+180
        nodes=sorted({node for route in routes for node in route})
        while True:
            pools={node:metadata(node,INVENTORY) for node in nodes}
            if all(paired_ready(pools,route) for route in routes):return
            if time.monotonic()>=deadline:raise TestFailure('alternate-route paired inventory readiness timed out')
            time.sleep(2)
    transactions=set()
    def deliver(route):
        code,master=runner.sae('sae-sae-a','get','--peer-sae','SAE-C')
        if code or master.get('status')!=200:raise TestFailure('new route allocation failed; no automatic retry')
        ident=master['result']['keys'][0]['key_ID']
        code,slave=runner.sae('sae-sae-c','retrieve','--peer-sae','SAE-A','--key-id',ident)
        if code or not matching_keys(master,slave):raise TestFailure('alternate-route endpoint keys did not match')
        raw=runner.checked('exec','-T','manager','/opt/python/bin/python3','-c',PLAN,ident).stdout
        record=json.loads(raw)
        plan=record['plan']
        check_plan(record,route)
        tx=record['plan']['tx']
        if tx in transactions:raise TestFailure('new allocation reused an earlier transaction')
        transactions.add(tx)
        for index,node in enumerate(route):
            audit=metadata(node,AUDIT,tx)
            count=2 if index==0 else 3 if index==1 else 1
            pos=route.index(node)
            count=sum(len(plan['ids'][edge]) for edge in (pos-1,pos) if 0<=edge<len(plan['links']))
            if len(audit['keys'])!=count or any(row[1:]!=['consumed',1] for row in audit['keys']):
                raise TestFailure('alternate route pad consumption audit failed')
            if any(row[0] not in record['plan']['links'] for row in audit['keys']):
                raise TestFailure('unselected link used by relay')
            if audit['grants']!=([['delivered',1]] if index in (0,2) else []):
                raise TestFailure('unexpected route grant state or intermediate SAE grant')
        code,response=runner.sae('sae-sae-c','retrieve','--peer-sae','SAE-A','--key-id',ident)
        if not code or response.get('status')!=400:raise TestFailure('repeat retrieval was not rejected')
        print('PASS: new allocation completed '+ ' -> '.join(route)+'; matching keys, exact pad consumption, one-time delivery',flush=True)
    restore=False
    ready([['A','B','C'],['A','D','C']])
    deliver(['A','B','C'])
    try:
        restore=True
        runner.checked('stop','node-b')
        runner.checked('exec','-T','node-d','bash','/bundle/check.sh','--network')
        ready([['A','D','C']])
        deliver(['A','D','C'])
        print('PASS: offline B avoided for a new transaction; no failed transaction retried',flush=True)
    finally:
        if restore:runner.checked('start','node-b')
    runner.wait_network()
    ready([['A','B','C'],['A','D','C']])
    deliver(['A','B','C'])
    print('PASS: preferred route works again after B recovery. No keys printed.')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose',type=Path,default=Path(__file__).resolve().parents[1]/'dist/qkdn-diamond/compose.json')
    args=parser.parse_args()
    try:
        run(args.compose.resolve());return 0
    except TestFailure as error:
        print('FAIL: '+str(error),file=sys.stderr);return 1
    except (OSError,ValueError,KeyError,TypeError):
        print('FAIL: alternate-route check failed; inspect the isolated project and key supply.',file=sys.stderr);return 1


if __name__=='__main__':sys.exit(main())
