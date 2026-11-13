from types import SimpleNamespace

from distributed_qkdn.clients.sae import client


def test_request_latency_excludes_connection_handshake_and_close(monkeypatch):
    clock = {'now': 0}
    events = []
    class Connection:
        def __enter__(self): return self
        def __exit__(self, *args): clock['now'] += 100
        def sendall(self, packet):
            events.append('send')
            assert b'POST /keys HTTP/1.1' in packet
            clock['now'] += 4
        def close(self): clock['now'] += 100
    connection = Connection()
    def connect(*args, **kwargs):
        clock['now'] += 10
        return connection
    def wrap(*args, **kwargs):
        events.append('handshake')
        clock['now'] += 20
        return connection
    def verify(*args):
        events.append('verify')
        clock['now'] += 30
        return {'peer': 'A'}
    def read(*args, **kwargs):
        events.append('complete_response')
        clock['now'] += 6
        return 'HTTP/1.1 200 OK', {}, b'{"keys":[]}'
    monkeypatch.setattr(client.socket, 'create_connection', connect)
    monkeypatch.setattr(client, 'SocketEvidence', lambda connection: connection)
    monkeypatch.setattr(client, 'read_http', read)
    monkeypatch.setattr(client.time, 'perf_counter', lambda: clock['now'])
    identity = SimpleNamespace(context=SimpleNamespace(wrap_socket=wrap), verify=verify)
    endpoint = {'id': 'A', 'host': 'node-a', 'etsi_port': 19611, 'server_name': 'node-a'}
    timing = {}
    code, result, _ = client.request(identity, endpoint, 'POST', '/keys', {}, timing=timing)
    assert code == 200 and result == {'keys': []}
    assert timing == {'connection_setup_seconds': 60, 'request_response_seconds': 10}
    assert events == ['handshake', 'verify', 'send', 'complete_response']
    # Existing callers still receive the same three values without opting in.
    assert len(client.request(identity, endpoint, 'POST', '/keys')) == 3
