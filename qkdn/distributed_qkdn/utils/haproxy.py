"""One TCP passthrough HAProxy process per deployment."""
import subprocess
import time
from pathlib import Path

class Proxy:
    def __init__(self, executable, endpoint, directory):
        self.executable, self.endpoint, self.directory = executable, endpoint, Path(directory)
        self.process = None

    def start(self):
        self.directory.mkdir(parents=True, exist_ok=True)
        e = self.endpoint
        path = self.directory / 'haproxy.cfg'
        path.write_text('\n'.join([
            'global', '    maxconn 256', 'defaults', '    mode tcp',
            '    timeout connect 3s', '    timeout client 30s', '    timeout server 30s',
            'listen ingress', f"    bind {e['bind']}:{e['port']}",
            f"    server local 127.0.0.1:{e['backend_port']} check inter 1s", '']))
        if 'etsi_port' in e:
            with path.open('a') as stream:
                stream.write(f"listen etsi\n    bind {e['bind']}:{e['etsi_port']}\n    server local 127.0.0.1:{e['etsi_backend_port']} check inter 1s\n")
        check = subprocess.run([self.executable, '-c', '-f', str(path)],
            capture_output=True, text=True, timeout=5)
        if check.returncode:
            raise RuntimeError(check.stdout + check.stderr)
        self.process = subprocess.Popen([self.executable, '-db', '-f', str(path)],
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        time.sleep(.15)
        if self.process.poll() is not None:
            raise RuntimeError('HAProxy failed to start')

    def close(self):
        if self.process and self.process.poll() is None:
            self.process.terminate()
            try:
                self.process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()


