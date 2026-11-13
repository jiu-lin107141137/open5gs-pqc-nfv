FROM ubuntu:24.04 AS builder
ARG OPENSSL_VERSION=3.5.8
ARG PYTHON_VERSION=3.12.16
RUN apt-get update && apt-get install -y --no-install-recommends \
    build-essential perl curl ca-certificates xz-utils zlib1g-dev libffi-dev \
    libsqlite3-dev libbz2-dev liblzma-dev libreadline-dev uuid-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /tmp/build
RUN curl -fsSL "https://www.openssl.org/source/openssl-${OPENSSL_VERSION}.tar.gz" -o openssl.tar.gz \
    && tar -xzf openssl.tar.gz \
    && cd "openssl-${OPENSSL_VERSION}" \
    && ./config --prefix=/opt/openssl --openssldir=/etc/ssl --libdir=lib shared \
    && make -j2 && make install_sw
RUN curl -fsSL "https://www.python.org/ftp/python/${PYTHON_VERSION}/Python-${PYTHON_VERSION}.tar.xz" -o python.tar.xz \
    && tar -xf python.tar.xz \
    && cd "Python-${PYTHON_VERSION}" \
    && ./configure --prefix=/opt/python --with-openssl=/opt/openssl --with-openssl-rpath=auto --with-ensurepip=no \
    && make -j2 && make install

FROM ubuntu:24.04
RUN apt-get update && apt-get install -y --no-install-recommends \
    haproxy ca-certificates zlib1g libffi8 libsqlite3-0 libbz2-1.0 liblzma5 libreadline8t64 libuuid1 \
    && rm -rf /var/lib/apt/lists/*
COPY --from=builder /opt/openssl /opt/openssl
COPY --from=builder /opt/python /opt/python
ENV PATH=/opt/python/bin:/opt/openssl/bin:$PATH LD_LIBRARY_PATH=/opt/openssl/lib
# Fail the build rather than silently weakening the transport policy.
RUN python3 -c "import ssl, sqlite3; assert ssl.OPENSSL_VERSION_INFO >= (3,5), ssl.OPENSSL_VERSION" \
    && openssl genpkey -algorithm ML-DSA-65 -out /tmp/check.key \
    && rm /tmp/check.key
ENV QKDN_PYTHON=/opt/python/bin/python3 QKDN_STATE_DIR=/state
WORKDIR /bundle
ENTRYPOINT ["bash", "/bundle/run.sh"]
