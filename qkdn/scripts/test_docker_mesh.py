#!/usr/bin/env python3
"""Eight-node multi-path delivery and routing around offline B; no consuming retries."""
import argparse
import json
from pathlib import Path
import sys
import time

from test_docker_simulation import Runner, TestFailure, matching_keys
from test_docker_alternate_route import PLAN, AUDIT


PRIMARY=['A','B','D','F','H']
BACKUP=['A','C','E','G','H']
INVENTORY='''
import json, sqlite3, sys, time
db=sqlite3.connect('file:/state/'+sys.argv[1]+'/km.sqlite3?mode=ro',uri=True)
print(json.dumps({link:[r[0] for r in db.execute("SELECT id FROM keys WHERE link=? AND state='available' AND expires>? ORDER BY created,id LIMIT 128",(link,time.time()+60))]
                  for link in json.loads(sys.argv[2])}))
'''


def paired(pools, links, need=2):
    return all(len(set(pools[l['tx']].get(l['id'],[])) & set(pools[l['rx']].get(l['id'],[])))>=need
               for l in links)


def expected_local_blocks(index,length):
    if index==0:return 2
    if index==length-1:return 1
    return 3 if index==1 else 2


def run(compose):
    config=json.loads((compose.parent/'bundles/manager-controller/deployment.json').read_text())
    if (json.loads(compose.read_text())['name']!='qkdn-mesh8'
            or {n['id'] for n in config['nodes']}!=set('ABCDEFGH')
            or config['controller']['id']!='controller'
            or {s['id']:s['node'] for s in config['saes']}!={'SAE-A':'A','SAE-H':'H'}):
        raise TestFailure('requires the isolated qkdn-mesh8 deployment')
    links=config['links']
    by_pair={frozenset((l['tx'],l['rx'])):l for l in links}
    runner=Runner(compose,240)
    runner.wait_network()
    def metadata(node,source,*args):
        result=runner.checked('exec','-T','node-'+node.lower(),'/opt/python/bin/python3','-c',source,node,*args)
        return json.loads(result.stdout)
    def ready(selected):
        nodes=sorted({n for link in selected for n in (link['tx'],link['rx'])})
        deadline=time.monotonic()+240
        while True:
            pools={node:metadata(node,INVENTORY,json.dumps([l['id'] for l in selected if node in (l['tx'],l['rx'])]))
                   for node in nodes}
            if paired(pools,selected):return
            if time.monotonic()>=deadline:raise TestFailure('eight-node paired inventory readiness timed out')
            time.sleep(2)
    transactions=set()
    def deliver(route):
        code,master=runner.sae('sae-sae-a','get','--peer-sae','SAE-H')
        if code or master.get('status')!=200:raise TestFailure('mesh allocation failed; no automatic retry')
        ident=master['result']['keys'][0]['key_ID']
        code,slave=runner.sae('sae-sae-h','retrieve','--peer-sae','SAE-A','--key-id',ident)
        if code or not matching_keys(master,slave):raise TestFailure('mesh endpoint keys do not match')
        record=json.loads(runner.checked('exec','-T','manager','/opt/python/bin/python3','-c',PLAN,ident).stdout)
        plan=record['plan']
        route_links=[by_pair[frozenset((a,b))]['id'] for a,b in zip(route,route[1:])]
        if record['state']!='done' or plan['nodes']!=route or plan['links']!=route_links:
            raise TestFailure('mesh controller chose an unexpected route')
        if plan['tx'] in transactions:raise TestFailure('mesh allocation reused an earlier transaction')
        transactions.add(plan['tx'])
        for index,node in enumerate(route):
            audit=metadata(node,AUDIT,plan['tx'])
            expected=sum(len(plan['ids'][edge]) for edge in (index-1,index) if 0<=edge<len(plan['links']))
            if (len(audit['keys'])!=expected
                    or any(row[1:]!=['consumed',1] or row[0] not in route_links for row in audit['keys'])):
                raise TestFailure('mesh hop key consumption differs from the authorized plan')
            if audit['grants']!=([['delivered',1]] if index in (0,len(route)-1) else []):
                raise TestFailure('unexpected mesh endpoint/intermediate grants')
        code,response=runner.sae('sae-sae-h','retrieve','--peer-sae','SAE-A','--key-id',ident)
        if not code or response.get('status')!=400:raise TestFailure('mesh repeat retrieval was not rejected')
        print('PASS: '+' -> '.join(route)+'; matched endpoint keys, exact pad use, intermediate isolation, one-time grants',flush=True)
    restore=False
    print('Waiting for paired key supply on all '+str(len(links))+' links...',flush=True)
    ready(links)
    deliver(PRIMARY)
    try:
        restore=True
        runner.checked('stop','node-b')
        backup_links=[by_pair[frozenset((a,b))] for a,b in zip(BACKUP,BACKUP[1:])]
        ready(backup_links)
        deliver(BACKUP)
        print('PASS: new end-to-end allocation avoided offline B; no uncertain transaction retried',flush=True)
    finally:
        if restore:runner.checked('start','node-b')
    runner.wait_network()
    ready(links)
    deliver(PRIMARY)
    print('PASS: eight-node relay recovered the preferred path. No keys printed.')


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--compose',type=Path,default=Path(__file__).resolve().parents[1]/'dist/qkdn-mesh8/compose.json')
    args=parser.parse_args()
    try:
        run(args.compose.resolve());return 0
    except TestFailure as error:
        print('FAIL: '+str(error),file=sys.stderr);return 1
    except (OSError,ValueError,KeyError,TypeError):
        print('FAIL: mesh check failed; inspect project health and paired key supply.',file=sys.stderr);return 1


if __name__=='__main__':sys.exit(main())
