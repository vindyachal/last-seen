#!/bin/zsh
# Tests the iPhone app's AI code on this Mac.  tests/run.sh [PHOTO.jpg "a question" ...] [VIDEO.mov]
set -e; cd "${0:A:h}/.."; M=(~/Library/Caches/lastseen-build/fw/build-apple/llama.xcframework/macos*(N)); M=${LLAMA_MAC:-$M[-1]}
[[ $(grep -c 'places.tsv.gz in Resources' LastSeen.xcodeproj/project.pbxproj) == 2 ]] || { echo "FAILED: the place names are missing from the app"; exit 1 }
B=$(mktemp -d); trap 'rm -rf $B' EXIT
swiftc -O -target arm64-apple-macos15.0 -swift-version 5 -suppress-warnings -F "$M" -framework llama -Xlinker -rpath -Xlinker "$M" LastSeen/{Engine,Models,Library,Media}.swift tests/main.swift -o $B/test
PLACES=$PWD/../places.tsv.gz $B/test ../models "$@" 2> >(grep -v ggml_metal >&2)
