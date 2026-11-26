import csv
import importlib.util
from pathlib import Path

PATH = Path(__file__).resolve().parents[2] / 'scripts/collect-qkd-trial.py'

def load():
    assert PATH.exists(), 'gate 1.2 collector missing'
    spec = importlib.util.spec_from_file_location('qkd_collector', PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module

def state():
    m = load()
    return [dict(Name='/'+container, Image='sha256:test', State={'Running': True},
                 Config={'Env':['OGS_TLS_PROFILE=qkd']}, NetworkSettings={'Networks':{
                     m.SBI_NETWORK: {'IPAddress':f'10.1.0.{i+2}'},
                     m.KM_NETWORK: {'IPAddress':f'10.2.0.{i+2}'}}})
            for i, (name, container) in enumerate({**m.CORE_CONTAINERS, **m.QKDN_CONTAINERS}.items())]

def test_mapping_is_logical_and_separated():
    m = load()
    sbi, nf, kme = m.network_mappings(state())
    assert set(sbi) == set(m.SBI_CAPTURE.SBI_NAMES)
    assert set(nf) == set(sbi)
    assert set(kme) == {'qkdn-node-'+x for x in 'abcdefghi'}
    assert not set(sbi.values()) & set(kme.values())
    assert m.bridge_interface({'Id':'1234567890abcdef','Options':{}}) == 'br-1234567890ab'
    assert m.bridge_interface({'Id':'x','Options':{'com.docker.network.bridge.name':'br-custom'}}) == 'br-custom'

def test_km_filter_is_cross_set_only():
    m=load()
    text=m.km_filter({'amf':'10.0.0.2'}, {'qkdn-node-a':'10.0.0.3'})
    assert 'src host 10.0.0.2' in text and 'dst host 10.0.0.3' in text
    assert 'src host 10.0.0.3' in text and 'dst host 10.0.0.2' in text
    assert text.startswith('ip and tcp and ((')

def test_km_export_preserves_unknown_and_excludes_same_set(tmp_path):
    m=load()
    source=tmp_path/'source.csv'
    source.write_text('utc_bin,src_nf,dst_nf,packets,ip_bytes,tcp_payload_bytes,retransmissions,tcp_payload_unknown_packets,bin_coverage_s\n'
                      'now,amf,qkdn-node-a,1,60,,,1,1.000000000\n'
                      'now,qkdn-node-a,amf,2,80,0,,0,1.000000000\n'
                      'now,amf,nrf,2,80,0,,0,1.000000000\n')
    m.export_km(source,tmp_path/'km.csv',{'amf':'1','nrf':'2'},{'qkdn-node-a':'3'})
    rows=list(csv.DictReader((tmp_path/'km.csv').read_text().splitlines()))
    assert len(rows)==2
    assert rows[0]['nf']=='amf' and rows[0]['kme']=='qkdn-node-a'
    assert [r['direction'] for r in rows]==['nf_to_kme','kme_to_nf']
    assert rows[0]['tcp_payload_bytes']==''

def test_stop_both_even_when_first_fails(tmp_path):
    m=load()
    class Capture:
        def __init__(self,fail): self.info={'capture_ready':True,'ready_utc':'before'}; self.fail=fail; self.stopped=False
        def stop(self):
            self.stopped=True
            if self.fail: raise RuntimeError('bad shutdown')
            self.info.update(capture_ready=False,stop_requested_utc='after')
            return self.info
    captures={'sbi_capture':Capture(True),'km_capture':Capture(False)}
    meta={'errors':0}
    m.stop_captures(captures,meta)
    assert all(c.stopped for c in captures.values())
    assert meta['errors']==1 and meta['sbi_capture']['capture_was_ready']
    assert meta['sbi_capture']['capture_ready'] is False
    assert meta['km_capture']['ready_utc']=='before'

def test_resources_split_logical_entities_and_atomic_ready(tmp_path,monkeypatch):
    m=load()
    monkeypatch.setattr(m.LEGACY,'stats',lambda name:{'cpu_stats':{'cpu_usage':{'total_usage':1}},'memory_stats':{'usage':100,'limit':1000}})
    monkeypatch.setattr(m.LEGACY,'host',lambda:([1]*8,{'MemTotal':1000,'MemAvailable':500}))
    class Capture:
        info={'capture_ready':True}
        def usage(self):return None,100
    meta={'errors':0,'clock_jumps':[]}
    m.sample_resources(tmp_path,meta,m.time.monotonic(),.02,{'sbi_capture':Capture(),'km_capture':Capture()})
    core=list(csv.DictReader((tmp_path/'resources.csv').read_text().splitlines()))
    qkdn=list(csv.DictReader((tmp_path/'qkdn-resources.csv').read_text().splitlines()))
    assert {r['entity'] for r in core} == set(m.CORE_CONTAINERS)|{'host','tcpdump','tcpdump-km'}
    assert {r['entity'] for r in qkdn} == set(m.QKDN_CONTAINERS)
    assert all(r['status']=='ok' for r in core+qkdn)
    assert (tmp_path/'metadata.json').exists()

# Standard-library runner also supports machines without pytest installed.
import tempfile
import unittest
from unittest.mock import patch

class CollectorTests(unittest.TestCase):
    def test_mapping(self):test_mapping_is_logical_and_separated()
    def test_filter(self):test_km_filter_is_cross_set_only()
    def test_export(self):
        with tempfile.TemporaryDirectory() as d:test_km_export_preserves_unknown_and_excludes_same_set(Path(d))
    def test_stop(self):
        with tempfile.TemporaryDirectory() as d:test_stop_both_even_when_first_fails(Path(d))
    def test_missing_nf_profile_is_rejected(self):
        m=load()
        inspected=state()
        inspected[1]['Config']['Env']=[]
        import json
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d, patch.object(m.subprocess,'check_output',return_value=json.dumps(inspected)), patch.object(m.signal,'signal'):
            result=m.collect(SimpleNamespace(output_dir=Path(d)/'run',profile='qkd',duration=1))
            meta=json.loads((Path(d)/'run/metadata.json').read_text())
        self.assertEqual(result,1)
        self.assertIn('Runtime does not match',meta['failure'])

    def test_start_failure_stops_both(self):
        m=load()
        class Capture:
            instances=[]
            def __init__(self,out,mapping,interface):
                self.out=out;self.mapping=mapping;self.info={'capture_ready':False,'bpf_filter':'filter'};self.stopped=False
                self.instances.append(self)
            def start(self):
                if len(self.instances)==2 and self is self.instances[1]:raise RuntimeError('KM unavailable')
                self.info.update(capture_ready=True,ready_utc='ready')
            def stop(self):self.stopped=True;self.info['capture_ready']=False
        def inspect(command,**kwargs):
            import json
            if command[1]=='inspect':return json.dumps(state())
            return json.dumps([{'Id':'1234567890abc','Options':{}}])
        from types import SimpleNamespace
        with tempfile.TemporaryDirectory() as d, patch.object(m.subprocess,'check_output',inspect), patch.object(m.SBI_CAPTURE,'Capture',Capture), patch.object(m.signal,'signal'):
            result=m.collect(SimpleNamespace(output_dir=Path(d)/'run',profile='qkd',duration=1))
            import json
            meta=json.loads((Path(d)/'run/metadata.json').read_text())
        self.assertEqual(result,1)
        self.assertTrue(all(c.stopped for c in Capture.instances))
        self.assertIn('KM unavailable',meta['failure'])
        self.assertTrue(meta['sbi_capture']['capture_was_ready'])
        self.assertFalse(meta['km_capture']['capture_was_ready'])

    def test_resources(self):
        class Patches:
            def __init__(self):self.stack=[]
            def setattr(self,obj,name,value):
                p=patch.object(obj,name,value);p.start();self.stack.append(p)
        patches=Patches()
        try:
            with tempfile.TemporaryDirectory() as d:test_resources_split_logical_entities_and_atomic_ready(Path(d),patches)
        finally:
            for p in patches.stack:p.stop()

if __name__=='__main__':unittest.main()
