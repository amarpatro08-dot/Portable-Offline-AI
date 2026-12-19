#!/usr/bin/env bash
set -euo pipefail

USB_ROOT="$(cd "$(dirname "$0")" && pwd)"
HOST="127.0.0.1"
PORT="8080"

OS="$(uname -s)"
ARCH="$(uname -m)"

if [[ "$OS" == "Darwin" ]]; then
  if [[ "$ARCH" == "arm64" ]]; then
    BIN_DIR="$USB_ROOT/bin/macos-arm64"
  else
    BIN_DIR="$USB_ROOT/bin/macos-x64"
  fi
  export DYLD_LIBRARY_PATH="$BIN_DIR:${DYLD_LIBRARY_PATH:-}"
  RAM_GB=$(( $(sysctl -n hw.memsize) / 1073741824 ))
  CORES="$(sysctl -n hw.physicalcpu)"
elif [[ "$OS" == "Linux" ]]; then
  BIN_DIR="$USB_ROOT/bin/linux-x64"
  export LD_LIBRARY_PATH="$BIN_DIR:${LD_LIBRARY_PATH:-}"
  RAM_GB=$(( $(awk '/MemTotal/ {print $2}' /proc/meminfo) / 1048576 ))
  CORES="$(nproc)"
else
  echo "[ERROR] Unsupported OS: $OS"
  exit 1
fi

SERVER_BIN="$BIN_DIR/llama-server"
MODEL_4B="$USB_ROOT/models/Qwen3-4B-Q4_K_M.gguf"
MODEL_8B="$USB_ROOT/models/Qwen3-8B-Q4_K_M.gguf"

if [[ ! -f "$SERVER_BIN" ]]; then
  echo "[ERROR] Missing binary: $SERVER_BIN"
  exit 1
fi

THREADS=$(( CORES > 2 ? CORES - 2 : 2 ))
(( THREADS > 8 )) && THREADS=8

echo "========================================================"
echo " Portable Offline AI | Host RAM: ${RAM_GB}GB | Threads: ${THREADS}"
echo "========================================================"
echo " [1] Auto-Select (Recommended for this machine)"
echo " [2] Qwen3-4B  (Fast / 8GB RAM minimum, 4K context)"
echo " [3] Qwen3-8B  (High Quality / 16GB+ RAM, 8K context)"
echo "========================================================"
read -r -t 8 -p "Select profile [1-3] (Auto in 8s): " CHOICE || CHOICE="1"
CHOICE="${CHOICE:-1}"

case "$CHOICE" in
  2)
    MODEL_PATH="$MODEL_4B"
    CTX_SIZE=4096
    ;;
  3)
    MODEL_PATH="$MODEL_8B"
    CTX_SIZE=8192
    ;;
  *)
    if (( RAM_GB >= 15 )); then
      MODEL_PATH="$MODEL_8B"
      CTX_SIZE=8192
    else
      MODEL_PATH="$MODEL_4B"
      CTX_SIZE=4096
    fi
    ;;
esac

if [[ ! -f "$MODEL_PATH" ]]; then
  echo "[ERROR] Model file not found: $MODEL_PATH"
  exit 1
fi

SERVER_PID=""
cleanup() {
  if [[ -n "$SERVER_PID" ]] && kill -0 "$SERVER_PID" 2>/dev/null; then
    echo ""
    echo "[INFO] Shutting down llama-server (PID $SERVER_PID)..."
    kill "$SERVER_PID" 2>/dev/null || true
    wait "$SERVER_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT INT TERM HUP

SERVER_ARGS=(
  --model "$MODEL_PATH"
  --host "$HOST"
  --port "$PORT"
  --ctx-size "$CTX_SIZE"
  --threads "$THREADS"
  --threads-batch "$THREADS"
  --parallel 1
  --cache-ram 1024
)

echo "[INFO] Loading model: $MODEL_PATH"
echo "[INFO] Press Ctrl+C or close this terminal to stop cleanly."

if [[ -x "$SERVER_BIN" ]]; then
  "$SERVER_BIN" "${SERVER_ARGS[@]}" &
  SERVER_PID=$!
elif [[ "$OS" == "Linux" && -x "/lib64/ld-linux-x86-64.so.2" ]]; then
  echo "[INFO] USB mounted noexec; launching via /lib64/ld-linux-x86-64.so.2"
  /lib64/ld-linux-x86-64.so.2 "$SERVER_BIN" "${SERVER_ARGS[@]}" &
  SERVER_PID=$!
else
  echo "[ERROR] Cannot execute $SERVER_BIN (filesystem lacks execute permission)."
  exit 1
fi

for _ in $(seq 1 120); do
  if ! kill -0 "$SERVER_PID" 2>/dev/null; then
    echo "[ERROR] llama-server exited unexpectedly."
    exit 1
  fi
  if curl -sf "http://${HOST}:${PORT}/health" >/dev/null 2>&1; then
    echo "[INFO] Server ready at http://${HOST}:${PORT}"
    if [[ "$OS" == "Darwin" ]]; then
      open "http://${HOST}:${PORT}"
    elif command -v xdg-open >/dev/null 2>&1; then
      xdg-open "http://${HOST}:${PORT}" >/dev/null 2>&1 &
    fi
    break
  fi
  sleep 0.5
done

wait "$SERVER_PID"
