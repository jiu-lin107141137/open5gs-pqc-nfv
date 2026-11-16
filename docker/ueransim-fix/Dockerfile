FROM ubuntu:22.04 AS build
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    ca-certificates git cmake make g++ libsctp-dev \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /src
# Pin the upstream tag's commit; no floating branch.
RUN git clone --depth 1 --branch v3.2.7 https://github.com/aligungr/UERANSIM.git . \
    && test "$(git rev-parse HEAD)" = "1d1e154f869260b5e98f6905827b1bd9b8663afc"
COPY docker/ueransim-fix/rereg-release.patch /tmp/rereg-release.patch
RUN git apply --check /tmp/rereg-release.patch && git apply /tmp/rereg-release.patch
COPY tests/ueransim/release-gate-test.cpp /tmp/release-gate-test.cpp
RUN g++ -std=c++17 -Wall -Wextra -Werror -I src/ue/nas/mm \
    /tmp/release-gate-test.cpp -o /tmp/release-gate-test && /tmp/release-gate-test
RUN cmake -S . -B build -DCMAKE_BUILD_TYPE=Release \
    && cmake --build build --target nr-ue nr-cli -j2

FROM ubuntu:22.04
ENV DEBIAN_FRONTEND=noninteractive
RUN apt-get update && apt-get install -y --no-install-recommends \
    libsctp1 libstdc++6 iproute2 \
    && rm -rf /var/lib/apt/lists/*
WORKDIR /UERANSIM
COPY --from=build /src/build/nr-ue /src/build/nr-cli /UERANSIM/
COPY --from=build /src/config /UERANSIM/config
COPY --from=build /src/LICENSE /UERANSIM/LICENSE
LABEL org.opencontainers.image.source="https://github.com/aligungr/UERANSIM" \
      org.opencontainers.image.revision="1d1e154f869260b5e98f6905827b1bd9b8663afc" \
      org.opencontainers.image.description="Local experiment patch: defer normal re-registration until RRC release"
ENTRYPOINT ["/UERANSIM/nr-ue"]
