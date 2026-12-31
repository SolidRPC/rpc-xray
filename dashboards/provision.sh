#!/bin/sh
set -eu
uid=${1:?Usage: sh provision.sh DATASOURCE_UID OUTPUT_DIRECTORY}
dest=${2:?Missing output directory}
case "$uid" in *[!a-zA-Z0-9_-]*) echo "Invalid datasource UID" >&2; exit 1 ;; esac
src=$(CDPATH= cd -- "$(dirname "$0")" && pwd)
mkdir -p "$dest"
if [ "$(CDPATH= cd -- "$dest" && pwd -P)" = "$src" ]; then
  echo "Use a separate output directory" >&2
  exit 1
fi
for file in rpc-xray.json rpc-xray-errors.json; do
  sed -e '/^  "__inputs": \[$/,/^  \],$/d' -e 's/"${DS_PROMETHEUS}"/"'"$uid"'"/g' "$src/$file" > "$dest/$file.tmp"
  mv "$dest/$file.tmp" "$dest/$file"
done
