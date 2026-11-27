import copy
import fcntl
import importlib.util
import json
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

P=Path(__file__).resolve().parents[2]/'scripts/vma_latency_gate12.py'
spec=importlib.util.spec_from_file_location('gate12',P)
g=importlib.util.module_from_spec(spec);spec.loader.exec_module(g)

def config(root):
    nfs='nrf amf smf ausf udm udr pcf nssf bsf'.split()
    saes=['SAE-'+n.upper() for n in nfs]
    return dict(deployment='qkd-perf',build_commit='b1dae1b8a871d741ba436f8cfcd545aaec898166',images={n:'sha256:'+'a'*64 for n in ['db',*nfs,'upf']},conn_max_age_s=60,startup_policy={'nrf_warmup_s':0,'nf_warmup_s':10},qkdn_running=True,profiles={n:str(root/(n+'.json')) for n in ['classical','pqc','qkd','pqc-qkd']},kme_clients={a:dict(container='qkd-perf-'+n,sae_id=s,base_url='https://node-'+a+'.qkdn.test:'+str(19611+'abcdefghi'.index(a))+'/api/v1/keys',cert_stem=s.lower(),peers=[v for v in saes if v!=s]) for a,n,s in zip('abcdefghi',nfs,saes)})

def items(cfg,profile='pqc-qkd'):
    rows=[]
    for n in g.NAMES:
        rows.append(dict(Name='/qkd-perf-'+n,Id='id-'+n,Image=cfg['images'][n],State={'Running':True},Config={'Env':['OGS_TLS_PROFILE='+profile,'OPEN5GS_SBI_CONN_MAX_AGE_S=60','OPEN5GS_QKDN_FRESH_PER_REQUEST=0','OPEN5GS_STARTUP_WARMUP_SECONDS='+('0' if n=='nrf' else '10')]},HostConfig={'PortBindings':{},'ExtraHosts':['docker-host.external-ip:192.168.203.131']},NetworkSettings={'Networks':{'qkd-perf-sbi':{'GwPriority':100 if n=='amf' else 0},'qkd-perf-qkdn_qkdn':{}}}))
    for n,port in [('amf','38412/sctp'),('upf','2152/udp')]:
        next(x for x in rows if x['Name']=='/qkd-perf-'+n)['HostConfig']['PortBindings'][port]=[{'HostPort':port.split('/')[0],'HostIp':'0.0.0.0'}]
    return rows

class BackendTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name);self.cfg=config(self.root)
        self.g=g.Gate(state=self.root/'state',runtime=self.root/'runtime',evidence=self.root/'out',config=self.cfg)

    def test_config_fixes_formal_policy(self):
        for key,value in [('conn_max_age_s',0),('qkdn_running',False),('deployment','legacy'),('build_commit','x')]:
            bad=copy.deepcopy(self.cfg);bad[key]=value
            with self.subTest(key=key),self.assertRaises(g.Failure):g.Config(bad)
        self.assertEqual(g.Config(self.cfg)['conn_max_age_s'],60)

    def test_action_deadline_fits_unchanged_launcher(self):
        self.assertLessEqual(g.TIMEOUTS['prepare']+60,320)

    def test_build_commit_is_configured_not_hardcoded(self):
        cfg=copy.deepcopy(self.cfg);cfg['build_commit']='b'*40
        self.assertEqual(g.Config(cfg)['build_commit'],'b'*40)

    def test_new_inspect_and_status_build_provenance(self):
        calls=[]
        def docker(*args,**kw):
            calls.append(args)
            return json.dumps(items(self.cfg))
        self.g.docker=docker
        r=self.g.status()
        self.assertEqual(r['gate_version'],'1.2.1');self.assertEqual(r['git_commit'],self.cfg['build_commit'])
        self.assertEqual(r['conn_max_age_s'],60);self.assertEqual(r['current_profile'],'pqc-qkd')
        self.assertTrue(all(v.startswith('qkd-perf-') for v in calls[0][1:]))

    def test_nf_qkd_policy_reports_actual_environment_and_rejects_disagreement(self):
        rows=items(self.cfg)
        self.assertEqual(self.g.nf_qkd_policy(rows),{'min_remaining_s':5,'assumed_lifetime_s':25})
        for row in rows:
            row['Config']['Env']+=['OPEN5GS_QKDN_KEY_MIN_REMAINING_S=8','OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S=40']
        self.assertEqual(self.g.nf_qkd_policy(rows),{'min_remaining_s':8,'assumed_lifetime_s':40})
        rows[1]['Config']['Env'][-1]='OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S=25'
        with self.assertRaises(g.Failure):self.g.nf_qkd_policy(rows)

    def provenance_fixture(self):
        bundle=self.root/'bundles';bundle.mkdir()
        topology=self.root/'topology.json';topology.write_text(json.dumps({'km':{'key_ttl_seconds':3600,'delivery_window_seconds':300}}))
        digest=hashlib.sha256(topology.read_bytes()).hexdigest()
        meta=dict(build_commit='c'*40,config_file=str(topology),config_sha256=digest,km_policy={'key_ttl_seconds':3600,'delivery_window_seconds':300},bundle_dir=str(bundle),bundle_config_sha256={name:digest for name in g.QKDN.values()},source_sha256={})
        rows=[]
        for name in g.QKDN.values():
            folder='manager-controller' if name==g.QKDN['qkdn-manager'] else 'node-'+name.split('-')[-2].upper()
            path=bundle/folder;path.mkdir();(path/'deployment.json').write_bytes(topology.read_bytes())
            rows.append({'Name':'/'+name,'Mounts':[{'Destination':'/bundle','Source':str(path),'Type':'bind','RW':False}]})
        self.cfg['qkdn']=meta;self.g.config=g.Config(self.cfg)
        self.g.docker=lambda *a,**kw:json.dumps(rows)
        return meta,rows

    def test_status_never_samples_kme_pool(self):
        self.provenance_fixture()
        with patch.object(self.g,'inspect',return_value=items(self.cfg)), patch.object(self.g,'qkdn_health',return_value=True), patch.object(self.g,'kme_pool',side_effect=AssertionError('status must not query KME pool')):
            result=self.g.status()
        self.assertTrue(result['ok'])
        self.assertEqual(result['qkdn']['km_policy']['delivery_window_seconds'],300)
        self.assertNotIn('kme_pool',result['qkdn'])
        self.assertEqual(result['warnings'],[])

    def test_provenance_checks_actual_mounts_and_assigned_policy(self):
        meta,rows=self.provenance_fixture()
        self.assertEqual(self.g.qkdn_provenance()['km_policy']['delivery_window_seconds'],300)
        rows[1]['Mounts'][0]['Source']='/old/bundle'
        with self.assertRaises(g.Failure):self.g.qkdn_provenance()
        rows[1]['Mounts'][0]['Source']=str(self.root/'bundles/node-A')
        path=self.root/'bundles/node-A/deployment.json'
        path.write_text(json.dumps({'km':{'key_ttl_seconds':3600,'delivery_window_seconds':30}}))
        with self.assertRaises(g.Failure):self.g.qkdn_provenance()
        # Matching a changed hash still cannot conceal a different effective policy.
        self.g.config.data['qkdn']['bundle_config_sha256'][g.QKDN['qkdn-node-a']]=hashlib.sha256(path.read_bytes()).hexdigest()
        with self.assertRaises(g.Failure):self.g.qkdn_provenance()

    def test_provenance_rejects_modified_implementation(self):
        meta,rows=self.provenance_fixture()
        source=self.root/'bundles/node-A/service.py';source.write_text('version1')
        self.g.config.data['qkdn']['source_sha256']={'bundles/node-A/service.py':hashlib.sha256(source.read_bytes()).hexdigest()}
        self.g.qkdn_provenance();source.write_text('version2')
        with self.assertRaises(g.Failure):self.g.qkdn_provenance()

    def test_runtime_rejects_wrong_image_and_environment(self):
        self.g.validate_runtime(items(self.cfg),'pqc-qkd')
        for path in ['image','age','fresh','binding','gateway','warmup','advertise']:
            rows=items(self.cfg)
            if path=='image':rows[1]['Image']='sha256:'+'b'*64
            if path=='age':rows[1]['Config']['Env'][1]='OPEN5GS_SBI_CONN_MAX_AGE_S=0'
            if path=='fresh':rows[1]['Config']['Env'][2]='OPEN5GS_QKDN_FRESH_PER_REQUEST=1'
            if path=='binding':rows[2]['HostConfig']['PortBindings']={}
            if path=='warmup':rows[1]['Config']['Env'][3]='OPEN5GS_STARTUP_WARMUP_SECONDS=20'
            if path=='advertise':rows[-1]['HostConfig']['ExtraHosts']=['docker-host.external-ip:127.0.0.1']
            if path=='gateway':rows[2]['NetworkSettings']['Networks']['qkd-perf-sbi']['GwPriority']=0
            with self.subTest(path=path),self.assertRaises(g.Failure):self.g.validate_runtime(rows,'pqc-qkd')

    def test_qkdn_health_propagates_deadline(self):
        self.g.docker=lambda *a,**k: (_ for _ in ()).throw(g.L.ActionDeadline('timeout'))
        with self.assertRaises(g.L.ActionDeadline):self.g.qkdn_health()

    def test_tls_probe_keeps_binary_application_bytes(self):
        process=unittest.mock.Mock()
        process.returncode=0
        process.communicate.return_value=(b'\xff\x00',b'Verification: OK\n')
        with patch.object(g.subprocess,'Popen',return_value=process):
            self.assertEqual(self.g.tls_probe('classical',self.root),'Verification: OK\n')
        self.assertEqual((self.root/'tls-probe-application.bin').read_bytes(),b'\xff\x00')
        self.assertEqual(process.communicate.call_args.kwargs['input'],b'')

    def test_logs_bypass_action_lock(self):
        self.g.state.mkdir()
        with self.g.lock.open('w') as f:
            fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
            r=self.g.dispatch(['logs','gate','2026-11-26T00:00:00Z','2026-11-26T00:01:00Z'])
        self.assertTrue(r['ok'])

    def test_cached_amf_does_not_count_as_active(self):
        logs={'amf':'Number of gNB-UEs is now 0\nNumber of AMF-Sessions is now 0\nNumber of AMF-UEs is now 10','smf':'Number of SMF-Sessions is now 0','upf':'Number of UPF-sessions is now 0'}
        r=self.g.check_zero(logs)
        self.assertTrue(r['zero']);self.assertEqual(r['amf_cached_ues'],10);self.assertEqual(r['amf_gnb_ues'],0)

    def test_kme_pool_exact_sum_and_no_secret_in_argv(self):
        calls=[]
        def docker(*args,**kw):calls.append(args);return '{"stored_key_count":3,"key_size":256}'
        self.g.docker=docker
        self.assertEqual(self.g.kme_pool(),dict.fromkeys('abcdefghi',24))
        self.assertEqual(len(calls),72)
        self.assertTrue(all(c[0]=='exec' and c[1].startswith('qkd-perf-') and c[-1].endswith('/status') for c in calls))
        self.g.docker=lambda *a,**k:'{"stored_key_count":true,"key_size":256}'
        with self.assertRaises(g.Failure):self.g.kme_pool()
        warnings=[];self.assertIsNone(self.g.pool_or_warning(warnings));self.assertTrue(warnings)

    def test_half_open_nanosecond_log_filter(self):
        self.g.docker=lambda *a,**k:'2026-11-26T00:00:00.123456789Z inside\n2026-11-26T00:01:00.000000000Z excluded\n'
        r=self.g.logs(self.root/'logs','2026-11-26T00:00:00Z','2026-11-26T00:01:00Z')
        self.assertTrue(all('inside' in v and 'excluded' not in v for v in r.values()))

    def test_tls_certificate_signature_requires_probe(self):
        h='[SBI-TLS] Handshake completed: TLS=TLSv1.3, Group=x25519, Cipher=TLS_AES_256_GCM_SHA384, PSK=no, Peer=nrf, KEX=dhe'
        self.g.tls_probe=lambda p,out:'Protocol version: TLSv1.3\nSignature type: mldsa65\nVerification: OK\nVerified peername: nrf.open5gs.org\nPeer Temp Key: X25519, 253 bits\n'
        with self.assertRaises(g.Failure):self.g.tls_evidence({'amf':h},'classical',self.root)

    def test_monitor_metadata_requires_both_captures_and_samples(self):
        monitor=self.root/'monitor';monitor.mkdir()
        (monitor/'metadata.json').write_text('{}')
        with self.assertRaises(g.Failure):self.g.monitor_ready(monitor)

    def test_compose_only_mutates_new_services(self):
        calls=[];self.g.docker=lambda *a,**kw:calls.append(a) or ''
        self.g.recreate('qkd')
        self.assertEqual(len(calls),2)
        self.assertIn('--no-build',calls[1]);self.assertIn('--no-deps',calls[1])
        self.assertNotIn('db',calls[0]);self.assertNotIn('db',calls[1]);self.assertNotIn('down',calls[0])

    def test_prepare_records_identity_and_all_profile_policies(self):
        baseline={'amf':'Number of gNB-UEs is now 0\nNumber of AMF-Sessions is now 0', 'smf':'Number of SMF-Sessions is now 0','upf':'Number of UPF-sessions is now 0'}
        for profile in ('classical','pqc','qkd','pqc-qkd'):
            with self.subTest(profile=profile),tempfile.TemporaryDirectory() as t:
                root=Path(t);cfg=config(root);gate=g.Gate(state=root/'state',runtime=root/'runtime',evidence=root/'out',config=cfg)
                logs={n:baseline.get(n,'') for n in g.NAMES}
                logs['nrf']='\n'.join('['+str(i)+'] NF registered [Heartbeat:10s]' for i in range(8))
                logs['amf']+='\n[SBI-TLS] Handshake completed: proof'
                gate.refuse_old_running=lambda:None;gate.active_monitors=lambda:[];gate.qkdn_health=lambda:True
                gate.logs=lambda *a,**k:logs;gate.recreate=lambda p:None;gate.inspect=lambda:items(cfg,profile)
                gate.tls_evidence=lambda *a:dict(signature='actualproof')
                gate.subscribers=lambda out:dict(count=100);gate.kme_pool=lambda:dict.fromkeys('abcdefghi',1)
                gate.start_monitor=lambda s,out:s.update(monitoring={'until_utc':'2026-11-26T01:00:00Z'})
                r=gate.prepare(profile,'run-001')
                self.assertTrue(r['core_rebuilt']);self.assertEqual(r['conn_policy']['max_age_s'],60)
                self.assertIn('container_identity',gate.load())

    def test_capture_files_are_clipped_to_requested_half_open_window(self):
        folder=self.root/'capture';folder.mkdir();(folder/'km-capture').mkdir()
        for name in ('resources.csv','qkdn-resources.csv'):
            (folder/name).write_text('utc,entity\n2026-11-26T00:00:00Z,early\n2026-11-26T00:00:10Z,inside\n2026-11-26T00:00:20Z,late\n')
        fake=type('Collector',(),{})()
        calls=[]
        fake.SBI_CAPTURE=type('Capture',(),{'time_ns':staticmethod(lambda x:x),'aggregate':staticmethod(lambda *a:calls.append(a) or {'totals':{}})})
        fake.export_km=lambda *a:None
        metadata={'nf_ip_map':{'amf':'1.1.1.1'},'kme_nf_ip_map':{'amf':'2.2.2.2'},'kme_ip_map':{'a':'2.2.2.3'},'sbi_capture':{},'km_capture':{}}
        with patch.object(g,'_load',return_value=fake):self.g.clip_outputs(folder,metadata,'2026-11-26T00:00:10Z','2026-11-26T00:00:20Z')
        self.assertEqual(len(calls),2)
        self.assertEqual((folder/'resources.csv').read_text(),'utc,entity\n2026-11-26T00:00:10Z,inside\n')

if __name__=='__main__':unittest.main()
