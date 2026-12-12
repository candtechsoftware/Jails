#!/bin/sh
set -e
cd "$(dirname "$0")"
jai build.jai - -install
