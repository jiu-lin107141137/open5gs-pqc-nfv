"""Native PQC TLS with per-connection negotiated-policy checks.

Uses CPython's private message callback, feature-detected and fail-closed.
No keylog callback or raw handshake retention.
"""
import hashlib
import ssl
import subprocess
import weakref
from pathlib import Path

GROUP = 0x11EC
SIGNATURE = 0x0905


class TLSBlocked(RuntimeError):
    pass


def certificate_fingerprint(path: Path) -> str:
    result = subprocess.run(["openssl", "x509", "-in", str(path), "-text", "-noout"],
                            capture_output=True, text=True, timeout=10, check=True)
    lines = [line.strip() for line in result.stdout.splitlines()]
    signatures = [line.split(":", 1)[1].strip() for line in lines if line.startswith("Signature Algorithm:")]
    keys = [line.split(":", 1)[1].strip() for line in lines if line.startswith("Public Key Algorithm:")]
    if not signatures or not keys or any(x.upper() != "ML-DSA-65" for x in signatures + keys):
        raise TLSBlocked("certificate key and signature must both be ML-DSA-65")
    return hashlib.sha256(ssl.PEM_cert_to_DER_cert(path.read_text())).hexdigest()


def server_hello_group(data: bytes) -> int:
    """Parse only the authenticated ServerHello key_share group, not key bytes."""
    body = data[4:]
    if len(body) < 38:
        raise ValueError("truncated ServerHello")
    pos = 35 + body[34] + 3
    size = int.from_bytes(body[pos:pos+2], "big")
    pos += 2
    end = pos + size
    if end != len(body):
        raise ValueError("invalid ServerHello extensions")
    while pos + 4 <= end:
        kind = int.from_bytes(body[pos:pos+2], "big")
        length = int.from_bytes(body[pos+2:pos+4], "big")
        pos += 4
        if pos + length > end:
            raise ValueError("invalid extension")
        if kind == 51 and length >= 2:
            return int.from_bytes(body[pos:pos+2], "big")
        pos += length
    raise ValueError("no key_share")


class TLSIdentity:
    def __init__(self, certificate: Path, key: Path, ca: Path, peers: dict, server: bool,
                 profile: str = "pqc") -> None:
        if profile not in ("pqc", "classical"):
            raise TLSBlocked("unsupported TLS profile")
        if profile == "pqc":
            certificate_fingerprint(ca)
            certificate_fingerprint(certificate)
        self.profile = profile
        self.peers = {hashlib.sha256(ssl.PEM_cert_to_DER_cert(Path(cert).read_text())).hexdigest(): principal
                      for principal, cert in peers.items()}
        if len(self.peers) != len(peers):
            raise TLSBlocked("duplicate certificate identity")
        self.evidence = weakref.WeakKeyDictionary()
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER if server else ssl.PROTOCOL_TLS_CLIENT)
        context.minimum_version = context.maximum_version = ssl.TLSVersion.TLSv1_3
        context.verify_mode = ssl.CERT_REQUIRED
        context.load_verify_locations(str(ca))
        context.load_cert_chain(str(certificate), str(key))
        context.options |= ssl.OP_NO_TICKET
        if server:
            context.num_tickets = 0
        if not hasattr(context, "_msg_callback"):
            raise TLSBlocked("Python SSL handshake inspection unavailable")
        if profile == "pqc":
            context._msg_callback = self._message
        self.context = context

    def _message(self, connection, direction, version, content_type, message_type, data):
        if int(content_type) != 22:
            return
        evidence = self.evidence.setdefault(connection, {})
        try:
            if int(message_type) == 2:
                evidence["group"] = server_hello_group(data)
            elif int(message_type) == 15:
                evidence["signature_" + direction] = int.from_bytes(data[4:6], "big")
        except (ValueError, IndexError):
            evidence["invalid"] = True

    def verify(self, writer) -> dict:
        connection = writer.get_extra_info("ssl_object")
        if connection is None:
            raise TLSBlocked("TLS required; plaintext is forbidden")
        evidence = self.evidence.get(connection, {})
        if connection.version() != "TLSv1.3" or connection.session_reused:
            raise TLSBlocked("TLS 1.3 full mutual-authentication handshake required")
        if self.profile == "pqc" and (evidence.get("invalid")
                or evidence.get("group") != GROUP
                or evidence.get("signature_read") != SIGNATURE
                or evidence.get("signature_write") != SIGNATURE):
            raise TLSBlocked("negotiated TLS policy is not mutual X25519MLKEM768/ML-DSA-65")
        digest = hashlib.sha256(connection.getpeercert(binary_form=True)).hexdigest()
        principal = self.peers.get(digest)
        if principal is None:
            raise TLSBlocked("unregistered certificate identity")
        return {"peer": principal, "version": connection.version(),
                "group": "X25519MLKEM768" if self.profile == "pqc" else "classical",
                "peer_signature": "ML-DSA-65" if self.profile == "pqc" else "ECDSA P-256",
                "local_signature": "ML-DSA-65" if self.profile == "pqc" else "ECDSA P-256",
                "cipher": connection.cipher()[0], "peer_fingerprint_sha256": digest}
