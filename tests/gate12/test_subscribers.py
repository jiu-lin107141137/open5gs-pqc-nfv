import copy
import contextlib
import io
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

PATH=Path(__file__).resolve().parents[2]/'scripts/provision-test-subscribers.py'

def load():
    spec=importlib.util.spec_from_file_location('subscribers',PATH)
    m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
    return m

def record(imsi,sqn=0):
    return {'imsi':imsi,'security':{'k':'0'*32,'opc':'0'*32,'amf':'8000','op':None,'sqn':sqn},
            'slice':[{'sst':1,'sd':'000001','session':[{'name':'internet'}]}]}

class Subscribers(unittest.TestCase):
    def exercise(self,count,existing,container='qkd-perf-db',extra=()):
        m=load();db=copy.deepcopy(existing);calls=[]
        def run(args,**kwargs):
            calls.append(args)
            self.assertEqual(args[:3],['docker','exec',container])
            if 'mongosh' in args:return json.dumps(db)
            db.append(record(args[6]));return ''
        with tempfile.TemporaryDirectory() as d,patch.object(m.subprocess,'check_output',run),contextlib.redirect_stdout(io.StringIO()):
            out=Path(d)/'new'
            argv=[str(out),str(count),*extra]
            if container!='db':argv+=['--db-container',container]
            m.main(argv)
            imsis=(out/'imsis.txt').read_text().splitlines()
            summary=json.loads((out/'subscription-summary.json').read_text())
        return imsis,summary,calls,db
    def test_empty_100(self):
        imsis,summary,calls,db=self.exercise(100,[])
        self.assertEqual(len(db),100)
        self.assertEqual(imsis[0],'001011234567891')
        self.assertEqual(imsis[-1],'001011234567990')
        self.assertTrue(summary['existing_records_not_updated'])
        self.assertEqual(sum('add_ue_with_slice' in c for c in calls),100)
    def test_partial_preserves_nonzero_sqn(self):
        existing=[record(str(1011234567891+i).zfill(15),42+i) for i in range(10)]
        imsis,summary,calls,db=self.exercise(100,existing)
        self.assertEqual(db[:10],existing)
        self.assertEqual(sum('add_ue_with_slice' in c for c in calls),90)
    def test_legacy_positional_ten(self):
        imsis,_,calls,_=self.exercise(10,[],container='db')
        self.assertEqual(len(imsis),10)
        self.assertEqual(imsis[-1],'001011234567900')
    def test_mismatches_rejected_before_writes(self):
        for field,value in [('k','1'*32),('opc','1'*32),('amf','9000'),('op','0'*32)]:
            with self.subTest(field=field):
                r=record('001011234567900');r['security'][field]=value
                self.reject([r])
        r=record('001011234567900');r['slice'][0]['session'][0]['name']='wrong';self.reject([r])
    def reject(self,existing):
        m=load()
        with tempfile.TemporaryDirectory() as d,patch.object(m.subprocess,'check_output',return_value=json.dumps(existing)) as run:
            with self.assertRaises(ValueError):m.main([str(Path(d)/'out'),'100'])
            self.assertEqual(run.call_count,1)
            self.assertIn('mongosh',run.call_args.args[0])
    def test_sqn_postverification_detects_external_change(self):
        m=load()
        before=[record(i,77) for i in m.target_imsis(10)]
        after=copy.deepcopy(before);after[0]['security']['sqn']=78
        with tempfile.TemporaryDirectory() as d,patch.object(m.subprocess,'check_output',side_effect=[json.dumps(before),json.dumps(after)]),contextlib.redirect_stdout(io.StringIO()):
            with self.assertRaisesRegex(ValueError,'SQN changed'):m.main([d,'10'])
            self.assertFalse((Path(d)/'subscription-summary.json').exists())

    def test_database_failure_does_not_disclose_auth(self):
        m=load()
        import subprocess
        with patch.object(m.subprocess,'check_output',side_effect=subprocess.CalledProcessError(1,['docker','secret-key'],stderr='private auth')):
            with self.assertRaisesRegex(RuntimeError,'^Subscriber database operation failed$'):m.run(['docker','secret-key'])

    def test_duplicate_rejected(self):
        r=record('001011234567891');self.reject([r,r])
    def test_container_injection_rejected_without_docker(self):
        m=load()
        for name in ['db;id','../db','-db','db\nother','', 'a/b']:
            with self.subTest(name=name),patch.object(m.subprocess,'check_output') as run,contextlib.redirect_stderr(io.StringIO()):
                with self.assertRaises(SystemExit):m.main(['/tmp/unused','10','--db-container',name])
                run.assert_not_called()

if __name__=='__main__':unittest.main()
