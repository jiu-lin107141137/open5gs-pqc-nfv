"""Read-only, bounded mesh metadata snapshots; IDs stay in memory only."""
from concurrent.futures import ThreadPoolExecutor
import json
import subprocess
import time


QUERY = r'''
import json, sqlite3, sys, time
db=sqlite3.connect('file:/state/'+sys.argv[1]+'/km.sqlite3?mode=ro',uri=True,timeout=5)
now=time.time(); result={}
for link in json.loads(sys.argv[2]):
    args=(link,now+float(sys.argv[3]))
    total=db.execute("SELECT count(*) FROM keys WHERE link=? AND state='available' AND bits=256 AND expires>?",args).fetchone()[0]
    ids=[r[0] for r in db.execute("SELECT id FROM keys WHERE link=? AND state='available' AND bits=256 AND expires>? ORDER BY created,id LIMIT 8192",args)]
    bits=db.execute("SELECT COALESCE(sum(bits),0) FROM keys WHERE link=? AND state='available' AND expires>?",args).fetchone()[0]
    result[link]={'eligible':total,'ids':ids,'total_eligible_bits':bits}
print(json.dumps(result))
'''


class Inventory:
    def __init__(self, compose, config, lifetime=60):
        self.compose, self.links, self.lifetime = compose, config['links'], lifetime

    def snapshot(self):
        started = time.monotonic()
        def node(ident):
            links = [l['id'] for l in self.links if ident in (l['tx'], l['rx'])]
            try:
                response = subprocess.run(['docker','compose','-f',str(self.compose),'exec','-T',
                    'node-'+ident.lower(),'/opt/python/bin/python3','-c',QUERY,ident,json.dumps(links),str(self.lifetime)],
                    capture_output=True,text=True,timeout=15)
                if response.returncode: return ident, None
                return ident, json.loads(response.stdout)
            except (OSError, ValueError, subprocess.TimeoutExpired):
                return ident, None
        nodes = sorted({n for l in self.links for n in (l['tx'],l['rx'])})
        with ThreadPoolExecutor(max_workers=8) as pool:
            data = dict(pool.map(node,nodes))
        result = {}
        for link in self.links:
            a,b = data[link['tx']],data[link['rx']]
            if a is None or b is None:
                result[link['id']] = {'status':'endpoint_metadata_unavailable'}
                continue
            left,right = a[link['id']],b[link['id']]
            result[link['id']] = {'status':'observed',
                'tx_eligible_blocks':left['eligible'], 'rx_eligible_blocks':right['eligible'],
                'tx_total_eligible_bits':left.get('total_eligible_bits',left['eligible']*256),
                'rx_total_eligible_bits':right.get('total_eligible_bits',right['eligible']*256),
                'paired_blocks':len(set(left['ids']) & set(right['ids'])),
                'rpc_window_paired_blocks':len(set(left['ids'][:512]) & set(right['ids'][:512])),
                'truncated':left['eligible']>8192 or right['eligible']>8192}
        return {'unix_seconds':time.time(),'collection_seconds':round(time.monotonic()-started,3),
                'minimum_remaining_lifetime_seconds':self.lifetime,'links':result}


def ready(snapshot, minimum):
    return bool(snapshot['links']) and all(row['status']=='observed' and row['paired_blocks']>=minimum
        and row['rpc_window_paired_blocks']>=2 for row in snapshot['links'].values())


def prefill(inventory, minimum, timeout):
    deadline=time.monotonic()+timeout
    while True:
        snapshot=inventory.snapshot()
        if ready(snapshot,minimum): return True,snapshot
        if time.monotonic()>=deadline: return False,snapshot
        time.sleep(min(5,max(0,deadline-time.monotonic())))
