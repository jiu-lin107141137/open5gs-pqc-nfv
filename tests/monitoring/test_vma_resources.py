import importlib.util
from pathlib import Path
import unittest
spec=importlib.util.spec_from_file_location('collector',Path(__file__).resolve().parents[2]/'scripts/collect-vma-trial.py')
m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
class Resources(unittest.TestCase):
    def test_cpu_one_core_and_reset(self):
        prev={'cpu_usage':{'total_usage':100},'system_cpu_usage':1000}
        now={'cpu_usage':{'total_usage':200},'system_cpu_usage':1400,'online_cpus':4}
        self.assertEqual(m.cpu_percent(now,prev),100)
        self.assertIsNone(m.cpu_percent(now,None))
        self.assertIsNone(m.cpu_percent(prev,now))
    def test_memory_cgroup_versions_and_negative(self):
        self.assertEqual(m.memory_usage({'usage':100,'stats':{'inactive_file':30}}),(100,70))
        self.assertEqual(m.memory_usage({'usage':100,'stats':{'total_inactive_file':20}}),(100,80))
        self.assertEqual(m.memory_usage({'usage':10,'stats':{'inactive_file':20}}),(10,0))
if __name__=='__main__':unittest.main()

class MetadataPublication(unittest.TestCase):
    def test_reader_never_observes_partial_json(self):
        import json,tempfile,threading
        with tempfile.TemporaryDirectory() as d:
            p=Path(d)/'metadata.json'
            m.save_metadata(p,{'sample':0})
            problems=[];stop=threading.Event()
            def reader():
                while not stop.is_set():
                    try:json.loads(p.read_text())
                    except (ValueError,OSError) as e:problems.append(str(e))
            thread=threading.Thread(target=reader);thread.start()
            try:
                for n in range(100):m.save_metadata(p,{'sample':n,'padding':'x'*10000})
            finally:stop.set();thread.join()
            self.assertEqual(problems,[])
