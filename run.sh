#!/bin/zsh
# Starts Last Seen and opens it in Chrome. Options are passed on, for example:
#   ./run.sh --camera "Hall=rtsp://user:password@192.168.1.20/stream"
cd "${0:A:h}"
[[ -f libs/installed.txt && -x engine/llama-server ]] || { echo "Run ./setup.sh first."; exit 1 }
(for i in {1..40}; do curl -s -o /dev/null http://localhost:8765/ && { open -a "Google Chrome" http://localhost:8765 2>/dev/null || open http://localhost:8765; break }; sleep 0.5; done) &
export PYTHONPATH=libs
exec python3 -W ignore server.py "$@"
