#!/bin/zsh
# Downloads the open-source parts at fixed versions and checks them. Safe to run again.
# Needs: a Mac with Apple silicon, Python 3.9 to 3.13, and about 2.5 GB of disk space.
set -e -o pipefail
cd "${0:A:h}"
[[ $(uname -sm) == "Darwin arm64" ]] || { echo "This setup is for Macs with Apple silicon."; exit 1 }
HF=https://huggingface.co

fetch() {  # file, address, sha256
  if [[ -f $1 ]] && echo "$3  $1" | shasum -a 256 -c --status; then echo "ok       $1"; return; fi
  echo "getting  $1"; mkdir -p "${1:h}"
  curl -fL --retry 3 --progress-bar -o "$1.part" "$2"
  echo "$3  $1.part" | shasum -a 256 -c --status || { rm -f "$1.part"; echo "Checksum mismatch: $1"; exit 1 }
  mv "$1.part" "$1"
}
fetch models/Qwen3VL-2B-Instruct-Q4_K_M.gguf $HF/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/52d6c8ffea26cc873ac5ad116f8631268d7eb503/Qwen3VL-2B-Instruct-Q4_K_M.gguf 089d75c52f4b7ffc56ba998ffc50aae89fcafc755f9e7208aacca281dca6c2ae
fetch models/mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf $HF/Qwen/Qwen3-VL-2B-Instruct-GGUF/resolve/52d6c8ffea26cc873ac5ad116f8631268d7eb503/mmproj-Qwen3VL-2B-Instruct-Q8_0.gguf f9a68fabba69c3b81e153367b2c7521030b0fa8bb0de400c9599c8e6725f9c82
fetch models/ggml-small-q5_1.bin $HF/ggerganov/whisper.cpp/resolve/main/ggml-small-q5_1.bin ae85e4a935d7a567bd102fe55afc16bb595bdb618e11b2fc7591bc08120411bb

if [[ ! -x engine/llama-server ]]; then
  fetch engine.tgz https://github.com/ggml-org/llama.cpp/releases/download/b13648/llama-b13648-bin-macos-arm64.tar.gz b018aafe003acfcca9726da6322c3f16ca87c0e4416f6f271eefef20d838d94f
  mkdir -p engine && tar xzf engine.tgz -C engine --strip-components 1 && rm engine.tgz
fi
# A plain folder instead of a virtual environment: those break on exFAT drives, where macOS adds hidden "._" files.
if ! cmp -s requirements.txt libs/installed.txt; then
  rm -rf libs
  python3 -m pip install -q --disable-pip-version-check --only-binary=:all: --target libs -r requirements.txt
  cp requirements.txt libs/installed.txt
fi
PYTHONPATH=libs python3 -W ignore -c 'import cv2, numpy, pywhispercpp.model'
echo "Setup finished. Start the app with ./run.sh"
