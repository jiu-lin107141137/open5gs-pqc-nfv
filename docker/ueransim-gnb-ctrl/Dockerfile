# Control-experiment gNB: UERANSIM v3.2.7 nr-gnb built from source.
# Same binary for both arms; SCTP_NODELAY only when UERANSIM_SCTP_NODELAY=1.
# Trial/diagnostic use only; formal runs keep ghcr.io/borjis131/gnb:v3.2.7.
FROM ubuntu:22.04 AS build
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git cmake make g++ libsctp-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
RUN git clone --depth 1 --branch v3.2.7 https://github.com/aligungr/UERANSIM.git . \
    && test "$(git rev-parse HEAD)" = "1d1e154f869260b5e98f6905827b1bd9b8663afc"
COPY docker/ueransim-gnb-ctrl/gnb-sctp-nodelay-ctrl.patch /tmp/ctrl.patch
RUN git apply --check /tmp/ctrl.patch && git apply /tmp/ctrl.patch
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
    && cmake --build build --target nr-gnb -j2

FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    libsctp1 libstdc++6 iproute2 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /UERANSIM
COPY --from=build /src/build/nr-gnb /UERANSIM/
COPY --from=build /src/config /UERANSIM/config
COPY --from=build /src/LICENSE /UERANSIM/LICENSE
LABEL org.opencontainers.image.source="https://github.com/aligungr/UERANSIM" \
      org.opencontainers.image.revision="1d1e154f869260b5e98f6905827b1bd9b8663afc" \
      org.opencontainers.image.description="Control experiment: env UERANSIM_SCTP_NODELAY=1 enables SCTP_NODELAY on the NGAP client socket"
ENTRYPOINT ["/UERANSIM/nr-gnb"]
