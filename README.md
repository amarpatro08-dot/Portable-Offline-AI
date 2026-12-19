# Portable Offline AI

A zero-install, 100% air-gapped local LLM chatbot and PDF RAG assistant that runs directly from an `exFAT` USB flash drive across Windows, macOS, and Linux with zero trace left on the host computer.

![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)
![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS%20%7C%20Linux-lightgrey.svg)
![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)
![Engine](https://img.shields.io/badge/Engine-llama.cpp-orange.svg)
![Offline](https://img.shields.io/badge/Network-100%25%20Air--Gapped-brightgreen.svg)

Open `docs/index.html` locally (or enable GitHub Pages on `/docs`) for the interactive project site, hardware estimator, and air-gap checklist.

## Quick Start

### 1. Format the USB Drive
Format a 64GB+ USB 3.2 Gen 2 flash drive as **`exFAT`** with a **`128 KB`** allocation unit size and label it `PORTABLE_AI`.

### 2. Populate Binaries & Models (One-Time Online Setup)
```text
PORTABLE_AI/
├── start_ai.bat
├── start_ai.sh
├── portable_rag.py
├── bin/
│   ├── win-x64/        # llama-bXXXX-bin-win-vulkan-x64.zip
│   ├── macos-arm64/    # llama-bXXXX-bin-macos-arm64.tar.gz
│   ├── macos-x64/      # llama-bXXXX-bin-macos-x64.tar.gz (optional)
│   └── linux-x64/      # llama-bXXXX-bin-ubuntu-x64.tar.gz
├── models/
│   ├── Qwen3-4B-Q4_K_M.gguf                 # 2.50 GB (8GB RAM hosts)
│   ├── Qwen3-8B-Q4_K_M.gguf                 # 5.03 GB (16GB+ RAM hosts)
│   └── nomic-embed-text-v1.5.Q4_K_M.gguf    # ~85 MB (local RAG embeddings)
└── docs/                                    # Drop PDFs here for offline RAG
```

Download prebuilt `llama-server` archives from [ggml-org/llama.cpp Releases](https://github.com/ggml-org/llama.cpp/releases) and the `Q4_K_M` GGUF models from Hugging Face.

### 3. Install RAG Dependencies (Optional, One-Time)
```bash
pip install pypdf sqlite-vec
```

### 4. Launch Offline Chat Server
Disconnect Wi-Fi/Ethernet and start the local server on `http://127.0.0.1:8080`:

```bat
start_ai.bat
```

```bash
bash start_ai.sh
```

## Usage

```bash
# Index all PDFs in docs/
python portable_rag.py index

# Single-shot grounded Q&A
python portable_rag.py ask "Summarize the safety constraints in section 3"

# Interactive offline PDF chat
python portable_rag.py chat

# Inspect indexed documents and chunk counts
python portable_rag.py stats
```

## Features & Tech Stack

- **Zero-Install & Drive-Letter Agnostic:** Relative path resolution (`%~dp0`, `dirname "$0"`, `Path(__file__).resolve().parent`) with zero host-disk state.
- **100% Air-Gapped:** Localhost-only binding (`127.0.0.1:8080` chat, `127.0.0.1:8081` auto-managed embeddings).
- **Automatic Hardware Scaling:** Selects 4B (4K context) on 8GB RAM hosts and 8B (8K context) on 16GB+ RAM hosts.
- **Incremental Offline PDF RAG:** SHA-256 change tracking with `pypdf`, `sqlite-vec`, and streaming SSE output.
- **Tech Stack:** `llama.cpp` (`llama-server`), `Qwen3` (`Q4_K_M`), `nomic-embed-text-v1.5`, Python 3, `pypdf`, `sqlite-vec`, Batch/PowerShell, Bash.

## Contributing

1. Fork the repository and create a feature branch (`git checkout -b feat/your-feature`).
2. Verify changes on an `exFAT` drive with networking disabled.
3. Open a pull request describing what you tested and on which OS.

## License

This project is licensed under the [MIT License](LICENSE).
