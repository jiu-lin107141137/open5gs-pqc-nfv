from pathlib import Path

CONFIG_DIR = Path("configs/basic")

NFS = [
    "nrf", "amf", "smf", "ausf", "udm",
    "udr", "pcf", "nssf", "bsf"
]

for nf in NFS:
    path = CONFIG_DIR / f"{nf}.yaml"
    if not path.exists():
        raise FileNotFoundError(path)

    content = path.read_text()

    if "\n  default:\n    tls:" in content:
        raise RuntimeError(f"TLS already configured: {path}")

    tls_config = f"""  default:
    tls:
      server:
        scheme: https
        private_key: /etc/open5gs/tls/{nf}.key
        cert: /etc/open5gs/tls/{nf}.crt
      client:
        scheme: https
        cacert: /etc/open5gs/tls/ca.crt
"""

    anchor = f"{nf}:\n"
    if content.count(anchor) != 1:
        raise RuntimeError(f"Unexpected NF structure: {path}")

    content = content.replace(
        anchor,
        anchor + tls_config,
        1
    )

    content = content.replace(
        "port: 80",
        "port: 443"
    )

    content = content.replace(
        "http://nrf.open5gs.org:80",
        "https://nrf.open5gs.org:443"
    )

    path.write_text(content)
    print(f"Updated {path}")

