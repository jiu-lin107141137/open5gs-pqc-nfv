import importlib.util
from pathlib import Path
import tempfile
import unittest

MODULE=Path(__file__).resolve().parents[2]/'scripts/install-vma-latency-gate.py'
spec=importlib.util.spec_from_file_location('installer',MODULE)
installer=importlib.util.module_from_spec(spec)
if MODULE.exists():spec.loader.exec_module(installer)

class InstallationPolicy(unittest.TestCase):
    def test_public_key_fingerprint_matches_handoff(self):
        self.assertEqual(installer.key_fingerprint(installer.PUBLIC_KEY),'SHA256:F4wLxxCS6OjYKfGAHilcPolwj1nLuLGWWcGPTnKyLio')

    def test_key_restricted_to_source_and_forced_command(self):
        line=installer.authorized_key()
        self.assertTrue(line.startswith('restrict,from="192.168.203.130",command="/usr/local/bin/vma-latency-gate" '))
        self.assertNotIn('environment=',line)

    def test_sudo_policy_only_allows_root_helper(self):
        text=installer.sudo_policy()
        self.assertIn('NOPASSWD: /usr/local/libexec/vma-latency-gate-root *',text)
        self.assertNotIn('NOPASSWD: ALL',text)
        self.assertNotIn('/usr/bin/python',text)
        self.assertNotIn('/home/andy',text)

    def test_snapshot_rejects_symlink(self):
        with tempfile.TemporaryDirectory() as d:
            p=Path(d);(p/'secret').write_text('secret');(p/'link').symlink_to(p/'secret')
            with self.assertRaises(ValueError):installer.copy_regular(p/'link',p/'dest')
