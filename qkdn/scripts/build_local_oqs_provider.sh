#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
pqc_root="$PWD"
pqc_prefix="$pqc_root/.pqc-local"
pqc_headers="$pqc_root/.pqc-build/openssl-dev/usr/include"
pqc_commit=dfefe2db4bca998e497bbaa132340b4a5d50e80e
[ "$(git -C oqs-provider-dfefe2d rev-parse HEAD)" = "$pqc_commit" ]
[ -f "$pqc_headers/openssl/ssl.h" ]
pqc_common=(
  -DCMAKE_BUILD_TYPE=Release
  "-DCMAKE_INSTALL_PREFIX=$pqc_prefix"
  "-DOPENSSL_INCLUDE_DIR=$pqc_headers"
  -DOPENSSL_CRYPTO_LIBRARY=/usr/lib/x86_64-linux-gnu/libcrypto.so.3
  -DOPENSSL_SSL_LIBRARY=/usr/lib/x86_64-linux-gnu/libssl.so.3
  "-DCMAKE_C_FLAGS=-I$pqc_headers/x86_64-linux-gnu"
)
cmake -S liboqs-0.16.0 -B .pqc-build/liboqs -G Ninja "${pqc_common[@]}" \
  -DCMAKE_INSTALL_LIBDIR=lib -DBUILD_SHARED_LIBS=ON -DOQS_BUILD_ONLY_LIB=OFF
cmake --build .pqc-build/liboqs --parallel 4
cmake --install .pqc-build/liboqs
cmake -S oqs-provider-dfefe2d -B .pqc-build/oqs-provider -G Ninja "${pqc_common[@]}" \
  "-Dliboqs_DIR=$pqc_prefix/lib/cmake/liboqs" \
  "-DOPENSSL_MODULES_PATH=$pqc_prefix/lib/ossl-modules" \
  "-DCMAKE_INSTALL_RPATH=$pqc_prefix/lib" -DBUILD_TESTING=ON
cmake --build .pqc-build/oqs-provider --parallel 4
cmake --install .pqc-build/oqs-provider
cat > "$pqc_prefix/openssl-oqs.cnf" <<CONF
openssl_conf = openssl_init
config_diagnostics = 1
[openssl_init]
providers = provider_sect
[provider_sect]
default = default_sect
oqsprovider = oqsprovider_sect
[default_sect]
activate = 1
[oqsprovider_sect]
module = $pqc_prefix/lib/ossl-modules/oqsprovider.so
activate = 1
CONF
