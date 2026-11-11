# syntax=docker/dockerfile:1

FROM open5gs-pqc-deps:openssl35

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y \
    libsctp1 \
    libgnutls30 \
    libgcrypt20 \
    libtalloc2 \
    libnghttp2-14 \
    libmicrohttpd12 \
    libyaml-0-2 \
    libmongoc-1.0-0 \
    libbson-1.0-0 \
    libidn12 \
    ethtool \
    && rm -rf /var/lib/apt/lists/*

RUN ldconfig
