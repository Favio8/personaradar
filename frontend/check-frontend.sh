#!/bin/sh
set -eu

html=$(wget -qO- http://127.0.0.1/)
script=$(printf '%s\n' "$html" | sed -n 's/.*<script[^>]*src="\([^"]*\)".*/\1/p' | head -n 1)
style=$(printf '%s\n' "$html" | sed -n 's/.*<link[^>]*href="\([^"]*\.css\)".*/\1/p' | head -n 1)

for asset in "$script" "$style"; do
    case "$asset" in
        /assets/*.js|/assets/*.css) ;;
        *) exit 1 ;;
    esac
    wget -qO /dev/null "http://127.0.0.1$asset"
done
