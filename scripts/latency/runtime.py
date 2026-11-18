"""VM B runtime adapters: UERANSIM CLI over UDP, Docker, environment and
resource monitoring.  Everything here touches the host; pure logic lives in
core.py so it can be unit-tested without Docker.
"""
from __future__ import annotations

import ctypes
import glob
import json
import os
import queue
import re
import socket
import struct
import subprocess
import threading
import time
from pathlib import Path

CLONE_NEWNET = 0x40000000
UERANSIM_VERSION = (3, 2, 7)
CLI_COMMAND, CLI_ERROR, CLI_RESULT = 4, 2, 3

_libc = ctypes.CDLL('libc.so.6', use_errno=True)


def run(*args, timeout=15, check=True):
    p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                       text=True, timeout=timeout)
    if check and p.returncode:
        raise RuntimeError(f'{args}: exit {p.returncode}\n{p.stdout}')
    return p.stdout


def utc_iso(wall: float) -> str:
    import datetime
    return datetime.datetime.fromtimestamp(wall, datetime.timezone.utc).isoformat()


# --------------------------------------------------------------------------
# UERANSIM CLI (protocol from src/lib/app/cli_base.cpp, v3.2.7)
# --------------------------------------------------------------------------
def _encode(node: str, value: str) -> bytes:
    n, v = node.encode(), value.encode()
    return bytes([*UERANSIM_VERSION, CLI_COMMAND]) + struct.pack('>I', len(n)) + n + \
        struct.pack('>I', len(v)) + v


def _decode(buf: bytes):
    if len(buf) < 12 or tuple(buf[:3]) != UERANSIM_VERSION:
        raise ValueError('bad CLI reply')
    mtype = buf[3]
    ln = struct.unpack('>I', buf[4:8])[0]
    off = 8 + ln
    lv = struct.unpack('>I', buf[off:off + 4])[0]
    return mtype, buf[off + 4:off + 4 + lv].decode(errors='replace')


class UeCli:
    """UDP CLI client living in the UE container's network namespace.

    Sockets are created after setns() into the container netns, then the
    thread returns to the host netns; sockets keep their namespace.  This
    avoids one `docker exec` per command (tens of ms and CPU contention).

    send(): non-blocking, one socket per UE node; replies are collected by a
    background thread into `replies` as (node, recv_mono, ok, text).
    command(): synchronous helper (preflight/teardown only).
    """

    def __init__(self, container_pid: int):
        self.pid = container_pid
        self.port = self._read_port()
        self.node_order = self.nodes()
        self.socks = {}
        self.sync = self._make_sockets(1)[0]
        self.lock = threading.Lock()
        self.replies: queue.Queue = queue.Queue()
        self._stop = threading.Event()
        self._rx = None

    def _make_sockets(self, n):
        host_ns = os.open('/proc/self/ns/net', os.O_RDONLY)
        ue_ns = os.open(f'/proc/{self.pid}/ns/net', os.O_RDONLY)
        out = []
        try:
            if _libc.setns(ue_ns, CLONE_NEWNET) != 0:
                raise OSError(ctypes.get_errno(), 'setns(ue) failed')
            try:
                for _ in range(n):
                    so = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                    so.connect(('127.0.0.1', self.port))
                    out.append(so)
            finally:
                if _libc.setns(host_ns, CLONE_NEWNET) != 0:
                    raise OSError(ctypes.get_errno(), 'setns(host) failed')
        finally:
            os.close(host_ns)
            os.close(ue_ns)
        return out

    def _read_port(self) -> int:
        files = glob.glob(f'/proc/{self.pid}/root/tmp/UERANSIM.proc-table/*')
        for f in files:
            parts = Path(f).read_text().split()
            if len(parts) >= 5:
                return int(parts[4])
        raise RuntimeError('UERANSIM proc-table not found in UE container')

    def nodes(self) -> list[str]:
        """Node names in proc-table order == nr-ue start order (same
        ConcurrentMap iteration as the -t start loop)."""
        for f in glob.glob(f'/proc/{self.pid}/root/tmp/UERANSIM.proc-table/*'):
            p = Path(f).read_text().split()
            return p[6:6 + int(p[5])]
        return []

    def open_async(self, nodes):
        for node, so in zip(nodes, self._make_sockets(len(nodes))):
            so.setblocking(False)
            self.socks[node] = so
        self._rx = threading.Thread(target=self._recv_loop, daemon=True)
        self._rx.start()

    def _recv_loop(self):
        import selectors
        sel = selectors.DefaultSelector()
        for node, so in self.socks.items():
            sel.register(so, selectors.EVENT_READ, node)
        while not self._stop.is_set():
            for key, _ in sel.select(timeout=0.2):
                try:
                    buf = key.fileobj.recv(65536)
                except OSError:
                    continue
                t = time.monotonic()
                try:
                    mtype, text = _decode(buf)
                except ValueError:
                    mtype, text = -1, 'undecodable reply'
                self.replies.put((key.data, t, mtype == CLI_RESULT, text))

    def send(self, node: str, cmd: str):
        """Non-blocking; returns (send_wall, send_mono)."""
        sw, sm = time.time(), time.monotonic()
        self.socks[node].send(_encode(node, cmd))
        return sw, sm

    def close(self):
        self._stop.set()
        if self._rx:
            self._rx.join(2)

    def command(self, node: str, cmd: str, timeout=2.0):
        """Synchronous. Returns (ok, text, send_wall, send_mono, reply_mono)."""
        with self.lock:
            self.sync.settimeout(timeout)
            send_wall, send_mono = time.time(), time.monotonic()
            self.sync.send(_encode(node, cmd))
            try:
                mtype, text = _decode(self.sync.recv(65536))
            except socket.timeout:
                return False, 'cli timeout', send_wall, send_mono, None
            return mtype == CLI_RESULT, text, send_wall, send_mono, time.monotonic()


def proc_table_mtime(pid: int) -> float:
    files = glob.glob(f'/proc/{pid}/root/tmp/UERANSIM.proc-table/*')
    if not files:
        raise RuntimeError('proc-table missing')
    return os.stat(files[0]).st_mtime


# --------------------------------------------------------------------------
# Docker helpers
# --------------------------------------------------------------------------
def inspect(name: str) -> dict:
    return json.loads(run('docker', 'inspect', name))[0]


def container_state(name: str) -> dict:
    try:
        return inspect(name)['State']
    except RuntimeError:
        return {}


class LogFollower(threading.Thread):
    """`docker logs -f -t` -> raw file + queue of lines."""

    def __init__(self, container: str, raw_path: Path, since: str | None = None):
        super().__init__(daemon=True)
        args = ['docker', 'logs', '-f', '-t']
        if since:
            args += ['--since', since]
        self.proc = subprocess.Popen(args + [container], stdout=subprocess.PIPE,
                                     stderr=subprocess.STDOUT, text=True, bufsize=1)
        self.raw = open(raw_path, 'a', buffering=1)
        self.q: queue.Queue[str] = queue.Queue()

    def run(self):
        for line in self.proc.stdout:
            self.raw.write(line)
            self.q.put(line.rstrip('\n'))
        self.raw.flush()

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try:
                self.proc.wait(5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        self.join(5)
        self.raw.close()


# --------------------------------------------------------------------------
# Environment checks
# --------------------------------------------------------------------------
def iface_ipv4(dev: str) -> list[str]:
    out = run('ip', '-4', '-o', 'addr', 'show', 'dev', dev, check=False)
    return re.findall(r'inet (\S+)', out)


def journal_anomalies(since_wall: float) -> list[str]:
    since = time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(since_wall))
    out = run('journalctl', '--since', since, '--no-pager', '-o', 'short-iso', check=False,
              timeout=30)
    hits = []
    for line in out.splitlines():
        if 'Clock change detected' in line or "reason 'sleeping'" in line or \
                'PM: suspend' in line:
            hits.append(line.strip())
    return hits


class EnvMonitor:
    """Cheap periodic checks; returns a list of anomaly strings."""

    def __init__(self, ens: str, ens_ip: str, bridge: str, bridge_ip: str,
                 containers: list[str], drift_limit_s: float = 0.5):
        self.ens, self.ens_ip = ens, ens_ip
        self.bridge, self.bridge_ip = bridge, bridge_ip
        self.containers = containers
        self.offset0 = time.time() - time.monotonic()
        self.drift_limit = drift_limit_s

    def check(self, extra_procs: dict | None = None) -> list[str]:
        bad = []
        if not any(a.startswith(self.ens_ip + '/') for a in iface_ipv4(self.ens)):
            bad.append(f'{self.ens} lost {self.ens_ip}')
        if not any(a.startswith(self.bridge_ip + '/') for a in iface_ipv4(self.bridge)):
            bad.append(f'{self.bridge} lost {self.bridge_ip}')
        drift = (time.time() - time.monotonic()) - self.offset0
        if abs(drift) > self.drift_limit:
            bad.append(f'wall/monotonic drift {drift:.3f}s (clock jump or suspend)')
        for c in self.containers:
            st = container_state(c)
            if not st.get('Running'):
                bad.append(f'container {c} not running (exit {st.get("ExitCode")})')
        for name, proc in (extra_procs or {}).items():
            if proc is not None and proc.poll() is not None:
                bad.append(f'{name} exited ({proc.returncode})')
        return bad


# --------------------------------------------------------------------------
# Resource sampling (VM B)
# --------------------------------------------------------------------------
def _cpu_totals():
    f = Path('/proc/stat').read_text().split('\n')[0].split()[1:]
    v = list(map(int, f))
    idle = v[3] + v[4]
    return sum(v), idle


def _proc_cpu(pid: int | None):
    if not pid:
        return None
    try:
        s = Path(f'/proc/{pid}/stat').read_text().rsplit(')', 1)[1].split()
        return int(s[11]) + int(s[12])  # utime + stime (ticks)
    except (FileNotFoundError, IndexError):
        return None


class ResourceSampler(threading.Thread):
    def __init__(self, path: Path, pids: dict, period=1.0):
        super().__init__(daemon=True)
        self.path, self.pids, self.period = path, pids, period
        self.stop_evt = threading.Event()
        self.max_cpu = 0.0

    def run(self):
        hz = os.sysconf('SC_CLK_TCK')
        ncpu = os.cpu_count() or 1
        with open(self.path, 'w', buffering=1) as f:
            names = sorted(self.pids)
            f.write('utc,cpu_busy_pct,load1,mem_available_mb,' +
                    ','.join(f'{n}_cpu_pct_of_one_core' for n in names) + '\n')
            prev_t, prev_i = _cpu_totals()
            prev_p = {n: _proc_cpu(self.pids[n]) for n in names}
            prev_m = time.monotonic()
            while not self.stop_evt.wait(self.period):
                t, i = _cpu_totals()
                now = time.monotonic()
                busy = 100.0 * (1 - (i - prev_i) / max(1, t - prev_t))
                self.max_cpu = max(self.max_cpu, busy)
                load1 = Path('/proc/loadavg').read_text().split()[0]
                mem = re.search(r'MemAvailable:\s+(\d+)', Path('/proc/meminfo').read_text())
                cols = []
                for n in names:
                    c = _proc_cpu(self.pids[n])
                    if c is None or prev_p[n] is None:
                        cols.append('')
                    else:
                        cols.append(f'{100.0 * (c - prev_p[n]) / hz / (now - prev_m):.1f}')
                    prev_p[n] = c
                f.write(f'{utc_iso(time.time())},{busy:.1f},{load1},'
                        f'{int(mem.group(1)) // 1024 if mem else ""},' + ','.join(cols) + '\n')
                prev_t, prev_i, prev_m = t, i, now
        _ = ncpu

    def stop(self):
        self.stop_evt.set()
        self.join(5)
