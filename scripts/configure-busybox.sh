#!/usr/bin/env bash
set -euo pipefail

if [[ $# -ne 2 ]]; then
    echo "Usage: $0 <busybox-source-dir> <config-file>" >&2
    exit 2
fi

source_dir="$1"
config_template="$2"
if [[ ! -d "$source_dir" ]]; then
    echo "BusyBox source directory does not exist: $source_dir" >&2
    exit 1
fi
if [[ ! -f "$config_template" ]]; then
    echo "BusyBox configuration does not exist: $config_template" >&2
    exit 1
fi

cp -- "$config_template" "$source_dir/.config"
make -C "$source_dir" silentoldconfig

config="$source_dir/.config"
if ! grep -Fxq 'CONFIG_STATIC=y' "$config"; then
    echo "BusyBox configuration is not static" >&2
    exit 1
fi
for symbol in \
    CONFIG_SSL_CLIENT \
    CONFIG_TLS \
    CONFIG_FEATURE_WGET_HTTPS \
    CONFIG_FEATURE_WGET_OPENSSL; do
    if grep -Eq "^${symbol}=(y|m)$" "$config"; then
        echo "BusyBox security policy unexpectedly enables $symbol" >&2
        exit 1
    fi
done
