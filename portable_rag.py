#!/usr/bin/env python3
"""
portable_rag.py — Self-contained, 100% offline USB RAG tool for PORTABLE_AI.

Place this script in the root of your USB drive (PORTABLE_AI/portable_rag.py).
It indexes PDFs in PORTABLE_AI/docs/ into PORTABLE_AI/docs/index.db using
pypdf + sqlite-vec, and queries your local llama-server at http://127.0.0.1:8080.

Dependencies (install once into your portable Python environment):
    pip install pypdf sqlite-vec

Expected USB layout:
    PORTABLE_AI/
    ├── portable_rag.py
    ├── bin/
    │   ├── win-x64/llama-server.exe
    │   ├── macos-arm64/llama-server
    │   ├── macos-x64/llama-server
    │   └── linux-x64/llama-server
    ├── models/
    │   ├── Qwen3-4B-Q4_K_M.gguf
    │   ├── Qwen3-8B-Q4_K_M.gguf
    │   └── nomic-embed-text-v1.5.Q4_K_M.gguf
    └── docs/
        ├── *.pdf
        └── index.db   (auto-created)

Usage:
    python portable_rag.py index
    python portable_rag.py ask "Summarize the key findings in the report"
    python portable_rag.py chat
    python portable_rag.py stats
"""

from __future__ import annotations

import argparse
import atexit
import hashlib
import json
import os
import platform
import sqlite3
import struct
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Iterable, List, Optional, Sequence, Tuple

try:
    from pypdf import PdfReader
except ImportError as exc:
    sys.exit(
        "[ERROR] Missing dependency 'pypdf'. Install once into your portable Python: "
        "pip install pypdf sqlite-vec"
    )

try:
    import sqlite_vec
except ImportError as exc:
    sys.exit(
        "[ERROR] Missing dependency 'sqlite-vec'. Install once into your portable Python: "
        "pip install pypdf sqlite-vec"
    )

# ---------------------------------------------------------------------------
# Drive-letter / mount-point agnostic paths
# ---------------------------------------------------------------------------
USB_ROOT = Path(__file__).resolve().parent
DOCS_DIR = USB_ROOT / "docs"
DB_PATH = DOCS_DIR / "index.db"
DEFAULT_EMBED_MODEL = USB_ROOT / "models" / "nomic-embed-text-v1.5.Q4_K_M.gguf"

DEFAULT_CHAT_URL = "http://127.0.0.1:8080"
DEFAULT_EMBED_URL = "http://127.0.0.1:8081"


# ---------------------------------------------------------------------------
# Helpers: binary resolution, HTTP, vector serialization
# ---------------------------------------------------------------------------
def resolve_llama_server_bin() -> Tuple[Path, dict]:
    """Locate the OS-appropriate llama-server binary on the USB drive."""
    system = platform.system()
    machine = platform.machine().lower()
    env = os.environ.copy()

    if system == "Windows":
        bin_dir = USB_ROOT / "bin" / "win-x64"
        binary = bin_dir / "llama-server.exe"
    elif system == "Darwin":
        sub = "macos-arm64" if machine in ("arm64", "aarch64") else "macos-x64"
        bin_dir = USB_ROOT / "bin" / sub
        binary = bin_dir / "llama-server"
        env["DYLD_LIBRARY_PATH"] = f"{bin_dir}:{env.get('DYLD_LIBRARY_PATH', '')}"
    elif system == "Linux":
        bin_dir = USB_ROOT / "bin" / "linux-x64"
        binary = bin_dir / "llama-server"
        env["LD_LIBRARY_PATH"] = f"{bin_dir}:{env.get('LD_LIBRARY_PATH', '')}"
    else:
        raise RuntimeError(f"Unsupported OS: {system}")

    if not binary.is_file():
        raise FileNotFoundError(
            f"llama-server binary not found at {binary}. "
            "Check your PORTABLE_AI/bin/ directory."
        )
    return binary, env


def serialize_f32(vector: Sequence[float]) -> bytes:
    """Serialize float32 list to compact little-endian raw bytes for sqlite-vec."""
    if hasattr(sqlite_vec, "serialize_float32"):
        return sqlite_vec.serialize_float32(list(vector))
    return struct.pack(f"<{len(vector)}f", *vector)


def http_get_ok(url: str, timeout: float = 2.0) -> bool:
    try:
        req = urllib.request.Request(url, method="GET")
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def http_post_json(url: str, payload: dict, timeout: float = 120.0) -> dict:
    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        body = err.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {err.code} from {url}: {body}") from err
    except urllib.error.URLError as err:
        raise RuntimeError(f"Cannot reach {url}: {err.reason}") from err


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


# ---------------------------------------------------------------------------
# Local Embedding Server Manager (auto-starts on 127.0.0.1:8081 if needed)
# ---------------------------------------------------------------------------
class LocalEmbedder:
    """Calls /v1/embeddings on a local llama-server, auto-spawning one if idle."""

    def __init__(
        self,
        embed_url: str = DEFAULT_EMBED_URL,
        embed_model: Path = DEFAULT_EMBED_MODEL,
        use_nomic_prefix: bool = True,
        auto_start: bool = True,
    ) -> None:
        self.embed_url = embed_url.rstrip("/")
        self.embed_model = embed_model
        self.use_nomic_prefix = use_nomic_prefix
        self.auto_start = auto_start
        self._proc: Optional[subprocess.Popen] = None

    def ensure_running(self) -> None:
        if http_get_ok(f"{self.embed_url}/health"):
            return
        if not self.auto_start:
            raise RuntimeError(
                f"Embedding server is not reachable at {self.embed_url} "
                "and --no-auto-embed was set."
            )
        if not self.embed_model.is_file():
            raise FileNotFoundError(
                f"Embedding model not found at {self.embed_model}.\n"
                "Download nomic-embed-text-v1.5.Q4_K_M.gguf into PORTABLE_AI/models/ "
                "or pass --embed-model <path>."
            )

        binary, env = resolve_llama_server_bin()
        host_port = self.embed_url.replace("http://", "").replace("https://", "")
        host, port = host_port.split(":", 1)

        cmd: List[str] = [str(binary)]
        # Handle Linux exFAT noexec mounts transparently via dynamic linker
        if (
            platform.system() == "Linux"
            and not os.access(binary, os.X_OK)
            and os.access("/lib64/ld-linux-x86-64.so.2", os.X_OK)
        ):
            cmd = ["/lib64/ld-linux-x86-64.so.2", str(binary)]

        cmd.extend(
            [
                "--model",
                str(self.embed_model),
                "--embedding",
                "--pooling",
                "mean",
                "--host",
                host,
                "--port",
                port,
                "--ctx-size",
                "2048",
                "--ubatch-size",
                "2048",
                "--batch-size",
                "2048",
                "--threads",
                str(max(2, min(4, (os.cpu_count() or 4) // 2))),
                "--no-webui",
                "--log-disable",
            ]
        )

        print(f"[INFO] Starting local embedding server on {self.embed_url} ...")
        self._proc = subprocess.Popen(
            cmd,
            env=env,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        atexit.register(self.stop)

        for _ in range(120):
            if self._proc.poll() is not None:
                raise RuntimeError("Embedding llama-server exited unexpectedly.")
            if http_get_ok(f"{self.embed_url}/health"):
                return
            time.sleep(0.25)
        self.stop()
        raise TimeoutError(f"Timed out waiting for embedding server at {self.embed_url}")

    def stop(self) -> None:
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self._proc.kill()
            self._proc = None

    def embed_texts(self, texts: Sequence[str], kind: str = "document") -> List[List[float]]:
        """Embed a batch of texts using OpenAI-compatible POST /v1/embeddings."""
        self.ensure_running()
        if self.use_nomic_prefix:
            prefix = "search_document: " if kind == "document" else "search_query: "
            prepared = [f"{prefix}{t}" for t in texts]
        else:
            prepared = list(texts)

        resp = http_post_json(
            f"{self.embed_url}/v1/embeddings",
            {"input": prepared, "encoding_format": "float"},
        )
        data = sorted(resp["data"], key=lambda item: item["index"])
        return [item["embedding"] for item in data]


# ---------------------------------------------------------------------------
# PDF Parsing & Chunking
# ---------------------------------------------------------------------------
def extract_pdf_chunks(
    pdf_path: Path, chunk_size: int = 1000, chunk_overlap: int = 150
) -> List[Tuple[int, str]]:
    """Extract overlapping text chunks from a PDF, returning (page_num, text)."""
    reader = PdfReader(str(pdf_path))
    chunks: List[Tuple[int, str]] = []
    step = max(1, chunk_size - chunk_overlap)

    for page_idx, page in enumerate(reader.pages, start=1):
        raw = page.extract_text() or ""
        cleaned = " ".join(raw.split())
        if not cleaned:
            continue
        if len(cleaned) <= chunk_size:
            chunks.append((page_idx, cleaned))
            continue
        for start in range(0, len(cleaned), step):
            segment = cleaned[start : start + chunk_size].strip()
            if len(segment) >= 40:
                chunks.append((page_idx, segment))
            if start + chunk_size >= len(cleaned):
                break
    return chunks


# ---------------------------------------------------------------------------
# SQLite + sqlite-vec Store
# ---------------------------------------------------------------------------
def open_db(db_path: Path) -> sqlite3.Connection:
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path))
    if not hasattr(conn, "enable_load_extension"):
        conn.close()
        raise RuntimeError(
            "This Python build does not support SQLite extensions (common with "
            "default macOS system Python). Use a portable Python build or Homebrew Python."
        )
    conn.enable_load_extension(True)
    sqlite_vec.load(conn)
    conn.enable_load_extension(False)

    conn.execute("PRAGMA journal_mode=WAL;")
    conn.execute("PRAGMA foreign_keys=ON;")
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS meta (
            key   TEXT PRIMARY KEY,
            value TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS documents (
            id        INTEGER PRIMARY KEY AUTOINCREMENT,
            rel_path  TEXT UNIQUE NOT NULL,
            sha256    TEXT NOT NULL,
            indexed_at REAL NOT NULL
        );
        CREATE TABLE IF NOT EXISTS chunks (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            doc_id     INTEGER NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
            page_num   INTEGER NOT NULL,
            chunk_idx  INTEGER NOT NULL,
            text       TEXT NOT NULL
        );
        """
    )
    conn.commit()
    return conn


def ensure_vec_table(conn: sqlite3.Connection, dim: int) -> None:
    row = conn.execute("SELECT value FROM meta WHERE key = 'embed_dim'").fetchone()
    if row is not None:
        existing_dim = int(row[0])
        if existing_dim != dim:
            raise RuntimeError(
                f"Index dimension mismatch: existing index uses {existing_dim} dims, "
                f"but current embedding model returned {dim} dims. "
                "Delete docs/index.db or run with --rebuild."
            )
        return
    conn.execute(f"CREATE VIRTUAL TABLE IF NOT EXISTS vec_chunks USING vec0(embedding float[{dim}])")
    conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES ('embed_dim', ?)", (str(dim),))
    conn.commit()


def delete_document(conn: sqlite3.Connection, doc_id: int) -> None:
    has_vec = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vec_chunks'"
    ).fetchone()
    if has_vec:
        chunk_ids = [r[0] for r in conn.execute("SELECT id FROM chunks WHERE doc_id = ?", (doc_id,))]
        for cid in chunk_ids:
            conn.execute("DELETE FROM vec_chunks WHERE rowid = ?", (cid,))
    conn.execute("DELETE FROM documents WHERE id = ?", (doc_id,))


def index_pdfs(
    docs_dir: Path,
    db_path: Path,
    embedder: LocalEmbedder,
    chunk_size: int = 1000,
    chunk_overlap: int = 150,
    batch_size: int = 16,
    rebuild: bool = False,
) -> None:
    if rebuild and db_path.exists():
        db_path.unlink()
        print(f"[INFO] Removed existing index: {db_path}")

    docs_dir.mkdir(parents=True, exist_ok=True)
    pdf_files = sorted(docs_dir.rglob("*.pdf"))
    conn = open_db(db_path)

    try:
        existing = {
            row[0]: (row[1], row[2])
            for row in conn.execute("SELECT rel_path, id, sha256 FROM documents")
        }
        current_rel_paths = set()
        indexed_docs = 0
        skipped_docs = 0
        total_new_chunks = 0

        for pdf_path in pdf_files:
            rel_path = pdf_path.relative_to(docs_dir).as_posix()
            current_rel_paths.add(rel_path)
            digest = sha256_file(pdf_path)

            if rel_path in existing and existing[rel_path][1] == digest:
                skipped_docs += 1
                continue

            if rel_path in existing:
                print(f"[UPDATE] Re-indexing modified PDF: {rel_path}")
                delete_document(conn, existing[rel_path][0])
            else:
                print(f"[INDEX]  {rel_path}")

            chunks = extract_pdf_chunks(pdf_path, chunk_size, chunk_overlap)
            if not chunks:
                print(f"         (No extractable text found in {rel_path}; scanned image PDF?)")
                continue

            cur = conn.execute(
                "INSERT INTO documents(rel_path, sha256, indexed_at) VALUES (?, ?, ?)",
                (rel_path, digest, time.time()),
            )
            doc_id = cur.lastrowid

            for i in range(0, len(chunks), batch_size):
                batch = chunks[i : i + batch_size]
                vectors = embedder.embed_texts([c[1] for c in batch], kind="document")
                ensure_vec_table(conn, len(vectors[0]))

                for offset, ((page_num, text), vec) in enumerate(zip(batch, vectors)):
                    c_cur = conn.execute(
                        "INSERT INTO chunks(doc_id, page_num, chunk_idx, text) VALUES (?, ?, ?, ?)",
                        (doc_id, page_num, i + offset, text),
                    )
                    conn.execute(
                        "INSERT INTO vec_chunks(rowid, embedding) VALUES (?, ?)",
                        (c_cur.lastrowid, serialize_f32(vec)),
                    )
                conn.commit()

            indexed_docs += 1
            total_new_chunks += len(chunks)
            print(f"         -> {len(chunks)} chunks indexed")

        # Prune deleted PDFs
        removed = 0
        for rel_path, (doc_id, _) in existing.items():
            if rel_path not in current_rel_paths:
                print(f"[PRUNE]  Removed missing PDF from index: {rel_path}")
                delete_document(conn, doc_id)
                removed += 1
        conn.commit()

        print(
            f"\n[DONE] Indexed: {indexed_docs} | Unchanged: {skipped_docs} | "
            f"Removed: {removed} | New chunks: {total_new_chunks}"
        )
        print(f"[DONE] Index path: {db_path}")
    finally:
        conn.close()


def retrieve_chunks(
    db_path: Path,
    embedder: LocalEmbedder,
    question: str,
    top_k: int = 4,
) -> List[Tuple[str, int, float, str]]:
    """Return [(rel_path, page_num, distance, text), ...] for top_k matches."""
    if not db_path.is_file():
        raise FileNotFoundError(
            f"Index not found at {db_path}. Run 'python portable_rag.py index' first."
        )

    conn = open_db(db_path)
    try:
        has_vec = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='vec_chunks'"
        ).fetchone()
        if not has_vec:
            return []

        q_vec = embedder.embed_texts([question], kind="query")[0]
        rows = conn.execute(
            """
            SELECT d.rel_path, c.page_num, v.distance, c.text
            FROM vec_chunks v
            JOIN chunks c ON c.id = v.rowid
            JOIN documents d ON d.id = c.doc_id
            WHERE v.embedding MATCH ? AND k = ?
            ORDER BY v.distance ASC
            """,
            (serialize_f32(q_vec), top_k),
        ).fetchall()
        return [(r[0], int(r[1]), float(r[2]), r[3]) for r in rows]
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# Streaming Chat Query against local llama-server (http://127.0.0.1:8080)
# ---------------------------------------------------------------------------
def stream_chat_completion(
    chat_url: str,
    question: str,
    retrieved: Sequence[Tuple[str, int, float, str]],
    temperature: float = 0.2,
    max_tokens: int = 1024,
) -> str:
    chat_url = chat_url.rstrip("/")
    if not http_get_ok(f"{chat_url}/health"):
        raise RuntimeError(
            f"Chat server not reachable at {chat_url}. "
            "Start start_ai.bat (Windows) or start_ai.sh (macOS/Linux) first."
        )

    context_blocks = []
    for idx, (rel_path, page_num, _dist, text) in enumerate(retrieved, start=1):
        context_blocks.append(f"[{idx}] Source: {rel_path} (p. {page_num})\n{text}")
    context_str = "\n\n".join(context_blocks)

    system_prompt = (
        "You are an offline document assistant. Answer the user's question using ONLY "
        "the provided document excerpts. Cite sources inline as [filename, p. N]. "
        "If the excerpts do not contain the answer, say so clearly without guessing."
    )
    user_prompt = f"Document Excerpts:\n{context_str}\n\nQuestion: {question}"

    payload = {
        "messages": [
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
    }

    req = urllib.request.Request(
        f"{chat_url}/v1/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    full_reply: List[str] = []
    with urllib.request.urlopen(req, timeout=300) as resp:
        for raw_line in resp:
            line = raw_line.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[len("data:") :].strip()
            if data_str == "[DONE]":
                break
            try:
                event = json.loads(data_str)
                delta = event["choices"][0].get("delta", {})
                token = delta.get("content")
                if token:
                    sys.stdout.write(token)
                    sys.stdout.flush()
                    full_reply.append(token)
            except (json.JSONDecodeError, KeyError, IndexError):
                continue

    print()  # newline after stream completes
    return "".join(full_reply)


def print_sources(retrieved: Sequence[Tuple[str, int, float, str]]) -> None:
    print("\nSources retrieved:")
    for rel_path, page_num, dist, _ in retrieved:
        print(f"  - {rel_path} (p. {page_num}) [distance: {dist:.4f}]")


def print_stats(db_path: Path) -> None:
    if not db_path.is_file():
        print(f"[INFO] No index found at {db_path}. Run 'python portable_rag.py index'.")
        return
    conn = open_db(db_path)
    try:
        doc_count = conn.execute("SELECT COUNT(*) FROM documents").fetchone()[0]
        chunk_count = conn.execute("SELECT COUNT(*) FROM chunks").fetchone()[0]
        dim_row = conn.execute("SELECT value FROM meta WHERE key = 'embed_dim'").fetchone()
        dim = dim_row[0] if dim_row else "unknown"
        print(f"Index:      {db_path}")
        print(f"Documents:  {doc_count}")
        print(f"Chunks:     {chunk_count}")
        print(f"Dimensions: {dim}")
        for rel_path, n_chunks in conn.execute(
            """
            SELECT d.rel_path, COUNT(c.id)
            FROM documents d
            LEFT JOIN chunks c ON c.doc_id = d.id
            GROUP BY d.id
            ORDER BY d.rel_path
            """
        ):
            print(f"  - {rel_path}: {n_chunks} chunks")
    finally:
        conn.close()


# ---------------------------------------------------------------------------
# CLI Entrypoint
# ---------------------------------------------------------------------------
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Portable offline PDF RAG using pypdf, sqlite-vec, and local llama-server."
    )
    parser.add_argument("--docs-dir", type=Path, default=DOCS_DIR, help="PDF folder (default: PORTABLE_AI/docs)")
    parser.add_argument("--db", type=Path, default=DB_PATH, help="SQLite index path (default: PORTABLE_AI/docs/index.db)")
    parser.add_argument("--chat-url", default=DEFAULT_CHAT_URL, help="Chat llama-server URL (default: http://127.0.0.1:8080)")
    parser.add_argument("--embed-url", default=DEFAULT_EMBED_URL, help="Embedding llama-server URL (default: http://127.0.0.1:8081)")
    parser.add_argument("--embed-model", type=Path, default=DEFAULT_EMBED_MODEL, help="Path to embedding GGUF model")
    parser.add_argument("--no-auto-embed", action="store_true", help="Do not auto-start local embedding llama-server")
    parser.add_argument("--no-nomic-prefix", action="store_true", help="Disable 'search_document:'/'search_query:' prefixes")
    parser.add_argument("--top-k", type=int, default=4, help="Number of chunks to retrieve (default: 4)")

    sub = parser.add_subparsers(dest="command", required=True)

    p_idx = sub.add_parser("index", help="Index or update all PDFs in docs/")
    p_idx.add_argument("--chunk-size", type=int, default=1000, help="Chunk size in characters (default: 1000)")
    p_idx.add_argument("--chunk-overlap", type=int, default=150, help="Chunk overlap in characters (default: 150)")
    p_idx.add_argument("--batch-size", type=int, default=16, help="Embedding batch size (default: 16)")
    p_idx.add_argument("--rebuild", action="store_true", help="Delete and rebuild index.db from scratch")

    p_ask = sub.add_parser("ask", help="Ask a single question against indexed PDFs")
    p_ask.add_argument("question", help="Question to answer from local PDFs")

    sub.add_parser("chat", help="Start an interactive offline document Q&A session")
    sub.add_parser("stats", help="Show indexed PDFs and chunk counts")
    return parser


def main() -> None:
    args = build_parser().parse_args()

    if args.command == "stats":
        print_stats(args.db)
        return

    embedder = LocalEmbedder(
        embed_url=args.embed_url,
        embed_model=args.embed_model,
        use_nomic_prefix=not args.no_nomic_prefix,
        auto_start=not args.no_auto_embed,
    )

    try:
        if args.command == "index":
            index_pdfs(
                docs_dir=args.docs_dir,
                db_path=args.db,
                embedder=embedder,
                chunk_size=args.chunk_size,
                chunk_overlap=args.chunk_overlap,
                batch_size=args.batch_size,
                rebuild=args.rebuild,
            )
        elif args.command == "ask":
            retrieved = retrieve_chunks(args.db, embedder, args.question, top_k=args.top_k)
            if not retrieved:
                print("[WARN] No indexed chunks found. Add PDFs to docs/ and run 'index'.")
                return
            stream_chat_completion(args.chat_url, args.question, retrieved)
            print_sources(retrieved)
        elif args.command == "chat":
            print("Portable Offline PDF Chat (type /reindex, /stats, or /quit)")
            while True:
                try:
                    q = input("\nYou> ").strip()
                except (EOFError, KeyboardInterrupt):
                    print("\nExiting.")
                    break
                if not q:
                    continue
                if q in ("/quit", "/exit"):
                    break
                if q == "/stats":
                    print_stats(args.db)
                    continue
                if q == "/reindex":
                    index_pdfs(args.docs_dir, args.db, embedder)
                    continue

                retrieved = retrieve_chunks(args.db, embedder, q, top_k=args.top_k)
                if not retrieved:
                    print("[WARN] No indexed chunks found. Run /reindex after adding PDFs.")
                    continue
                print("\nAI> ", end="", flush=True)
                stream_chat_completion(args.chat_url, q, retrieved)
                print_sources(retrieved)
    finally:
        embedder.stop()


if __name__ == "__main__":
    main()
