#!/usr/bin/env python3
"""HTTP/2 over TLS test server for the libcurl stall reproducer.

It holds the responses until K requests are complete on a connection and then
sends them together, so that several HTTP/2 responses reach the client in one
burst, as UDM did on VM A (POST 201 and GET 200 within ~50 us).

modes:
  one-record   all responses in a single TLS record (one sendall)
  multi-record one TLS record per response, corked into one TCP segment
  immediate    reply as soon as each request completes (control)
order: fwd (arrival order) or rev (last request answered first)
"""
import random
import select
import socket
import time
import ssl
import sys
import threading

import h2.config
import h2.connection
import h2.events

PORT, CERT, KEY, K, MODE, ORDER, BODY = (
    int(sys.argv[1]), sys.argv[2], sys.argv[3], int(sys.argv[4]),
    sys.argv[5], sys.argv[6], int(sys.argv[7]))
# FRAMES=1: every HTTP/2 frame in its own TLS record and send() call, like
# Open5GS nghttp2-server (one SSL_write per nghttp2_session_mem_send chunk).
FRAMES = len(sys.argv) > 8 and sys.argv[8] == '1'
HOLD_MS = float(sys.argv[9]) if len(sys.argv) > 9 else 0.0
TCP_CORK = getattr(socket, 'TCP_CORK', 3)


def handle(raw):
    ctx_sock = raw
    conn = h2.connection.H2Connection(
        h2.config.H2Configuration(client_side=False, header_encoding='utf-8'))
    conn.initiate_connection()
    ctx_sock.sendall(conn.data_to_send())
    ready = []
    body = (b'{"pad":"' + b'x' * max(0, BODY - 10) + b'"}')

    def respond(sid, status):
        conn.send_headers(sid, [(':status', status),
                                ('content-type', 'application/json'),
                                ('content-length', str(len(body)))])
        if FRAMES:
            ctx_sock.sendall(conn.data_to_send())
        step = conn.max_outbound_frame_size
        for off in range(0, len(body), step):
            conn.send_data(sid, body[off:off + step],
                           end_stream=off + step >= len(body))
            if FRAMES:
                ctx_sock.sendall(conn.data_to_send())

    def flush_batch(batch):
        if HOLD_MS:
            time.sleep(HOLD_MS / 1000.0)
        if ORDER == 'rev':
            batch = list(reversed(batch))
        if MODE == 'one-record':
            for sid, st in batch:
                respond(sid, st)
            ctx_sock.sendall(conn.data_to_send())
        else:
            raw_tcp = ctx_sock
            raw_tcp.setsockopt(socket.IPPROTO_TCP, TCP_CORK, 1)
            for sid, st in batch:
                respond(sid, st)
                ctx_sock.sendall(conn.data_to_send())
            raw_tcp.setsockopt(socket.IPPROTO_TCP, TCP_CORK, 0)

    due = []   # random mode: [due_time, sid, status]
    while True:
        if MODE == 'random':
            if due:
                wait = max(0.0, min(d[0] for d in due) - time.monotonic())
            else:
                wait = None
            if ctx_sock.pending() == 0:
                r, _, _ = select.select([ctx_sock], [], [], wait)
            else:
                r = [ctx_sock]
            now = time.monotonic()
            go = [d for d in due if d[0] <= now]
            if go:
                for d in go:
                    due.remove(d)
                    respond(d[1], d[2])
                ctx_sock.sendall(conn.data_to_send())
            if not r:
                continue
        try:
            data = ctx_sock.recv(65535)
        except (ssl.SSLError, OSError):
            break
        if not data:
            break
        try:
            events = conn.receive_data(data)
        except Exception as exc:  # protocol error: drop connection
            print('h2 error', exc, flush=True)
            break
        for ev in events:
            if isinstance(ev, h2.events.RequestReceived):
                hdr = dict(ev.headers)
                st = '201' if hdr.get(':method') == 'POST' else '200'
                # "-99" = the client's kick request: answer at once, unbatched
                kick = hdr.get(':path', '').endswith('-99')
                ready.append([ev.stream_id, st, False, kick])
            elif isinstance(ev, h2.events.StreamEnded):
                for r in ready:
                    if r[0] == ev.stream_id:
                        r[2] = True
            elif isinstance(ev, h2.events.DataReceived):
                conn.acknowledge_received_data(
                    ev.flow_controlled_length, ev.stream_id)
        for r in [r for r in ready if r[2] and r[3]]:
            respond(r[0], r[1])
            ready.remove(r)
        done = [r for r in ready if r[2]]
        if MODE == 'random':
            for r in done:
                due.append([time.monotonic() + random.uniform(0, 0.004),
                            r[0], r[1]])
                ready.remove(r)
        elif MODE == 'immediate':
            for r in done:
                respond(r[0], r[1])
                ready.remove(r)
        elif len(done) >= K:
            batch = [(r[0], r[1]) for r in done[:K]]
            for r in done[:K]:
                ready.remove(r)
            flush_batch(batch)
            continue
        out = conn.data_to_send()
        if out:
            ctx_sock.sendall(out)
    try:
        ctx_sock.close()
    except OSError:
        pass


def main():
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.load_cert_chain(CERT, KEY)
    ctx.set_alpn_protocols(['h2'])
    lsock = socket.socket()
    lsock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    lsock.bind(('127.0.0.1', PORT))
    lsock.listen(16)
    print('listening', PORT, MODE, ORDER, 'K=%d' % K, flush=True)
    while True:
        s, _ = lsock.accept()
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        try:
            ts = ctx.wrap_socket(s, server_side=True)
        except ssl.SSLError as exc:
            print('tls error', exc, flush=True)
            s.close()
            continue
        threading.Thread(target=handle, args=(ts,), daemon=True).start()


main()
