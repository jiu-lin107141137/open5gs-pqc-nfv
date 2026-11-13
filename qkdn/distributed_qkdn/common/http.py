"""Bounded HTTP framing shared by HTTPS servers and SAE clients."""
import time

def reject(value):
    raise ValueError('nonfinite JSON')


def read_http(connection, timeout=5):
    deadline = time.monotonic()+timeout
    def exact(size):
        result = bytearray()
        while len(result) < size:
            remaining = deadline-time.monotonic()
            if remaining <= 0:
                raise TimeoutError('HTTP deadline')
            connection.settimeout(remaining)
            block = connection.recv(size-len(result))
            if not block:
                raise ConnectionError('incomplete HTTP message')
            result.extend(block)
        return result
    header = bytearray()
    while not header.endswith(b'\r\n\r\n'):
        if len(header) >= 8192:
            raise ValueError('HTTP headers too large')
        header.extend(exact(1))
    lines = header.decode('ascii').split('\r\n')
    fields = {}
    for line in lines[1:-2]:
        name, value = line.split(':', 1)
        if not name or any(c not in "!#$%&'*+-.^_`|~0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz" for c in name):
            raise ValueError('invalid HTTP header name')
        name = name.lower()
        if name in fields:
            raise ValueError('duplicate HTTP header')
        fields[name] = value.strip()
    if 'transfer-encoding' in fields:
        raise ValueError('chunked encoding unsupported')
    length = fields.get('content-length', '0')
    if not length.isdigit() or len(length) > 6 or int(length) > 16384:
        raise ValueError('invalid content length')
    return lines[0], fields, bytes(exact(int(length)))


