#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")"
exec ./src/iphone_driver.py studio "$@"
