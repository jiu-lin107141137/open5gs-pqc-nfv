#!/usr/bin/env python3
"""Root-invoked provisioning helper. Args: output-directory count."""
import json,subprocess,sys,re
from pathlib import Path
out=Path(sys.argv[1]);count=int(sys.argv[2]);assert count in (10,100)
# Use the full 00101-prefixed IMSI range while preserving all leading zeroes.
imsis=[str(1011234567891+i).zfill(15) for i in range(count)]
assert imsis[0]=='001011234567891' and imsis[-1]==str(1011234567891+count-1).zfill(15)
zero='0'*32
query='JSON.stringify(db.subscribers.find({imsi:{$in:'+json.dumps(imsis)+'}}).toArray())'
def run(args):return subprocess.check_output(args,text=True)
def records():return json.loads(run(['docker','exec','db','mongosh','--quiet','open5gs','--eval',query]))
def validate(d):
 sec=d.get('security',{})
 assert sec.get('k')==zero and sec.get('opc')==zero and sec.get('amf')=='8000', 'Existing auth parameters mismatch: '+d['imsi']
 assert sec.get('op') is None, 'Existing OP/OPc configuration mismatch: '+d['imsi']
 assert any(x.get('sst')==1 and x.get('sd')=='000001' and any(y.get('name')=='internet' for y in x.get('session',[])) for x in d.get('slice',[])), 'Existing slice/DNN mismatch: '+d['imsi']
existing={}
for d in records():
 assert d['imsi'] not in existing, 'Duplicate subscription: '+d['imsi']
 validate(d);existing[d['imsi']]=d
assert set(imsis[:10]).issubset(existing), 'Expected existing 10-UE subscriptions missing'
for imsi in imsis:
 if imsi in existing:
  print('PRESERVED existing subscription (SQN unchanged):',imsi)
 else:
  run(['docker','exec','db','bash','/tmp/open5gs-dbctl','add_ue_with_slice',imsi,zero,zero,'internet','1','000001'])
  print('ADDED subscription:',imsi)
verified=records()
assert len(verified)==count and {d['imsi'] for d in verified}==set(imsis), 'Final subscription set mismatch'
for d in verified:validate(d)
(out/'imsis.txt').write_text('\n'.join(imsis)+'\n')
(out/'subscription-summary.json').write_text(json.dumps({'imsis':imsis,'sst':1,'sd':'000001','dnn':'internet','auth_parameters_verified':True,'existing_records_not_updated':True},indent=2))
print(f'SUBSCRIPTIONS_VERIFIED: {count} unique IMSIs, matching test parameters')
