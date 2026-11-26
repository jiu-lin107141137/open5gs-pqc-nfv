import importlib.util,pathlib,tempfile,unittest
P=pathlib.Path(__file__).resolve().parents[2]/'scripts/install-vma-latency-gate12.py'
s=importlib.util.spec_from_file_location('installer12',P);m=importlib.util.module_from_spec(s);s.loader.exec_module(m)
class InstallerTests(unittest.TestCase):
 def setUp(self):
  self.images={n:'sha256:'+'a'*64 for n in m.NAMES};self.clients={n:{'container':'qkd-perf-'+nf,'sae_id':'SAE-'+nf.upper(),'base_url':f'https://node-{n}.qkdn.test:{19611+i}/api/v1/keys','cert_stem':'001','peers':['SAE-'+v.upper() for v in m.SBI if v!=nf]} for i,(n,nf) in enumerate(zip('abcdefghi',m.SBI))}
 def test_four_profiles_only_new_names_and_consistent_policy(self):
  for profile in m.PROFILES:
   d=m.compose_definition(profile,pathlib.Path('/opt/frozen'),self.images,self.clients)
   self.assertEqual(d['networks']['open5gs']['name'],'qkd-perf-sbi');self.assertEqual(d['volumes']['db_data']['name'],'qkd-perf-db_data')
   for n in m.SBI:
    x=d['services'][n];self.assertEqual(x['container_name'],'qkd-perf-'+n);self.assertEqual(x['image'],self.images[n]);self.assertEqual(x['pull_policy'],'never');self.assertEqual(set(x['networks']),{'open5gs','qkdn'});self.assertEqual(x['environment']['OGS_TLS_PROFILE'],profile);self.assertEqual(x['environment']['OPEN5GS_SBI_CONN_MAX_AGE_S'],'60');self.assertEqual(x['environment']['OPEN5GS_STARTUP_WARMUP_SECONDS'],'0' if n=='nrf' else '10');self.assertEqual(x['environment']['OPEN5GS_QKDN_FRESH_PER_REQUEST'],'0')
   for n in m.SBI:
    self.assertEqual(d['services'][n]['environment']['OPEN5GS_QKDN_KEY_MIN_REMAINING_S'],'5')
    self.assertEqual(d['services'][n]['environment']['OPEN5GS_QKDN_KEY_ASSUMED_LIFETIME_S'],'25')
   self.assertEqual(d['services']['amf']['networks']['open5gs']['gw_priority'],100)
   self.assertNotIn('build',str(d['services']))
 def test_sbi_cert_profile_only_changes_identity(self):
  for profile,kind in [('classical','rsa-certs'),('pqc','mldsa-certs'),('qkd','ecdsa-certs'),('pqc-qkd','mldsa-certs')]:
   d=m.compose_definition(profile,pathlib.Path('/opt/frozen'),self.images,self.clients);self.assertIn('/opt/frozen/credentials/'+kind+':/etc/open5gs/tls:ro',d['services']['nrf']['volumes'])
 def test_unknown_profile_rejected(self):
  with self.assertRaises(ValueError):m.compose_definition('bad',pathlib.Path('/opt/frozen'),self.images,self.clients)
 def test_refuses_symlink_credentials(self):
  with tempfile.TemporaryDirectory() as t:
   r=pathlib.Path(t);(r/'key').write_text('not-a-real-key');(r/'link').symlink_to(r/'key')
   with self.assertRaises(ValueError):m.copy_regular(r/'link',r/'copy')
if __name__=='__main__':unittest.main()
