# Reproducer for the libcurl HTTP/2 + OpenSSL read-ahead stall
# (docs/QKD-PERFORMANCE-INTEGRATION.md 3.1.3). Not part of the NF images.
#   docker build -t curl-h2-repro:local tests/sbi-curl-stall
#   docker run --rm curl-h2-repro:local /repro/run-forced.sh
FROM debian:trixie
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential pkg-config libssl-dev libnghttp2-dev zlib1g-dev \
    python3 python3-h2 openssl ca-certificates curl \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN set -e; \
    printf '%s  %s\n' \
      a21e20476e39eca5a4fc5cfb00acf84bbc1f5d8443ec3853ad14c26b3c85b970 curl-8.16.0.tar.gz \
      e3de77cfa6367083c776a26647fc9f633b538c06c3baa73d931a252ac8f72b49 curl-8.23.0.tar.gz \
      > SHA256SUMS; \
    for v in 8.16.0 8.23.0; do curl -fsSLO https://curl.se/download/curl-$v.tar.gz; done; \
    sha256sum -c SHA256SUMS; \
    for v in 8.16.0 8.23.0; do \
      tar xzf curl-$v.tar.gz && cd curl-$v && \
      ./configure --prefix=/opt/curl-$v --with-openssl --with-nghttp2 \
        --without-libpsl --without-libidn2 --disable-ldap --without-brotli \
        --without-zstd --without-librtmp --without-libssh2 --disable-docs \
        >/dev/null && \
      make -j"$(nproc)" >/dev/null && make install >/dev/null && cd ..; \
    done
COPY forced.c stress.c server.py run-forced.sh /repro/
WORKDIR /repro
RUN set -e; for v in 8.16.0 8.23.0; do \
      gcc -O2 -Wall -o forced-$v forced.c -I/opt/curl-$v/include \
        -L/opt/curl-$v/lib -Wl,-rpath,/opt/curl-$v/lib -lcurl -lssl; \
      gcc -O2 -Wall -o stress-$v stress.c -I/opt/curl-$v/include \
        -L/opt/curl-$v/lib -Wl,-rpath,/opt/curl-$v/lib -lcurl; \
    done; chmod +x run-forced.sh
