#!/bin/zsh
# Gets the AI engine for the iPhone app. Run once, then open LastSeen.xcodeproj in Xcode.
set -e; cd "${0:A:h}"; B=~/Library/Caches/lastseen-build; mkdir -p $B/fw Frameworks/llama.xcframework
SUM=2876afdc569cf05017a860aaede75fd5e9014d9c053ec8d9b64965fa1807504b; Z=$B/llama.zip
echo "$SUM  $Z" | shasum -a 256 -c --status 2>/dev/null || curl -fL -o $Z https://github.com/ggml-org/llama.cpp/releases/download/b13648/llama-b13648-xcframework.zip
echo "$SUM  $Z" | shasum -a 256 -c --status || { rm -f $Z; echo "Checksum mismatch"; exit 1 }
unzip -qo $Z -d $B/fw; X=$B/fw/build-apple/llama.xcframework          # the Mac part stays there, for tests/run.sh
ditto --norsrc --noextattr $X/ios-arm64/llama.framework Frameworks/llama.xcframework/ios-arm64/llama.framework
python3 - $X/Info.plist Frameworks/llama.xcframework/Info.plist <<'P'
import plistlib, sys
d = plistlib.load(open(sys.argv[1], "rb"))
d["AvailableLibraries"] = [l for l in d["AvailableLibraries"] if l["LibraryIdentifier"] == "ios-arm64"]
for l in d["AvailableLibraries"]: l.pop("DebugSymbolsPath", None)
plistlib.dump(d, open(sys.argv[2], "wb"))
P
echo "Ready. Open LastSeen.xcodeproj."
