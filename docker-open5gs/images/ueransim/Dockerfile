FROM ubuntu:22.04 AS builder

ARG DEBIAN_FRONTEND=noninteractive
ARG UERANSIM_VERSION=v3.2.7

RUN apt-get update && apt-get install -y --no-install-recommends \
        ca-certificates cmake g++ git libsctp-dev lksctp-tools make \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src
RUN git clone --depth 1 --branch "${UERANSIM_VERSION}" \
        https://github.com/aligungr/UERANSIM.git UERANSIM
WORKDIR /src/UERANSIM
RUN make -j2

FROM ubuntu:22.04
ARG DEBIAN_FRONTEND=noninteractive

RUN apt-get update && apt-get install -y --no-install-recommends \
        iproute2 iputils-ping libyaml-cpp0.7 lksctp-tools \
    && rm -rf /var/lib/apt/lists/*

COPY --from=builder /src/UERANSIM/build /UERANSIM/build
COPY --from=builder /src/UERANSIM/config /UERANSIM/config
WORKDIR /UERANSIM
