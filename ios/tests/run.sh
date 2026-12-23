#!/bin/zsh
# Tests the iPhone app's AI code on this Mac.  tests/run.sh PHOTO.jpg "a question" ["another"] ...
set -e; cd "${0:A:h}/.."; M=(~/Library/Caches/lastseen-build/fw/build-apple/llama.xcframework/macos*(N)); M=${LLAMA_MAC:-$M[-1]}
B=$(mktemp -d); trap 'rm -rf $B' EXIT
swiftc -O -swift-version 5 -suppress-warnings -F "$M" -framework llama -Xlinker -rpath -Xlinker "$M" LastSeen/Engine.swift LastSeen/Models.swift tests/main.swift -o $B/test
$B/test ../models "$@"
