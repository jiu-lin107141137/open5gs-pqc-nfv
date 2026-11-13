"""Blocking PQC HTTPS client; no node service dependencies or retries."""
import json
import socket
import time
from distributed_qkdn.common.http import read_http
from distributed_qkdn.common.transport import SocketEvidence

def request(identity, endpoint, method, target, payload=None, *, timing=None):
    """Independent SAE client: verifies KME identity; never retries delivery."""
    body = b'' if payload is None else json.dumps(payload, allow_nan=False).encode()
    packet = (f'{method} {target} HTTP/1.1\r\nHost: {endpoint["server_name"]}\r\n'
        f'Content-Type: application/json\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n').encode()+body
    setup_started = time.perf_counter()
    raw = socket.create_connection((endpoint['host'], endpoint['etsi_port']), timeout=25)
    try:
        with identity.context.wrap_socket(raw, server_hostname=endpoint['server_name']) as connection:
            evidence = identity.verify(SocketEvidence(connection))
            if evidence['peer'] != endpoint['id']:
                raise PermissionError('wrong KME identity')
            setup_finished = time.perf_counter()
            request_sent = time.perf_counter()
            connection.sendall(packet)
            start, _, data = read_http(connection, timeout=25)
            response_received = time.perf_counter()
            if timing is not None:
                timing.update(connection_setup_seconds=setup_finished-setup_started,
                              request_response_seconds=response_received-request_sent)
            return int(start.split(' ')[1]), json.loads(data), evidence
    finally:
        raw.close()
