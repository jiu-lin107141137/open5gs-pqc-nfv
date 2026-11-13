"""Launch a localhost deployment; supervise processes, not simulation events."""
import argparse
import threading
import subprocess
import os
from pathlib import Path
import signal
import sys
from distributed_qkdn.config import load


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--config', required=True)
    parser.add_argument('--state-dir', default='.distributed-state')
    args = parser.parse_args()
    config = load(args.config)
    if any(e['host'] != '127.0.0.1' or e['bind'] != '127.0.0.1'
           for e in [config['controller'], *config['nodes']]):
        parser.error('local launcher requires loopback endpoints; launch remote services individually')
    env = dict(os.environ)
    env.setdefault('OPENSSL_CONF', str(Path(__file__).resolve().parents[1] / 'config/openssl.cnf'))
    stopped = threading.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stopped.set())
    children = []
    try:
        for module, command in [('distributed_qkdn.manager', []), *[('distributed_qkdn.node', ['--node-id', n['id']]) for n in config['nodes']]]:
            children.append(subprocess.Popen([sys.executable, '-m', module, *command,
                '--config', str(Path(args.config).resolve()), '--state-dir', args.state_dir], env=env))
        while not stopped.wait(.2):
            if any(child.poll() is not None for child in children):
                raise RuntimeError('deployment process exited; shutting down remaining services')
    finally:
        for child in reversed(children):
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=8)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == '__main__':
    main()
