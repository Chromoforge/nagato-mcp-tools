import ast
import logging
import os
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from typing import Any, Callable, Optional

logger = logging.getLogger(__name__)


def mark_semantic_files_stale(paths: list[str], ctx: Optional[Any] = None) -> None:
    from nagato_tools.config import get_semantic_search_config, resolve_db_path

    if not paths:
        return
    config = get_semantic_search_config(ctx=ctx)
    workspace_root = _get_workspace_root(ctx)
    db_path = Path(resolve_db_path(config, workspace_root))
    if not db_path.exists():
        return
    stored_paths = []
    for path in paths:
        candidate = Path(path)
        if candidate.is_absolute() and candidate.is_relative_to(workspace_root):
            candidate = candidate.relative_to(workspace_root)
        stored_paths.append((candidate.as_posix(),))
    with closing(sqlite3.connect(str(db_path))) as connection, connection:
        table = connection.execute(
            "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = 'indexed_file_meta'"
        ).fetchone()
        if table:
            connection.executemany(
                "UPDATE indexed_file_meta SET mtime = -1 WHERE file_path = ?",
                stored_paths,
            )

# Global thread pool for CPU-intensive embedding work (avoids blocking server thread)
_embedding_executor: ThreadPoolExecutor | None = None


def _embed_texts(model, texts, batch_size: int = 32, parallel: int = 1):
    """Module-level helper for thread-pool embedding with streaming support.
    
    Uses small batch_size and parallel=1 to avoid memory explosion.
    Returns a generator that yields embeddings one at a time.
    """
    return model.embed(texts, batch_size=batch_size, parallel=parallel)


def _get_embedding_executor() -> ThreadPoolExecutor:
    """Get or create the process pool for embedding work."""
    global _embedding_executor
    if _embedding_executor is None:
        _embedding_executor = ThreadPoolExecutor(max_workers=1)
    return _embedding_executor


def _split_large_chunk_ast_aware(source_code: str, node: ast.AST | None, max_chars: int, segment: str | None = None) -> list[str]:
    """Split a large AST node into smaller chunks at logical boundaries.
    
    Tries to split at:
    1. Inner function/class definitions
    2. Top-level statements (assignments, expressions)
    3. Falls back to hard truncation with warning
    
    Args:
        source_code: Full source code of the file
        node: The AST node (FunctionDef, AsyncFunctionDef, or ClassDef), or None for non-Python
        max_chars: Maximum characters per chunk
        segment: Pre-extracted segment text (used when node is None)
        
    Returns:
        List of chunk strings, each ≤ max_chars
    """
    if segment is None:
        segment = ast.get_source_segment(source_code, node) if node else ""
    if not segment or len(segment) <= max_chars:
        return [segment] if segment else []
    
    # If no AST node (non-Python), just split by lines
    if node is None:
        lines = segment.splitlines(keepends=True)
        chunks = []
        current_chunk = []
        current_len = 0
        
        for line in lines:
            current_chunk.append(line)
            current_len += len(line)
            if current_len >= max_chars:
                chunk_text = ''.join(current_chunk)
                if len(chunk_text) <= max_chars:
                    chunks.append(chunk_text)
                else:
                    logger.warning(f"Chunk exceeds {max_chars} chars, truncating")
                    chunks.append(chunk_text[:max_chars])
                current_chunk = []
                current_len = 0
        
        if current_chunk:
            chunk_text = ''.join(current_chunk)
            if len(chunk_text) <= max_chars:
                chunks.append(chunk_text)
            else:
                logger.warning(f"Final chunk exceeds {max_chars} chars, truncating")
                chunks.append(chunk_text[:max_chars])
        
        return chunks
    
    # Try to find inner nodes we can split on
    inner_nodes = []
    for child in ast.iter_child_nodes(node):
        if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            inner_nodes.append(child)
    
    if inner_nodes:
        # Split at inner function/class boundaries
        chunks = []
        current_chunk = []
        current_len = 0
        
        # Get all lines of the segment
        lines = segment.splitlines(keepends=True)
        
        # Map line numbers to inner nodes
        inner_by_line = {}
        for inner in inner_nodes:
            inner_seg = ast.get_source_segment(source_code, inner)
            if inner_seg:
                start_line = inner.lineno - node.lineno  # relative to segment
                inner_by_line[start_line] = inner
        
        for i, line in enumerate(lines):
            rel_line = i + 1
            if rel_line in inner_by_line and current_chunk:
                # Start new chunk at inner node boundary
                chunk_text = ''.join(current_chunk)
                if len(chunk_text) <= max_chars:
                    chunks.append(chunk_text)
                else:
                    # Chunk still too large, hard truncate with warning
                    logger.warning(f"Chunk for {node.name} exceeds {max_chars} chars even after AST split, truncating")
                    chunks.append(chunk_text[:max_chars])
                current_chunk = [line]
                current_len = len(line)
            else:
                current_chunk.append(line)
                current_len += len(line)
        
        # Add remaining
        if current_chunk:
            chunk_text = ''.join(current_chunk)
            if len(chunk_text) <= max_chars:
                chunks.append(chunk_text)
            else:
                logger.warning(f"Final chunk for {node.name} exceeds {max_chars} chars, truncating")
                chunks.append(chunk_text[:max_chars])
        
        return chunks
    
    # No inner nodes to split on - try splitting at top-level statements
    # This is a fallback for very large functions without nested functions
    try:
        # Find statement boundaries (simplified: look for lines with low indentation)
        lines = segment.splitlines(keepends=True)
        if len(lines) > 50:  # Only try for very large functions
            chunks = []
            current_chunk = []
            current_len = 0
            
            for line in lines:
                stripped = line.lstrip()
                indent = len(line) - len(stripped)
                # Split at low-indentation statements (top-level in function)
                if indent <= 4 and stripped and not stripped.startswith('#') and current_chunk and current_len > max_chars // 2:
                    chunk_text = ''.join(current_chunk)
                    if len(chunk_text) <= max_chars:
                        chunks.append(chunk_text)
                    else:
                        logger.warning(f"Chunk for {node.name} exceeds {max_chars} chars, truncating")
                        chunks.append(chunk_text[:max_chars])
                    current_chunk = [line]
                    current_len = len(line)
                else:
                    current_chunk.append(line)
                    current_len += len(line)
            
            if current_chunk:
                chunk_text = ''.join(current_chunk)
                if len(chunk_text) <= max_chars:
                    chunks.append(chunk_text)
                else:
                    logger.warning(f"Final chunk for {node.name} exceeds {max_chars} chars, truncating")
                    chunks.append(chunk_text[:max_chars])
            
            if chunks:
                return chunks
    except Exception:
        pass
    
    # Ultimate fallback: hard truncate with warning
    logger.warning(f"Function/class {node.name} exceeds {max_chars} chars and cannot be split cleanly, truncating")
    return [segment[:max_chars]]


from nagato_tools.config import (
    get_ignored_dirs,
    get_ignored_extensions,
    get_ignored_files,
    get_insight_config,
    get_semantic_search_config,
    resolve_db_path,
    resolve_semantic_search_root,
)
from nagato_tools.errors import _nagato_error as nagato_error
from nagato_tools.extractcallgraph import CallgraphBuilder
from nagato_tools.extractsignature import SignatureExtractor


# Lazy imports for heavy semantic search dependencies
# These are imported on-demand to avoid requiring them for basic usage
_SemanticIndexSearch = None
_fastembed = None
_sqlite_vec = None
_onnxruntime = None

# Type annotation and runtime fallback when fastembed/numpy are not yet loaded
try:
    from fastembed import TextEmbedding
except ImportError:
    TextEmbedding = None  # type: ignore[assignment]

try:
    import numpy as np
except ImportError:
    np = None  # type: ignore[assignment]

def _has_embedding_support() -> bool:
    """Check if a real embedding backend is available (not None / typing.Any)."""
    global TextEmbedding
    if TextEmbedding is not None and TextEmbedding is not Any:
        return True
    try:
        from fastembed import TextEmbedding as _TE
        TextEmbedding = _TE
        return _TE is not None and _TE is not Any
    except (ImportError, Exception):
        return False

def _get_semantic_index_search():
    """Lazy-load SemanticIndexSearch and its heavy dependencies."""
    global _SemanticIndexSearch, _fastembed, _sqlite_vec, _onnxruntime, TextEmbedding, np
    if _SemanticIndexSearch is None:
        try:
            import fastembed
            _fastembed = fastembed
            from fastembed import TextEmbedding as _TE
            TextEmbedding = _TE
        except ImportError:
            raise ImportError(
                "Semantic search requires 'fastembed'. "
                "Install with: pip install nagato-mcp-functions[semantic]"
            )
        try:
            import numpy as _np
            np = _np
        except ImportError:
            raise ImportError(
                "Semantic search requires 'numpy'. "
                "Install with: pip install numpy"
            )
        try:
            import sqlite_vec
            _sqlite_vec = sqlite_vec
        except ImportError:
            raise ImportError(
                "Semantic search requires 'sqlite-vec'. "
                "Install with: pip install nagato-mcp-functions[semantic]"
            )
        try:
            import onnxruntime
            _onnxruntime = onnxruntime
        except ImportError:
            raise ImportError(
                "Semantic search requires 'onnxruntime'. "
                "Install with: pip install nagato-mcp-functions[semantic]"
            )
        # SemanticIndexSearch is defined later in this same module
        # Use local reference to avoid circular import
        global SemanticIndexSearch
        _SemanticIndexSearch = SemanticIndexSearch
    return _SemanticIndexSearch


def _has_embedding_support() -> bool:
    """Check if a real embedding backend is available (not typing.Any / dummy)."""
    try:
        from fastembed import TextEmbedding as _TE
        return _TE is not Any and _TE is not None
    except (ImportError, Exception):
        return False


def _get_workspace_root(ctx: Optional[Any] = None) -> Path:
    """Get workspace root from context or fall back to config_paths."""
    if ctx is not None and hasattr(ctx, 'workspace_root'):
        return ctx.workspace_root
    from nagato_tools.config import get_workspace_root as config_get_workspace_root
    return config_get_workspace_root()


def _normalize_window(start_offset: int, limit: int) -> tuple[int, int]:
    start = max(0, start_offset)
    page_limit = max(1, limit)
    return start, page_limit


def _format_window_header(prefix: str, total_hits: int, start_offset: int, returned_hits: int) -> str:
    if total_hits == 0:
        return prefix

    window_start = start_offset + 1
    window_end = start_offset + returned_hits
    header = f"{prefix} ({total_hits} total) [showing {window_start}-{window_end}]"
    if window_end < total_hits:
        header += f" [next_start_offset={window_end}]"
    return header


class SemanticIndexSearch:
    """Enables semantic vector search over a codebase using SQLite and sqlite-vec.

    This class breaks Python files into logical chunks (classes/functions),
    creates vectors via FastEmbed, and stores them in a local SQLite database.
    Provides methods for real-time updates when files change within the workspace.

    Attributes:
        conn (sqlite3.Connection): The active SQLite database connection.
        dimension (int): Dimension of the generated vectors.
        Model (TextEmbedding): The embedding model used for embeddings.
        db_path (str): Path to the SQLite database file.
        embedding_model (str): Name of the embedding model used ('baai' or 'jina').
    """

    def __init__(self, config: Optional[dict] = None, ctx: Optional[Any] = None):
        """Initializes the search system and the database. The embedding model is only loaded on first embedding call.
        
        Args:
            config: Optional configuration dict with keys 'db_path', 'embedding_model'.
                   If not provided, loads from .nagato/functions_config.json
            ctx: Optional session context for workspace root resolution
        """
        self.conn = None
        self._model = None
        
        # Load configuration
        if config is None:
            config_obj = get_semantic_search_config(ctx=ctx)
            workspace_root = _get_workspace_root(ctx)
            self.db_path = resolve_db_path(config_obj, workspace_root)
            self.embedding_model = config_obj.embedding_model
            self.dimension = config_obj.dimension
            self.model_cache_dir = config_obj.model_cache_dir
            self.docstring_only = config_obj.docstring_only
        else:
            workspace_root = _get_workspace_root(ctx)
            self.db_path = config.get("db_path") or resolve_db_path(get_semantic_search_config(ctx=ctx), workspace_root)
            self.embedding_model = config.get("embedding_model", "jina")
            self.dimension = 384 if self.embedding_model == "baai" else 768
            self.model_cache_dir = config.get("model_cache_dir", "")
            self.docstring_only = config.get("docstring_only", False)
            
        self.init_vector_db(self.db_path)

    def _get_model_name(self) -> str:
        """Get the FastEmbed model name for the current embedding_model setting."""
        if self.embedding_model == "baai":
            return "BAAI/bge-small-en-v1.5"
        elif self.embedding_model == "jina":
            return "jinaai/jina-embeddings-v2-base-code"
        return "jinaai/jina-embeddings-v2-base-code"

    def _get_max_chunk_chars(self) -> int:
        """Returns the maximum chunk size in characters based on model's max_length.
        
        Approximates: 1 token ≈ 4 characters for code.
        """
        if self.embedding_model == "baai":
            return 512 * 4  # ~2048 chars
        elif self.embedding_model == "jina":
            return 2048 * 4  # ~8192 chars
        return 8000  # fallback

    @property
    def Model(self):
        """Lazy-loads the embedding model on first access using centralized embedder."""
        if self._model is None:
            from nagato_tools.insight_embedder import _get_fastembed_model
            self._model = _get_fastembed_model(self._get_model_name())
        return self._model

    def init_vector_db(self, db_path: str = None) -> sqlite3.Connection:
        if db_path is None:
            db_path = self.db_path
        self.db_path = db_path
        
        # Ensure the database directory exists
        db_file = Path(self.db_path)
        db_file.parent.mkdir(parents=True, exist_ok=True)
        
        self.conn = sqlite3.connect(self.db_path)
        
        # Load sqlite-vec extension if available AND embedding backend is functional
        self.has_vector_support = False
        if _has_embedding_support():
            try:
                import sqlite_vec
                self.conn.enable_load_extension(True)
                sqlite_vec.load(self.conn)
                self.has_vector_support = True
                logger.debug("sqlite_vec extension loaded successfully")
            except (ImportError, ModuleNotFoundError) as exc:
                logger.debug("sqlite_vec extension not available: %s", exc)
            except Exception as exc:
                logger.warning("Failed to initialize sqlite_vec extension: %s", exc)
                # Log more details about the error for debugging
                import traceback
                logger.debug(f"Detailed traceback: {traceback.format_exc()}")
        else:
            logger.debug("Vector support disabled: fastembed is not installed or available.")

        with self.conn:
            # Existing chunks for vector search - EXTENDED with AST anchoring
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS code_chunks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT,
                    line_number INTEGER,
                    content TEXT,
                    symbol_name TEXT DEFAULT '',
                    node_id TEXT DEFAULT '',
                    chunk_type TEXT DEFAULT 'code'
                )
            """)
            if self.has_vector_support:
                self.conn.execute(f"""
                    CREATE VIRTUAL TABLE IF NOT EXISTS vec_code_chunks USING vec0(
                        chunk_id INTEGER PRIMARY KEY,
                        embedding_vector float[{self.dimension}]
                    )
                """)
            
            # --- NEW: global AST symbol index ---
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS global_symbols (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT,
                    symbol_name TEXT,
                    kind TEXT,
                    line_number INTEGER,
                    signature_text TEXT
                )
            """)
            
            # --- NEW: global callgraph ---
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS global_calls (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    file_path TEXT,
                    caller TEXT,
                    callee TEXT
                )
            """)
            
            # --- NEW: index-freshness ledger ---
            self.conn.execute("""
                CREATE TABLE IF NOT EXISTS indexed_file_meta (
                    file_path TEXT PRIMARY KEY,
                    mtime REAL NOT NULL
                )
            """)
        return self.conn

    def core_nagato_semantic_search(self, query_str: str, limit: int = 3, start_offset: int = 0) -> str:
        """Performs a semantic vector search on the index.

        Converts the search query into a vector and uses the MATCH operator of
        sqlite-vec to find the most semantically similar code snippets.

        Args:
            query_str (str): The search query (e.g., a question or code description).
            limit (int): Maximum number of results to return. Default: 3.
            start_offset (int): Optional zero-based offset into the global ranking.

        Returns:
            str: An LLM-readable formatted list of hits including metadata.
        """
        if not getattr(self, "has_vector_support", False):
            return "Semantic search is unavailable because the 'sqlite-vec' library is not loaded."

        start_offset, limit = _normalize_window(start_offset, limit)
        
        cursor = self.conn.cursor()
        try:
            total_hits = cursor.execute("SELECT COUNT(*) FROM code_chunks").fetchone()[0]
    
            if total_hits == 0:
                return "No matching code snippets found."
    
            if start_offset >= total_hits:
                return (
                    f"Semantic hits for '{query_str}' ({total_hits} total), "
                    f"but none in the requested window [start_offset={start_offset}, limit={limit}]."
                )

    
            # Embed the search term and convert to bytes (offload to thread pool)
            executor = _get_embedding_executor()
            future = executor.submit(_embed_texts, self.Model, [query_str], 32, 1)
            query_vec = next(future.result())
            # Convert to float32 for sqlite-vec (expects 4 bytes per float)
            query_vec_f32 = query_vec.astype(np.float32)
            query_vec_bytes = query_vec_f32.tobytes()
            requested_k = min(total_hits, start_offset + limit)
    
            # KNN search over the virtual table with join on the content table
            cursor.execute(
                """
                SELECT file_path, line_number, content, symbol_name, node_id, chunk_type, distance
                FROM (
                    SELECT c.file_path, c.line_number, c.content, c.symbol_name, c.node_id, c.chunk_type, v.distance
                    FROM vec_code_chunks v
                    JOIN code_chunks c ON c.id = v.chunk_id
                    WHERE embedding_vector MATCH ? AND k = ?
                    ORDER BY distance ASC
                ) ranked
                ORDER BY distance ASC
                LIMIT ? OFFSET ?
            """,
                (query_vec_bytes, requested_k, limit, start_offset),
            )
    
            rows = cursor.fetchall()
        finally:
            cursor.close()

        if not rows:
            return (
                f"Semantic hits for '{query_str}' ({total_hits} total), "
                f"but none in the requested window [start_offset={start_offset}, limit={limit}]."
            )

        header = _format_window_header(
            f"Semantic hits for '{query_str}'",
            total_hits,
            start_offset,
            len(rows),
        )

        results = [
            f"Match in {r[0]} (Line {r[1]}) [Distance: {r[6]:.4f}] Symbol: {r[3] or 'N/A'} Type: {r[5] or 'code'} NodeID: {r[4] or 'N/A'}:\n{r[2][:200]}...\n"
            for r in rows
        ]
        return header + ":\n" + "\n".join(results)

    def _index_single_file(self, abs_path: Path, stored_path: str) -> str:
        """
        Index a single file given its absolute path and the path to store in the DB.
        
        This is the shared per-file indexing logic used by both workspace-scoped
        and external directory indexing.
        
        Args:
            abs_path: Absolute path to the file on disk
            stored_path: Path to store in the database (workspace-relative POSIX or absolute POSIX)
            
        Returns:
            Summary string of the indexing result
        """
        if not abs_path.exists():
            return f"File not found: {abs_path}"

        with abs_path.open("r", encoding="utf-8", errors="replace") as f:
            source_code = f.read()

        # Use analyzer registry for all file types
        from nagato_tools.insight_file_analyzers import get_analyzer_registry
        registry = get_analyzer_registry()
        analysis = registry.analyze_file(source_code, stored_path, abs_path)
        
        if analysis.errors:
            for err in analysis.errors:
                logger.warning(f"Analysis error in {stored_path}: {err}")
            # Continue with partial analysis rather than skipping

        # 1. Fire AST extractions for symbols and calls (Python only)
        extracted_sigs = []
        call_data = {"calls": {}, "called_from": {}}
        is_python_file = abs_path.suffix == ".py"
        
        if is_python_file:
            try:
                sig_extractor = SignatureExtractor(str(abs_path))
                extracted_sigs = sig_extractor.extract()  # returns a list of dicts
                
                cg_builder = CallgraphBuilder(str(abs_path))
                call_data = cg_builder.build()  # returns {"calls": ..., "called_from": ...}
            except Exception as e:
                logger.error(f"AST analysis failed for {stored_path}: {str(e)}")
                raise  # Re-raise to ensure the error is not silently ignored

        # 2. Collect logical code chunks for vector search
        chunks, metas = [], []
        max_chunk_chars = self._get_max_chunk_chars()
        
        # Build a map from qualname to Insight node_id for linking
        insight_node_ids = {}
        try:
            from nagato_tools.config import get_workspace_root
            from nagato_tools.insight_store import InsightStore
            insight_store = InsightStore(workspace_root=get_workspace_root())
            # Get all COMPONENT nodes for this file
            ast_nodes = insight_store.get_ast_nodes(origin_file=stored_path)
            for n in ast_nodes:
                if n.origin_symbol:
                    insight_node_ids[n.origin_symbol] = n.id
        except Exception:
            pass  # Insight not available or no nodes yet
        
        # Use analyzer results for chunking (works for all file types)
        for symbol in analysis.symbols:
            qualname = symbol.qualname
            chunk_type = "function" if symbol.kind in ("function", "method") else "class"
            node_id = insight_node_ids.get(qualname, "")
            
            if getattr(self, "docstring_only", False):
                if symbol.doc:
                    chunks.append(symbol.doc)
                    metas.append({
                        "file": stored_path,
                        "line": symbol.line_start,
                        "name": symbol.name,
                        "symbol_name": qualname,
                        "node_id": node_id,
                        "chunk_type": chunk_type,
                    })
            else:
                # Extract source segment for this symbol
                lines = source_code.splitlines(keepends=True)
                if symbol.line_start > 0 and symbol.line_end >= symbol.line_start:
                    segment = ''.join(lines[symbol.line_start - 1:symbol.line_end])
                    if segment:
                        if len(segment) <= max_chunk_chars:
                            chunk_texts = [segment]
                        else:
                            chunk_texts = _split_large_chunk_ast_aware(source_code, None, max_chunk_chars, segment)
                        
                        for chunk_text in chunk_texts:
                            chunks.append(chunk_text)
                            metas.append({
                                "file": stored_path,
                                "line": symbol.line_start,
                                "name": symbol.name,
                                "symbol_name": qualname,
                                "node_id": node_id,
                                "chunk_type": chunk_type,
                            })
        
        # Also add any chunks from the analyzer (e.g., standalone chunks for non-symbol content)
        for chunk in analysis.chunks:
            chunks.append(chunk.text)
            metas.append({
                "file": stored_path,
                "line": chunk.line_start,
                "name": chunk.symbol_name or f"chunk_{chunk.line_start}",
                "symbol_name": chunk.qualname,
                "node_id": chunk.node_id,
                "chunk_type": chunk.chunk_type,
            })
        
        # If no chunks from analyzer, use sliding-window fallback
        if not chunks:
            lines = source_code.splitlines(keepends=True)
            window_size = max(1, max_chunk_chars // 80)
            overlap = max(1, window_size // 4)
            
            for i in range(0, len(lines), window_size - overlap):
                chunk_lines = lines[i:i + window_size]
                if not chunk_lines:
                    break
                chunk_text = ''.join(chunk_lines)
                if chunk_text.strip():
                    chunks.append(chunk_text)
                    metas.append({
                        "file": stored_path,
                        "line": i + 1,
                        "name": f"chunk_{i // (window_size - overlap)}",
                        "symbol_name": "",
                        "node_id": "",
                        "chunk_type": "standalone",
                    })

        # Write DB entries
        with self.conn:
            cursor = self.conn.cursor()
            
            # Delete any existing prior data for this file to ensure idempotence
            cursor.execute(
                "DELETE FROM vec_code_chunks WHERE chunk_id IN (SELECT id FROM code_chunks WHERE file_path = ?)",
                (stored_path,),
            )
            cursor.execute("DELETE FROM code_chunks WHERE file_path = ?", (stored_path,))
            cursor.execute("DELETE FROM global_symbols WHERE file_path = ?", (stored_path,))
            cursor.execute("DELETE FROM global_calls WHERE file_path = ?", (stored_path,))
            cursor.execute("DELETE FROM indexed_file_meta WHERE file_path = ?", (stored_path,))

            # A) Write vector index (if chunks are present and vector support enabled)
            if chunks and self.has_vector_support:
                # Stream embeddings directly to database to avoid memory explosion
                # Use small batch_size=32 and parallel=1 to keep memory usage low
                for code, meta, vec in zip(chunks, metas, self.Model.embed(chunks, batch_size=32, parallel=1)):
                    cursor.execute(
                        "INSERT INTO code_chunks (file_path, line_number, content, symbol_name, node_id, chunk_type) VALUES (?, ?, ?, ?, ?, ?)",
                        (meta["file"], meta["line"], f"# {meta['name']}\n{code}", meta.get("symbol_name", ""), meta.get("node_id", ""), meta.get("chunk_type", "code")),
                    )
                    # Convert to float32 for sqlite-vec (expects 4 bytes per float)
                    vec_f32 = vec.astype(np.float32)
                    cursor.execute(
                        "INSERT INTO vec_code_chunks (chunk_id, embedding_vector) VALUES (?, ?)",
                        (cursor.lastrowid, vec_f32.tobytes()),
                    )
            
            # B) Write global signatures into the relational table
            for sig in extracted_sigs:
                # Compact the signature for fast LLM access
                decorators = f"@{', @'.join(sig['decorators'])} " if sig['decorators'] else ""
                args = ", ".join([f"{a['name']}: {a['annotation'] or 'Any'}" for a in sig['args']])
                ret = f" -> {sig['returns']}" if sig['returns'] else ""
                doc = f"  # {sig['doc']}" if sig['doc'] else ""
                formatted_sig = f"{decorators}{sig['kind']} {sig['symbol']}({args}){ret}:{doc}"
                
                cursor.execute(
                    """
                    INSERT INTO global_symbols (file_path, symbol_name, kind, line_number, signature_text)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (stored_path, sig["symbol"], sig["kind"], sig["line"], formatted_sig)
                )

            # C) Write global calls (caller -> callee)
            for caller, callees in call_data["calls"].items():
                for callee in callees:
                    cursor.execute(
                        "INSERT INTO global_calls (file_path, caller, callee) VALUES (?, ?, ?)",
                        (stored_path, caller, callee)
                    )

            # D) Write index-freshness ledger
            try:
                mtime = abs_path.stat().st_mtime
            except Exception:
                mtime = 0.0
            
            cursor.execute(
                "INSERT INTO indexed_file_meta (file_path, mtime) VALUES (?, ?)",
                (stored_path, mtime),
            )

        return f"Indexed: {len(chunks)} chunks, {len(extracted_sigs)} symbols in {stored_path}."

    def index_directory_tree(self, root_dir: str, *, external: bool = False, ctx: Optional[Any] = None,
                             progress_callback: Optional[Callable[[int, int, str], None]] = None) -> str:
        """
        Recursively traverses a directory and indexes all Python files.
        
        Args:
            root_dir (str): Path to the target directory. If external=False, this is a relative
                           path within the workspace. If external=True, this is an absolute path.
            external (bool): If True, root_dir is treated as an absolute path outside the workspace.
                           Containment check is skipped. Files are stored with absolute POSIX paths.
                           If False (default), root_dir is resolved relative to workspace_root,
                           containment check is enforced, and files are stored with workspace-relative POSIX paths.
            ctx: Optional session context for workspace root resolution
            progress_callback: Optional callback(current, total, filename) for progress updates
        
        Returns:
            str: Summary of indexing results (e.g., "Indexed 42 files (3 skipped, 0 errors) under <path>.")
        """
        workspace_root = _get_workspace_root(ctx)
        
        if external:
            # External mode: root_dir is already an absolute path
            target_root = Path(root_dir).resolve()
            if not target_root.exists() or not target_root.is_dir():
                return f"ERROR: {root_dir} does not exist or is not a directory."
        else:
            # Workspace mode: resolve relative to workspace_root
            target_root = (workspace_root / root_dir).resolve()
            
            if not target_root.is_relative_to(workspace_root):
                return f"ERROR: Path traversal detected. {root_dir} is outside workspace."
            
            if not target_root.exists() or not target_root.is_dir():
                return f"ERROR: {root_dir} does not exist or is not a directory."

        ignored_dirs = get_ignored_dirs(ctx=ctx)
        
        # Get search_dirs from config for whitelist mode (only applies in workspace mode, not external)
        semantic_config = get_semantic_search_config(ctx=ctx) if not external else None
        search_dirs = semantic_config.search_dirs if semantic_config else []
        
        # Collect files first for progress tracking
        python_files = []
        
        if search_dirs and not external:
            # Whitelist mode: only scan specified subdirectories
            for search_dir in search_dirs:
                search_path = (workspace_root / search_dir).resolve()
                if not search_path.exists() or not search_path.is_dir():
                    continue
                # Ensure search_path is within target_root
                try:
                    search_path.relative_to(target_root)
                except ValueError:
                    continue
                
                for file_path in search_path.rglob("*.py"):
                    parts = file_path.relative_to(target_root).parts
                    if any(part in ignored_dirs or part.startswith(".") for part in parts):
                        continue
                    python_files.append(file_path)
        else:
            # Blacklist mode (default): scan everything except ignored_dirs
            for file_path in target_root.rglob("*.py"):
                parts = file_path.relative_to(target_root).parts
                if any(part in ignored_dirs or part.startswith(".") for part in parts):
                    continue
                python_files.append(file_path)
        
        indexed_count = 0
        skipped_count = 0
        error_count = 0
        total_files = len(python_files)
        
        for i, file_path in enumerate(python_files):
            if external:
                # For external files, store absolute POSIX path
                stored_path = file_path.resolve().as_posix()
            else:
                # For workspace files, store workspace-relative POSIX path
                stored_path = str(file_path.relative_to(workspace_root).as_posix())
            
            # Progress callback
            if progress_callback:
                progress_callback(i + 1, total_files, stored_path)
            
            logger.info(f"Indexing [{i+1}/{total_files}]: {stored_path}")
            
            result = self._index_single_file(file_path, stored_path)
            if "Indexed:" in result:
                indexed_count += 1
            elif "Skipped:" in result or "ERROR:" in result or "not found" in result:
                skipped_count += 1
            else:
                error_count += 1

        return f"Indexed {indexed_count} files ({skipped_count} skipped, {error_count} errors) under {target_root}."

    def nagato_index_file_semantic(self, file_rel_path: str, ctx: Optional[Any] = None) -> str:
        workspace_root = _get_workspace_root(ctx)
        target_file = (workspace_root / file_rel_path).resolve()

        if not target_file.is_relative_to(workspace_root):
            return f"ERROR: Path traversal detected. {file_rel_path} is outside workspace."
            
        file_rel_path = str(target_file.relative_to(workspace_root).as_posix())

        return self._index_single_file(target_file, file_rel_path)

    def update_file_index(self, file_rel_path: str, ctx: Optional[Any] = None) -> str:
        """Prevents drift from code changes made by the agent."""
        return self.nagato_index_file_semantic(file_rel_path, ctx)

    def update_symbol_tables_only(self, file_rel_path: str, ctx: Optional[Any] = None) -> str:
        """Updates only global_symbols and global_calls (no embedding, no ML model). Fast and memory-safe."""
        workspace_root = _get_workspace_root(ctx)
        target_file = (workspace_root / file_rel_path).resolve()

        if not target_file.is_relative_to(workspace_root):
            return f"ERROR: Path traversal detected. {file_rel_path} is outside workspace."

        file_rel_path = str(target_file.relative_to(workspace_root).as_posix())

        if not target_file.exists():
            return f"ERROR: File {file_rel_path} not found."

        # 1. Fire AST extractions for symbols and calls (Python only)
        extracted_sigs = []
        call_data = {"calls": {}, "called_from": {}}
        is_python_file = target_file.suffix == ".py"
        
        if is_python_file:
            try:
                sig_extractor = SignatureExtractor(str(target_file))
                extracted_sigs = sig_extractor.extract()
                
                cg_builder = CallgraphBuilder(str(target_file))
                call_data = cg_builder.build()
            except Exception as e:
                return f"AST analysis failed for {file_rel_path}: {str(e)}"
        else:
            try:
                from nagato_tools.insight_file_analyzers import get_analyzer_registry
            except ModuleNotFoundError as exc:
                if exc.name not in {"fsm.insight", "fsm.insight.file_analyzers", "nagato_tools.insight_file_analyzers"}:
                    raise
                message = f"Symbol update skipped for {file_rel_path}: Insight file analyzers are unavailable."
                logger.warning(message)
                return message

            with target_file.open("r", encoding="utf-8", errors="replace") as f:
                source_code = f.read()
            analysis = get_analyzer_registry().analyze_file(source_code, file_rel_path, target_file)
            for err in analysis.errors:
                logger.warning(f"Analysis error in {file_rel_path}: {err}")

            # For non-Python files, use analyzer symbols and references
            for symbol in analysis.symbols:
                extracted_sigs.append({
                    "symbol": symbol.name,
                    "kind": symbol.kind,
                    "line": symbol.line_start,
                    "decorators": symbol.decorators,
                    "args": [{"name": arg, "annotation": "Any"} for arg in symbol.args],
                    "returns": symbol.returns,
                    "doc": symbol.doc,
                })
            for ref in analysis.references:
                if ref.kind == "CALLS":
                    caller = ref.source_qualname or "<module>"
                    call_data["calls"].setdefault(caller, []).append(ref.target)

        with self.conn:
            cursor = self.conn.cursor()
            cursor.execute("DELETE FROM global_symbols WHERE file_path = ?", (file_rel_path,))
            cursor.execute("DELETE FROM global_calls WHERE file_path = ?", (file_rel_path,))

            for sig in extracted_sigs:
                decorators = f"@{', @'.join(sig['decorators'])} " if sig['decorators'] else ""
                args = ", ".join([f"{a['name']}: {a['annotation'] or 'Any'}" for a in sig['args']])
                ret = f" -> {sig['returns']}" if sig['returns'] else ""
                doc = f"  # {sig['doc']}" if sig['doc'] else ""
                formatted_sig = f"{decorators}{sig['kind']} {sig['symbol']}({args}){ret}:{doc}"
                cursor.execute(
                    "INSERT INTO global_symbols (file_path, symbol_name, kind, line_number, signature_text) VALUES (?, ?, ?, ?, ?)",
                    (file_rel_path, sig["symbol"], sig["kind"], sig["line"], formatted_sig)
                )

            for caller, callees in call_data["calls"].items():
                for callee in callees:
                    cursor.execute(
                        "INSERT INTO global_calls (file_path, caller, callee) VALUES (?, ?, ?)",
                        (file_rel_path, caller, callee)
                    )

        return f"Symbol update: {len(extracted_sigs)} symbols updated in {file_rel_path}."

    def sync_file_all(self, file_rel_path: str, ctx: Optional[Any] = None) -> str:
        """
        Combined single-pass sync: updates both the semantic index (code_chunks, global_symbols, global_calls)
        and the Insight knowledge graph (AST nodes, edges) in one atomic operation.
        
        This eliminates duplicate AST parsing and embedding initialization.
        
        Args:
            file_rel_path: Relative path to the file from workspace root
            ctx: Optional FSM context
            
        Returns:
            Summary string with combined results
        """
        workspace_root = _get_workspace_root(ctx)
        target_file = (workspace_root / file_rel_path).resolve()

        if not target_file.is_relative_to(workspace_root):
            return f"ERROR: Path traversal detected. {file_rel_path} is outside workspace."
            
        file_rel_path = str(target_file.relative_to(workspace_root).as_posix())

        if not target_file.exists():
            return f"ERROR: File {file_rel_path} not found."

        file_size = target_file.stat().st_size
        insight_cfg = get_insight_config(workspace_root / ".nagato" / "functions_config.json")
        max_file_bytes = insight_cfg.get("max_file_bytes", 2 * 1024 * 1024)
        if file_size > max_file_bytes:
            return f"Skipped: {file_rel_path} ({file_size} bytes) exceeds max_file_bytes ({max_file_bytes})"

        # Get semantic search config for batch processing
        semantic_config = get_semantic_search_config(ctx=ctx)
        max_chunk_chars = self._get_max_chunk_chars()

        with target_file.open("r", encoding="utf-8", errors="replace") as f:
            source_code = f.read()

        # Use analyzer registry for all file types
        from nagato_tools.insight_file_analyzers import get_analyzer_registry
        registry = get_analyzer_registry()
        analysis = registry.analyze_file(source_code, file_rel_path, target_file)
        
        if analysis.errors:
            for err in analysis.errors:
                logger.warning(f"Analysis error in {file_rel_path}: {err}")
            # Continue with partial analysis rather than skipping

        # 1. Fire AST extractions for symbols and calls (Python only)
        extracted_sigs = []
        call_data = {"calls": {}, "called_from": {}}
        is_python_file = target_file.suffix == ".py"
        
        if is_python_file:
            try:
                sig_extractor = SignatureExtractor(str(target_file))
                extracted_sigs = sig_extractor.extract()
                
                cg_builder = CallgraphBuilder(str(target_file))
                call_data = cg_builder.build()
            except Exception as e:
                logger.error(f"AST analysis failed for {file_rel_path}: {str(e)}")
                raise

        # 2. Collect logical code chunks for vector search
        chunks, metas = [], []
        max_chunk_chars = self._get_max_chunk_chars()
        
        # Build a map from qualname to Insight node_id for linking
        insight_node_ids = {}
        try:
            from nagato_tools.insight_store import InsightStore
            insight_store = InsightStore(
                workspace_root=workspace_root, session_id=getattr(ctx, "session_id", None)
            )
            try:
                ast_nodes = insight_store.get_ast_nodes(origin_file=file_rel_path)
            finally:
                insight_store.close()
            for n in ast_nodes:
                if n.origin_symbol:
                    insight_node_ids[n.origin_symbol] = n.id
        except Exception:
            pass
        
        # Use analyzer results for chunking (works for all file types)
        for symbol in analysis.symbols:
            qualname = symbol.qualname
            chunk_type = "function" if symbol.kind in ("function", "method") else "class"
            node_id = insight_node_ids.get(qualname, "")
            
            if getattr(self, "docstring_only", False):
                if symbol.doc:
                    chunks.append(symbol.doc)
                    metas.append({
                        "file": file_rel_path,
                        "line": symbol.line_start,
                        "name": symbol.name,
                        "symbol_name": qualname,
                        "node_id": node_id,
                        "chunk_type": chunk_type,
                    })
            else:
                # Extract source segment for this symbol
                lines = source_code.splitlines(keepends=True)
                if symbol.line_start > 0 and symbol.line_end >= symbol.line_start:
                    segment = ''.join(lines[symbol.line_start - 1:symbol.line_end])
                    if segment:
                        if len(segment) <= max_chunk_chars:
                            chunk_texts = [segment]
                        else:
                            chunk_texts = _split_large_chunk_ast_aware(source_code, None, max_chunk_chars, segment)
                        
                        for chunk_text in chunk_texts:
                            chunks.append(chunk_text)
                            metas.append({
                                "file": file_rel_path,
                                "line": symbol.line_start,
                                "name": symbol.name,
                                "symbol_name": qualname,
                                "node_id": node_id,
                                "chunk_type": chunk_type,
                            })
        
        # Also add any chunks from the analyzer (e.g., standalone chunks for non-symbol content)
        for chunk in analysis.chunks:
            chunks.append(chunk.text)
            metas.append({
                "file": file_rel_path,
                "line": chunk.line_start,
                "name": chunk.symbol_name or f"chunk_{chunk.line_start}",
                "symbol_name": chunk.qualname,
                "node_id": chunk.node_id,
                "chunk_type": chunk.chunk_type,
            })
        
        # If no chunks from analyzer, use sliding-window fallback
        if not chunks:
            lines = source_code.splitlines(keepends=True)
            window_size = max(1, max_chunk_chars // 80)
            overlap = max(1, window_size // 4)
            
            for i in range(0, len(lines), window_size - overlap):
                chunk_lines = lines[i:i + window_size]
                if not chunk_lines:
                    break
                chunk_text = ''.join(chunk_lines)
                if chunk_text.strip():
                    chunks.append(chunk_text)
                    metas.append({
                        "file": file_rel_path,
                        "line": i + 1,
                        "name": f"chunk_{i // (window_size - overlap)}",
                        "symbol_name": "",
                        "node_id": "",
                        "chunk_type": "standalone",
                    })

        # 3. Write semantic index DB entries
        with self.conn:
            cursor = self.conn.cursor()
            
            cursor.execute(
                "DELETE FROM vec_code_chunks WHERE chunk_id IN (SELECT id FROM code_chunks WHERE file_path = ?)",
                (file_rel_path,),
            )
            cursor.execute("DELETE FROM code_chunks WHERE file_path = ?", (file_rel_path,))
            cursor.execute("DELETE FROM global_symbols WHERE file_path = ?", (file_rel_path,))
            cursor.execute("DELETE FROM global_calls WHERE file_path = ?", (file_rel_path,))
            cursor.execute("DELETE FROM indexed_file_meta WHERE file_path = ?", (file_rel_path,))

            if chunks and self.has_vector_support:
                embed_batch_size = semantic_config.batch_size if semantic_config else 32
                for code, meta, vec in zip(chunks, metas, self.Model.embed(chunks, batch_size=embed_batch_size, parallel=1)):
                    cursor.execute(
                        "INSERT INTO code_chunks (file_path, line_number, content, symbol_name, node_id, chunk_type) VALUES (?, ?, ?, ?, ?, ?)",
                        (meta["file"], meta["line"], f"# {meta['name']}\n{code}", meta.get("symbol_name", ""), meta.get("node_id", ""), meta.get("chunk_type", "code")),
                    )
                    vec_f32 = vec.astype(np.float32)
                    cursor.execute(
                        "INSERT INTO vec_code_chunks (chunk_id, embedding_vector) VALUES (?, ?)",
                        (cursor.lastrowid, vec_f32.tobytes()),
                    )
            
            for sig in extracted_sigs:
                decorators = f"@{', @'.join(sig['decorators'])} " if sig['decorators'] else ""
                args = ", ".join([f"{a['name']}: {a['annotation'] or 'Any'}" for a in sig['args']])
                ret = f" -> {sig['returns']}" if sig['returns'] else ""
                doc = f"  # {sig['doc']}" if sig['doc'] else ""
                formatted_sig = f"{decorators}{sig['kind']} {sig['symbol']}({args}){ret}:{doc}"
                
                cursor.execute(
                    """
                    INSERT INTO global_symbols (file_path, symbol_name, kind, line_number, signature_text)
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (file_rel_path, sig["symbol"], sig["kind"], sig["line"], formatted_sig)
                )

            for caller, callees in call_data["calls"].items():
                for callee in callees:
                    cursor.execute(
                        "INSERT INTO global_calls (file_path, caller, callee) VALUES (?, ?, ?)",
                        (file_rel_path, caller, callee)
                    )

            try:
                mtime = target_file.stat().st_mtime
            except Exception:
                mtime = 0.0
            
            cursor.execute(
                "INSERT INTO indexed_file_meta (file_path, mtime) VALUES (?, ?)",
                (file_rel_path, mtime),
            )

        # 4. Sync to Insight knowledge graph
        insight_result = ""
        try:
            from nagato_tools.insight_ast_bridge import ASTInsightBridge
            from nagato_tools.insight_store import InsightStore

            store = InsightStore(
                workspace_root=workspace_root, session_id=getattr(ctx, "session_id", None),
                action_context=getattr(ctx, "active_action", None) or getattr(ctx, "action_context", None)
            )
            try:
                bridge = ASTInsightBridge(
                    store=store, workspace_root=workspace_root, ignored_dirs=get_ignored_dirs(ctx=ctx)
                )
                insight_result = bridge.sync_file(target_file, flush_embeds=True)
            finally:
                store.close()
        except Exception as e:
            logger.warning(f"Insight sync failed for {file_rel_path}: {str(e)}")
            insight_result = f"Insight sync failed: {str(e)}"

        return f"Indexed: {len(chunks)} chunks, {len(extracted_sigs)} symbols in {file_rel_path}. Insight: {insight_result}"

    def sync_directory_all(self, root_dir: str = ".", *, external: bool = False, ctx: Optional[Any] = None,
                           progress_callback: Optional[Callable[[int, int, str], None]] = None) -> str:
        """
        Combined single-pass sync for an entire directory tree: updates both the semantic index 
        (code_chunks, global_symbols, global_calls) and the Insight knowledge graph (AST nodes, edges)
        in one atomic operation per file.
        
        This eliminates duplicate AST parsing and embedding initialization across the entire project.
        
        Args:
            root_dir: Path to the target directory (relative to workspace root, or absolute if external=True)
            external: If True, root_dir is treated as an absolute path outside the workspace
            ctx: Optional session context for workspace root resolution
            progress_callback: Optional callback(current, total, filename) for progress updates
        
        Returns:
            Summary string with combined results
        """
        workspace_root = _get_workspace_root(ctx)
        
        if external:
            target_root = Path(root_dir).resolve()
            if not target_root.exists() or not target_root.is_dir():
                return f"ERROR: {root_dir} does not exist or is not a directory."
        else:
            target_root = (workspace_root / root_dir).resolve()
            if not target_root.is_relative_to(workspace_root):
                return f"ERROR: Path traversal detected. {root_dir} is outside workspace. Workspace root: {workspace_root}"
            if not target_root.exists() or not target_root.is_dir():
                return f"ERROR: {root_dir} does not exist or is not a directory. Resolved path: {target_root}. Workspace root: {workspace_root}"

        # Get ignored_dirs and search_dirs from functions_config.json (works for both FSM and standalone)
        ignored_dirs = get_ignored_dirs(ctx=ctx)
        ignored_extensions = get_ignored_extensions(ctx=ctx)
        ignored_files = get_ignored_files(ctx=ctx)
        semantic_config = get_semantic_search_config(ctx=ctx)
        search_dirs = semantic_config.search_dirs if semantic_config else []
        
        # Get all supported extensions from analyzer registry
        from nagato_tools.insight_file_analyzers import get_analyzer_registry
        registry = get_analyzer_registry()
        supported_extensions = set(registry.get_supported_extensions())
        
        # First pass: create DIRECTORY nodes for all directories in the tree
        # We need to create them in order from root to leaves so parent directories exist
        dir_paths = []
        seen_dirs: set[str] = set()
        files_to_sync = []  # files with supported extensions (full analysis)
        unsupported_files = []  # files without supported extensions (FILE node only)
        
        def collect_dirs_and_files(search_root: Path):
            for root, dirs, files in os.walk(str(search_root)):
                # Prune ignored directories in-place
                dirs[:] = [
                    d for d in dirs
                    if d not in ignored_dirs and not d.startswith(".")
                ]
                
                # Get relative path of this directory
                try:
                    rel_dir = str(Path(root).relative_to(workspace_root)).replace("\\", "/")
                except ValueError:
                    rel_dir = str(root).replace("\\", "/")
                
                if rel_dir != "." and rel_dir != target_root.as_posix().replace("\\", "/"):
                    dir_paths.append(rel_dir)
                    seen_dirs.add(rel_dir)
                
                # Collect ALL files, not just supported extensions
                for file in files:
                    file_path = Path(root) / file
                    parts = file_path.relative_to(target_root).parts
                    if any(part in ignored_dirs or part.startswith(".") for part in parts):
                        continue
                    
                    ext = file_path.suffix.lower()
                    rel_path = str(file_path.relative_to(workspace_root)).replace("\\", "/")
                    
                    # Skip ignored extensions
                    if ext in ignored_extensions:
                        continue
                    
                    # Skip ignored file patterns
                    import fnmatch
                    if any(fnmatch.fnmatch(file, pattern) for pattern in ignored_files):
                        continue
                    
                    if ext in supported_extensions:
                        files_to_sync.append(file_path)
                    else:
                        unsupported_files.append((rel_path, file_path))
        
        if search_dirs and not external:
            # Whitelist mode: only scan specified subdirectories
            for search_dir in search_dirs:
                search_path = (workspace_root / search_dir).resolve()
                if not search_path.exists() or not search_path.is_dir():
                    continue
                try:
                    search_path.relative_to(target_root)
                except ValueError:
                    continue
                collect_dirs_and_files(search_path)
        else:
            # Blacklist mode (default): scan everything except ignored_dirs
            collect_dirs_and_files(target_root)
        
        # Sort directories by depth (shallowest first) so parents are created before children
        dir_paths.sort(key=lambda p: p.count("/"))
        
        # Create DIRECTORY nodes and CONTAINS edges between directories
        try:
            from nagato_tools.insight_ast_bridge import ASTInsightBridge
            from nagato_tools.insight_store import InsightStore
            from nagato_tools.insight_models import NodeType, RelationType
            
            store = InsightStore(
                workspace_root=workspace_root, session_id=getattr(ctx, "session_id", None),
                action_context=getattr(ctx, "active_action", None) or getattr(ctx, "action_context", None)
            )
            try:
                bridge = ASTInsightBridge(
                    store=store, workspace_root=workspace_root, ignored_dirs=ignored_dirs
                )
                
                for rel_dir in dir_paths:
                    parent_rel = str(Path(rel_dir).parent).replace("\\", "/")
                    if parent_rel == ".":
                        parent_rel = ""
                    
                    # Upsert DIRECTORY node
                    dir_node, created, changed = store.upsert_ast_node(
                        origin_file=rel_dir,
                        origin_symbol="",
                        node_type=NodeType.DIRECTORY,
                        title=rel_dir,
                        summary=f"Directory: {rel_dir}",
                        mtime=0.0,
                        content_hash="",
                    )
                    bridge._embed_node(dir_node)
                    
                    # Create CONTAINS edge from parent directory to this directory
                    if parent_rel:
                        parent_nodes = store.search_nodes(parent_rel, limit=1, include_orphaned=True)
                        parent_node = None
                        for n in parent_nodes:
                            if n.type == NodeType.DIRECTORY and n.origin_file == parent_rel:
                                parent_node = n
                                break
                        if parent_node:
                            if not bridge._edge_exists(parent_node.id, dir_node.id, RelationType.CONTAINS):
                                store.create_edge(
                                    parent_node.id,
                                    dir_node.id,
                                    RelationType.CONTAINS,
                                    f"{parent_rel} contains {rel_dir}",
                                    created_by="ast",
                                )
            finally:
                store.close()
        except Exception as e:
            logger.warning(f"Failed to create directory nodes: {str(e)}")
        
        indexed_count = 0
        skipped_count = 0
        error_count = 0
        total_files = len(files_to_sync)
        
        # Get batch config for memory management
        batch_size = semantic_config.batch_size if semantic_config else 50
        max_memory_mb = semantic_config.max_memory_mb if semantic_config else 512
        
        # Process files in batches to limit memory usage
        for batch_start in range(0, total_files, batch_size):
            batch_end = min(batch_start + batch_size, total_files)
            batch_files = files_to_sync[batch_start:batch_end]
            
            for i, file_path in enumerate(batch_files):
                global_idx = batch_start + i
                if external:
                    stored_path = file_path.resolve().as_posix()
                else:
                    stored_path = str(file_path.relative_to(workspace_root).as_posix())
                
                if progress_callback:
                    progress_callback(global_idx + 1, total_files, stored_path)
                
                logger.info(f"Syncing [{global_idx+1}/{total_files}]: {stored_path}")
                
                try:
                    # Use the single-file sync method
                    result = self.sync_file_all(stored_path, ctx)
                    if "Indexed:" in result:
                        indexed_count += 1
                    elif "Skipped:" in result or "ERROR:" in result or "not found" in result:
                        skipped_count += 1
                    else:
                        error_count += 1
                except Exception as e:
                    logger.error(f"Failed to sync {stored_path}: {str(e)}")
                    error_count += 1
            
            # Force garbage collection between batches to release memory
            import gc
            gc.collect()
            
            # Optional: check memory usage and warn if approaching limit
            try:
                import psutil
                process = psutil.Process()
                mem_mb = process.memory_info().rss / (1024 * 1024)
                if mem_mb > max_memory_mb:
                    logger.warning(f"Memory usage ({mem_mb:.0f} MB) exceeds limit ({max_memory_mb} MB) after batch {batch_start//batch_size + 1}")
            except ImportError:
                pass  # psutil not available, skip memory check
        
        # Second pass: create FILE nodes for unsupported file types (images, videos, CAD, etc.)
        # These files don't get full analysis but should still have FILE nodes in the Insight graph
        for rel_path, file_path in unsupported_files:
            try:
                if progress_callback:
                    progress_callback(indexed_count + skipped_count + error_count + 1, 
                                    total_files + len(unsupported_files), rel_path)
                
                logger.info(f"Syncing (FILE node only) [{indexed_count + skipped_count + error_count + 1}/{total_files + len(unsupported_files)}]: {rel_path}")
                
                # Create FILE node directly in Insight graph
                from nagato_tools.insight_store import InsightStore
                from nagato_tools.insight_models import NodeType, RelationType
                from nagato_tools.insight_ast_bridge import ASTInsightBridge
                
                store = InsightStore(
                    workspace_root=workspace_root, session_id=getattr(ctx, "session_id", None),
                    action_context=getattr(ctx, "active_action", None) or getattr(ctx, "action_context", None)
                )
                try:
                    bridge = ASTInsightBridge(
                        store=store, workspace_root=workspace_root, ignored_dirs=ignored_dirs
                    )
                    
                    mtime = file_path.stat().st_mtime
                    file_hash = ""
                    try:
                        import hashlib
                        file_hash = hashlib.sha256(file_path.read_bytes()).hexdigest()
                    except Exception:
                        pass
                    
                    # Upsert FILE node
                    file_node, created, changed = store.upsert_ast_node(
                        origin_file=rel_path,
                        origin_symbol="",
                        node_type=NodeType.FILE,
                        title=rel_path,
                        summary=f"File: {rel_path}",
                        mtime=mtime,
                        content_hash=file_hash,
                    )
                    bridge._embed_node(file_node)
                    
                    # Create CONTAINS edge from parent directory to this file
                    parent_rel = str(Path(rel_path).parent).replace("\\", "/")
                    if parent_rel != ".":
                        parent_nodes = store.search_nodes(parent_rel, limit=1, include_orphaned=True)
                        parent_node = None
                        for n in parent_nodes:
                            if n.type == NodeType.DIRECTORY and n.origin_file == parent_rel:
                                parent_node = n
                                break
                        if parent_node:
                            if not bridge._edge_exists(parent_node.id, file_node.id, RelationType.CONTAINS):
                                store.create_edge(
                                    parent_node.id,
                                    file_node.id,
                                    RelationType.CONTAINS,
                                    f"{parent_rel} contains {rel_path}",
                                    created_by="ast",
                                )
                    
                    if created:
                        indexed_count += 1
                    else:
                        skipped_count += 1
                        
                finally:
                    store.close()
                    
            except Exception as e:
                logger.error(f"Failed to sync unsupported file {rel_path}: {str(e)}")
                error_count += 1
        
        return f"Synced {indexed_count} files ({skipped_count} skipped, {error_count} errors) under {target_root}."

    def rebuild_symbol_db(self, target_dir: str = None, ctx: Optional[Any] = None,
                          progress_callback: Optional[Callable[[int, int, str], None]] = None) -> str:
        """
        Full rebuild of the SQLite and vector index.
        Deletes the relevant tables and re-indexes all found supported files.
        
        Args:
            target_dir: Optional directory to rebuild (relative to workspace root)
            ctx: Optional FSM context
            progress_callback: Optional callback(current, total, filename) for progress updates
        """
        workspace_root = _get_workspace_root(ctx)
        
        # Determine the scan root using the new precedence chain
        if target_dir:
            scan_root = (workspace_root / target_dir).resolve()
            
            if not scan_root.is_relative_to(workspace_root):
                return nagato_error("Path traversal detected. Target directory is outside workspace.", tool="nagato_rebuild_symbol_db")
            
            if not scan_root.exists() or not scan_root.is_dir():
                return nagato_error(
                    f"Directory '{target_dir}' does not exist or is not a folder.",
                    tool="nagato_rebuild_symbol_db",
                )
        else:
            # Use the resolved semantic search root (respects session override, config, fallback)
            scan_root = resolve_semantic_search_root(ctx, workspace_root)

        # Get all supported extensions from analyzer registry
        from nagato_tools.insight_file_analyzers import get_analyzer_registry
        registry = get_analyzer_registry()
        supported_extensions = set(registry.get_supported_extensions())
        
        # Collect supported files to process
        files_to_process = []
        ignored_dirs = get_ignored_dirs(ctx=ctx)
        semantic_config = get_semantic_search_config(ctx=ctx)
        search_dirs = semantic_config.search_dirs if semantic_config else []
        
        if search_dirs:
            # Whitelist mode: only scan specified subdirectories
            for search_dir in search_dirs:
                search_path = (workspace_root / search_dir).resolve()
                if not search_path.exists() or not search_path.is_dir():
                    continue
                # Ensure search_path is within workspace_root (or scan_root if target_dir specified)
                base_root = scan_root if target_dir else workspace_root
                try:
                    search_path.relative_to(base_root)
                except ValueError:
                    # search_dir points outside allowed root, skip
                    continue
                
                # Check if the search_dir itself is in ignored_dirs - if so, skip it (ignored_dirs wins)
                search_dir_name = search_dir.rstrip('/')
                if search_dir_name in ignored_dirs:
                    continue
                
                for file_path in search_path.rglob("*"):
                    if not file_path.is_file():
                        continue
                    ext = file_path.suffix.lower()
                    if ext not in supported_extensions:
                        continue
                    # In whitelist mode, we don't apply ignored_dirs to the whitelisted paths themselves.
                    # The whitelist takes precedence. We only filter out hidden dirs (starting with .)
                    if scan_root.is_relative_to(workspace_root):
                        try:
                            parts = file_path.relative_to(workspace_root).parts
                        except ValueError:
                            parts = file_path.relative_to(scan_root).parts
                    else:
                        parts = file_path.relative_to(scan_root).parts
                    
                    # Only skip hidden directories (starting with .)
                    if any(part.startswith(".") for part in parts):
                        continue
                    files_to_process.append(file_path)
        else:
            # Blacklist mode (default): scan everything except ignored_dirs
            for file_path in scan_root.rglob("*"):
                if not file_path.is_file():
                    continue
                ext = file_path.suffix.lower()
                if ext not in supported_extensions:
                    continue
                # For files under workspace_root, check ignored_dirs using workspace-relative parts
                # For external files, check ignored_dirs using parts relative to scan_root
                if scan_root.is_relative_to(workspace_root):
                    try:
                        parts = file_path.relative_to(workspace_root).parts
                    except ValueError:
                        # File is outside workspace_root (shouldn't happen in this branch)
                        parts = file_path.relative_to(scan_root).parts
                else:
                    parts = file_path.relative_to(scan_root).parts
                    
                if any(part in ignored_dirs or part.startswith(".") for part in parts):
                    continue
                files_to_process.append(file_path)
        
        # Delete existing data for these files
        with self.conn:
            cursor = self.conn.cursor()
            for file_path in files_to_process:
                try:
                    if scan_root.is_relative_to(workspace_root):
                        file_rel_path = str(file_path.relative_to(workspace_root).as_posix())
                    else:
                        file_rel_path = file_path.resolve().as_posix()
                    cursor.execute(
                        "DELETE FROM vec_code_chunks WHERE chunk_id IN (SELECT id FROM code_chunks WHERE file_path = ?)",
                        (file_rel_path,),
                    )
                    cursor.execute("DELETE FROM code_chunks WHERE file_path = ?", (file_rel_path,))
                    cursor.execute("DELETE FROM global_symbols WHERE file_path = ?", (file_rel_path,))
                    cursor.execute("DELETE FROM global_calls WHERE file_path = ?", (file_rel_path,))
                    cursor.execute("DELETE FROM indexed_file_meta WHERE file_path = ?", (file_rel_path,))
                except Exception as e:
                    logger.error(f"Failed to delete existing data for file {file_path}: {str(e)}")
                    # Re-raise to ensure the error is not silently ignored
                    raise

        indexed_count = 0
        error_count = 0
        total_files = len(files_to_process)
        for i, file_path in enumerate(files_to_process):
            try:
                if scan_root.is_relative_to(workspace_root):
                    file_rel_path = str(file_path.relative_to(workspace_root).as_posix())
                else:
                    file_rel_path = file_path.resolve().as_posix()
                
                # Progress callback
                if progress_callback:
                    progress_callback(i + 1, total_files, file_rel_path)
                
                logger.info(f"Indexing [{i+1}/{total_files}]: {file_rel_path}")
                
                res = self.nagato_index_file_semantic(file_rel_path, ctx)
                if "Indexed:" in res:
                    indexed_count += 1
                else:
                    error_count += 1
            except Exception as e:
                logger.error(f"Failed to process file {file_path}: {str(e)}")
                error_count += 1

        return f"SUCCESS: symbol database re-indexed. {indexed_count} files processed successfully, {error_count} errors."

    def ensure_index_current(self, target_dir: str = None, ctx: Optional[Any] = None,
                             progress_callback: Optional[Callable[[int, int, str], None]] = None) -> str:
        """
        Ensures the semantic index is current by scanning the codebase and re-indexing any new/changed files,
        and purging deleted files from the index.
        
        Args:
            target_dir: Optional directory to check (relative to workspace root)
            ctx: Optional FSM context
            progress_callback: Optional callback(current, total, filename) for progress updates
        """
        # Read auto_index from get_semantic_search_config()
        config = get_semantic_search_config(ctx=ctx)
        if not getattr(config, "auto_index", True):
            return "AUTO-INDEX: disabled by config. WARNING: search results may be stale."

        workspace_root = _get_workspace_root(ctx)
        
        # Determine the scan root using the new precedence chain
        if target_dir:
            scan_root = (workspace_root / target_dir).resolve()
            if not scan_root.is_relative_to(workspace_root):
                return nagato_error("Path traversal detected. Target directory is outside workspace.", tool="ensure_index_current")
            if not scan_root.exists() or not scan_root.is_dir():
                return f"ERROR: Directory '{target_dir}' does not exist or is not a folder."
            target_dir_rel = str(scan_root.relative_to(workspace_root).as_posix())
            if target_dir_rel == ".":
                target_dir_prefix = ""
            else:
                target_dir_prefix = target_dir_rel if target_dir_rel.endswith("/") else target_dir_rel + "/"
            is_external = False
        else:
            # Use the resolved semantic search root (respects session override, config, fallback)
            scan_root = resolve_semantic_search_root(ctx, workspace_root)
            target_dir_rel = ""
            target_dir_prefix = ""
            is_external = not scan_root.is_relative_to(workspace_root)

        # Cheap first check: empty DB and meta?
        cursor = self.conn.cursor()
        try:
            cursor.execute("SELECT COUNT(*) FROM code_chunks")
            chunks_count = cursor.fetchone()[0]
            cursor.execute("SELECT COUNT(*) FROM indexed_file_meta")
            meta_count = cursor.fetchone()[0]
        except Exception:
            chunks_count = 0
            meta_count = 0
        finally:
            cursor.close()

        if chunks_count == 0 and meta_count == 0:
            rebuild_res = self.rebuild_symbol_db(target_dir, ctx)
            return f"AUTO-INDEX (first build): {rebuild_res}"

        try:
            cursor = self.conn.cursor()
            try:
                cursor.execute("SELECT file_path, mtime FROM indexed_file_meta")
                all_ledger = cursor.fetchall()
            finally:
                cursor.close()

            ledger = {}
            for fp, m_time in all_ledger:
                if target_dir:
                    if fp == target_dir_rel or fp.startswith(target_dir_prefix):
                        ledger[fp] = m_time
                else:
                    ledger[fp] = m_time

            unsupported_stale = sum(1 for path, mtime in ledger.items()
                                    if mtime == -1 and Path(path).suffix.lower() != ".py"
                                    and (Path(path) if is_external else workspace_root / path).exists())
            to_reindex = []
            ignored_dirs = get_ignored_dirs(ctx=ctx)
            current_files_rel = set()
            
            # Get search_dirs from config for whitelist mode
            semantic_config = get_semantic_search_config(ctx=ctx)
            search_dirs = semantic_config.search_dirs if semantic_config else []
            
            # Get all supported extensions from analyzer registry
            from nagato_tools.insight_file_analyzers import get_analyzer_registry
            registry = get_analyzer_registry()
            supported_extensions = set(registry.get_supported_extensions())
            
            if search_dirs:
                # Whitelist mode: only scan specified subdirectories
                for search_dir in search_dirs:
                    search_path = (workspace_root / search_dir).resolve()
                    if not search_path.exists() or not search_path.is_dir():
                        continue
                    base_root = scan_root if target_dir else workspace_root
                    try:
                        search_path.relative_to(base_root)
                    except ValueError:
                        continue
                    
                    # Check if the search_dir itself is in ignored_dirs - if so, skip it (ignored_dirs wins)
                    search_dir_name = search_dir.rstrip('/')
                    if search_dir_name in ignored_dirs:
                        continue
                    
                    for file_path in search_path.rglob("*"):
                        if not file_path.is_file():
                            continue
                        ext = file_path.suffix.lower()
                        if ext not in supported_extensions:
                            continue
                        if scan_root.is_relative_to(workspace_root):
                            try:
                                parts = file_path.relative_to(workspace_root).parts
                            except ValueError:
                                parts = file_path.relative_to(scan_root).parts
                        else:
                            parts = file_path.relative_to(scan_root).parts
                        
                        # Only skip hidden directories (starting with .)
                        if any(part.startswith(".") for part in parts):
                            continue
                        
                        if scan_root.is_relative_to(workspace_root):
                            file_rel_path = str(file_path.relative_to(workspace_root).as_posix())
                        else:
                            file_rel_path = file_path.resolve().as_posix()
                            
                        current_files_rel.add(file_rel_path)
                        
                        try:
                            mtime = file_path.stat().st_mtime
                        except Exception:
                            mtime = 0.0
                        
                        if file_rel_path not in ledger:
                            to_reindex.append(file_rel_path)
                        elif mtime != ledger[file_rel_path]:
                            to_reindex.append(file_rel_path)
            else:
                # Blacklist mode (default): scan everything except ignored_dirs
                for file_path in scan_root.rglob("*"):
                    if not file_path.is_file():
                        continue
                    ext = file_path.suffix.lower()
                    if ext not in supported_extensions:
                        continue
                    # For files under workspace_root, check ignored_dirs using workspace-relative parts
                    # For external files, check ignored_dirs using parts relative to scan_root
                    if scan_root.is_relative_to(workspace_root):
                        try:
                            parts = file_path.relative_to(workspace_root).parts
                        except ValueError:
                            parts = file_path.relative_to(scan_root).parts
                    else:
                        parts = file_path.relative_to(scan_root).parts
                        
                    if any(part in ignored_dirs or part.startswith(".") for part in parts):
                        continue
                    
                    if scan_root.is_relative_to(workspace_root):
                        file_rel_path = str(file_path.relative_to(workspace_root).as_posix())
                    else:
                        file_rel_path = file_path.resolve().as_posix()
                        
                    current_files_rel.add(file_rel_path)
                    
                    try:
                        mtime = file_path.stat().st_mtime
                    except Exception:
                        mtime = 0.0
                    
                    if file_rel_path not in ledger:
                        to_reindex.append(file_rel_path)
                    elif mtime != ledger[file_rel_path]:
                        to_reindex.append(file_rel_path)

            # Purge deleted files
            to_purge = []
            for ledger_path in ledger:
                if is_external:
                    # For external paths, ledger_path is already absolute
                    actual_path = Path(ledger_path)
                else:
                    actual_path = workspace_root / ledger_path
                if not actual_path.exists():
                    to_purge.append(ledger_path)

            if not to_reindex and not to_purge:
                if unsupported_stale:
                    return (f"WARNING: {unsupported_stale} non-Python file(s) need semantic reindexing; "
                            "search results may be stale.")
                return ""

            # Delete purge files
            if to_purge:
                with self.conn:
                    cursor = self.conn.cursor()
                    for file_rel_path in to_purge:
                        cursor.execute(
                            "DELETE FROM vec_code_chunks WHERE chunk_id IN (SELECT id FROM code_chunks WHERE file_path = ?)",
                            (file_rel_path,),
                        )
                        cursor.execute("DELETE FROM code_chunks WHERE file_path = ?", (file_rel_path,))
                        cursor.execute("DELETE FROM global_symbols WHERE file_path = ?", (file_rel_path,))
                        cursor.execute("DELETE FROM global_calls WHERE file_path = ?", (file_rel_path,))
                        cursor.execute("DELETE FROM indexed_file_meta WHERE file_path = ?", (file_rel_path,))

            # Re-index files
            updated_count = 0
            skipped_count = 0
            total_to_reindex = len(to_reindex)
            for i, file_rel_path in enumerate(to_reindex):
                try:
                    # Progress callback
                    if progress_callback:
                        progress_callback(i + 1, total_to_reindex, file_rel_path)
                    
                    logger.info(f"Auto-indexing [{i+1}/{total_to_reindex}]: {file_rel_path}")
                    
                    res = self.nagato_index_file_semantic(file_rel_path, ctx)
                    if "Skipped:" in res or "ERROR:" in res or "not found" in res:
                        skipped_count += 1
                    else:
                        updated_count += 1
                except Exception as e:
                    print(f"Error auto-indexing file {file_rel_path}: {e}")
                    skipped_count += 1

            unchanged_count = len(current_files_rel) - len(to_reindex)
            if unchanged_count < 0:
                unchanged_count = 0
            return (f"AUTO-INDEX: {updated_count} updated, {len(to_purge)} removed, "
                    f"{unchanged_count} unchanged, {skipped_count} skipped."
                    + (f" WARNING: {unsupported_stale} non-Python file(s) need semantic reindexing."
                       if unsupported_stale else "")
                    + (" WARNING: search results may be stale." if skipped_count or unsupported_stale else ""))

        except Exception as e:
            # Broad rescue so search can proceed even if auto-indexing blows up
            print(f"Warning: Auto-index check failed: {e}")
            return f"AUTO-INDEX FAIL: {e}. WARNING: search results may be stale."
__all__ = []
