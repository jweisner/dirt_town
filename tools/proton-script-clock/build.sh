#!/bin/sh
# Build version.dll (needs mingw-w64 gcc).
cd "$(dirname "$0")" && x86_64-w64-mingw32-gcc -O2 -Wall -Wextra -shared -s -static-libgcc -o version.dll scriptclock.c version.def
