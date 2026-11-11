# syntax=docker/dockerfile:1

FROM ubuntu:22.04

ENV DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y \
    build-essential \
    ca-certificates \
    curl \
    perl \
    pkg-config \
    zlib1g-dev \
    libnghttp2-dev \
    libpsl-dev \
    && rm -rf /var/lib/apt/lists/*

# --------------------------------------------------
# OpenSSL 3.5
# --------------------------------------------------

ARG OPENSSL_VERSION=3.5.4

WORKDIR /tmp

RUN curl -fLO \
    https://github.com/openssl/openssl/releases/download/openssl-${OPENSSL_VERSION}/openssl-${OPENSSL_VERSION}.tar.gz \
    && tar -xzf openssl-${OPENSSL_VERSION}.tar.gz \
    && cd openssl-${OPENSSL_VERSION} \
    && ./Configure \
        --prefix=/opt/openssl-pqc \
        --openssldir=/opt/openssl-pqc/ssl \
        shared \
    && make -j "$(nproc)" \
    && make install_sw

ENV PATH="/opt/openssl-pqc/bin:${PATH}"
ENV LD_LIBRARY_PATH="/opt/openssl-pqc/lib64:/opt/openssl-pqc/lib"

# --------------------------------------------------
# libcurl with OpenSSL backend
# --------------------------------------------------

ARG CURL_VERSION=8.16.0

WORKDIR /tmp

RUN curl -fLO \
    https://curl.se/download/curl-${CURL_VERSION}.tar.gz \
    && tar -xzf curl-${CURL_VERSION}.tar.gz \
    && cd curl-${CURL_VERSION} \
    && PKG_CONFIG_PATH=/opt/openssl-pqc/lib64/pkgconfig:/opt/openssl-pqc/lib/pkgconfig \
       ./configure \
        --prefix=/opt/curl-pqc \
        --with-openssl=/opt/openssl-pqc \
        --with-nghttp2 \
        --without-libidn2 \
    && make -j "$(nproc)" \
    && make install

ENV PATH="/opt/curl-pqc/bin:${PATH}"
ENV PKG_CONFIG_PATH="/opt/curl-pqc/lib/pkgconfig:/opt/openssl-pqc/lib64/pkgconfig:/opt/openssl-pqc/lib/pkgconfig:${PKG_CONFIG_PATH}"

RUN printf '%s\n' \
    /opt/openssl-pqc/lib64 \
    /opt/openssl-pqc/lib \
    /opt/curl-pqc/lib \
    > /etc/ld.so.conf.d/pqc.conf \
    && ldconfig

WORKDIR /
