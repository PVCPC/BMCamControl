#!/bin/bash
# Builds brawframe (BRAW still previews) against the free Blackmagic RAW SDK, if it's installed.
set -e
SDK="${BRAW_SDK:-/Applications/Blackmagic RAW/Blackmagic RAW SDK}"
cd "$(dirname "$0")"
clang++ -std=c++17 -O2 -o brawframe brawframe.cpp "$SDK/Mac/Include/BlackmagicRawAPIDispatch.cpp" \
  -I"$SDK/Mac/Include" -I"$SDK/Samples/Common" \
  -DBLACKMAGIC_RAW_API_DIR="\"$SDK/Mac/Libraries/\"" -framework CoreFoundation
echo "built $(pwd)/brawframe"
