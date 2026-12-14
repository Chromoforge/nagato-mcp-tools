"""
Configuration loader for functions_internal modules.

Loads function-specific configuration from .nagato/functions_config.json
with sensible defaults for standalone usage.
"""

import json
from pathlib import Path
from typing import Any, Dict, Optional
from dataclasses import dataclass, field

DEFAULT_IGNORED_DIRS = (
    ".venv", "venv", "env", ".git", "__pycache__", ".pytest_cache",
    ".egg-info", "rpgproxy.egg-info", "dist", "build", "node_modules",
    "webui_dist",
)

DEFAULT_IGNORED_EXTENSIONS = (
    ".log", ".tmp", ".temp", ".bak", ".swp", ".swo", ".cache",
    ".pid", ".lock", ".DS_Store", ".class", ".pyc", ".pyo",
)

DEFAULT_IGNORED_FILES = (
    "*.log", "*.tmp", "*.temp", "*.bak", "*.swp", "*.swo",
    "*.pid", "*.lock", "*.class", "*.pyc", "*.pyo", "*.json",
    "Thumbs.db", "desktop.ini", "ehthumbs.db",
)


def _get_workspace_root(ctx: Optional[Any] = None) -> Path:
    """Get workspace root from context or fall back to config_paths."""
    if ctx is not None and hasattr(ctx, 'workspace_root'):
        return ctx.workspace_root
    from nagato_tools.config import get_workspace_root as config_get_workspace_root
    return config_get_workspace_root()


@dataclass
class SemanticSearchConfig:
    """Configuration for semantic search functionality."""
    db_path: str = ".nagato/nagato_codebase.db"
    embedding_model: str = "jina"  # "baai" or "jina"
    model_cache_dir: str = ".nagato/models"
    dimension: int = 768  # Jina default, will be updated based on model
    auto_index: bool = True
    search_root: str = ""  # Optional override for semantic search base directory
    search_dirs: list[str] = field(default_factory=list)  # Optional whitelist of subdirs to index (relative to search_root)
    docstring_only: bool = True  # If True, only embed docstrings instead of full function/class bodies
    max_file_bytes: int = 2 * 1024 * 1024  # 2MB default max file size to process
    batch_size: int = 50  # Number of files to process per batch (limits memory)
    max_memory_mb: int = 512  # Soft memory limit per batch in MB

    def __post_init__(self):
        # Set dimension based on model if not explicitly set
        if self.embedding_model.lower() == "baai":
            self.dimension = 384
        elif self.embedding_model.lower() == "jina":
            self.dimension = 768


@dataclass
class LintConfig:
    """Configuration for linting functionality."""
    enabled: bool = True
    soft_mode: bool = True  # Soft mode: warnings only, don't fail on lint issues
    auto_fix: bool = False  # Auto-fix lint issues with ruff --fix
    ruff_path: str = "ruff"  # Path to ruff executable (or just "ruff" if in PATH)
    select: list[str] = field(default_factory=list)  # Specific rules to enable (empty = all)
    ignore: list[str] = field(default_factory=list)  # Specific rules to ignore


@dataclass
class WikipediaConfig:
    """Configuration for local Wikipedia vector database."""
    db_path: str = ""  # If empty, defaults to ~/.nagato/wikipedia/vec.db
    embedding_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    dimension: int = 384
    dump_cache_dir: str = ""  # If empty, defaults to ~/.nagato/wikipedia/dumps
    chunk_size: int = 512  # Paragraph/chunk target token length


@dataclass
class LawConfig:
    """Configuration for local German Law & Decisions vector database."""
    db_path: str = ""  # If empty, defaults to ~/.nagato/law/hybrid.db
    default_model: str = "intfloat/multilingual-e5-large"
    models: list[str] = field(default_factory=lambda: [
        "intfloat/multilingual-e5-large",
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
        "BAAI/bge-small-en-v1.5",
    ])
    packs: dict[str, list[str]] = field(default_factory=lambda: {
        "core": ["bgb", "stgb", "gg", "zpo", "hgb", "bnoto"],
        "social": ["sgb_1", "sgb_2", "sgb_3", "sgb_4", "sgb_5", "sgb_6", "sgb_7", "sgb_8", "sgb_9_2018", "sgb_10", "sgb_11", "sgb_12", "sgb_14"],
        "labor": ["arbzg", "kschg", "betrvg", "entgfg", "muschg", "burlg", "tvog"],
        "admin": ["vwgo", "vwvfg", "bverfg", "thrg", "uvg"],
        "cases_bgh": ["bgh"],
        "cases_bverfg": ["bverfg"],
        "cases_bagh": ["bag"],
        "cases_bshg": ["bsg"],
    })


@dataclass
class AnimeConfig:
    """Configuration for local Anime metadata vector database."""
    db_path: str = ""  # If empty, defaults to ~/.nagato/anime/hybrid.db
    default_model: str = "sentence-transformers/all-MiniLM-L6-v2"
    models: list[str] = field(default_factory=lambda: [
        "sentence-transformers/all-MiniLM-L6-v2",
        "intfloat/multilingual-e5-small",
        "BAAI/bge-small-en-v1.5",
    ])
    packs: dict[str, list[str]] = field(default_factory=lambda: {
        "all": [],
        "tv": ["TV"],
        "movie": ["MOVIE"],
        "ova": ["OVA"],
        "ona": ["ONA"],
        "special": ["SPECIAL"],
        "finished": ["FINISHED"],
        "ongoing": ["ONGOING"],
        "upcoming": ["UPCOMING"],
        "2020s": ["2020", "2021", "2022", "2023", "2024", "2025", "2026"],
        "2010s": ["2010", "2011", "2012", "2013", "2014", "2015", "2016", "2017", "2018", "2019"],
        "2000s": ["2000", "2001", "2002", "2003", "2004", "2005", "2006", "2007", "2008", "2009"],
        "1990s": ["1990", "1991", "1992", "1993", "1994", "1995", "1996", "1997", "1998", "1999"],
        "1980s": ["1980", "1981", "1982", "1983", "1984", "1985", "1986", "1987", "1988", "1989"],
        "action": ["action"],
        "adventure": ["adventure"],
        "comedy": ["comedy"],
        "drama": ["drama"],
        "fantasy": ["fantasy"],
        "sci-fi": ["sci-fi", "science fiction"],
        "slice-of-life": ["slice of life", "slice-of-life"],
        "romance": ["romance"],
        "horror": ["horror"],
        "mystery": ["mystery"],
        "psychological": ["psychological"],
        "supernatural": ["supernatural"],
        "mecha": ["mecha"],
        "sports": ["sports"],
        "music": ["music"],
        "isekai": ["isekai"],
        "shounen": ["shounen"],
        "shoujo": ["shoujo"],
        "seinen": ["seinen"],
        "josei": ["josei"],
    })
    offline_db_url: str = "https://github.com/manami-project/anime-offline-database/releases/download/{tag}/anime-offline-database.jsonl.zst"
    anilist_graphql_url: str = "https://graphql.anilist.co"
    kitsu_api_url: str = "https://kitsu.io/api/edge"


@dataclass
class FunctionsConfig:
    """Root configuration for all functions_internal modules."""
    semantic_search: SemanticSearchConfig = field(default_factory=SemanticSearchConfig)
    lint: LintConfig = field(default_factory=LintConfig)
    wikipedia: WikipediaConfig = field(default_factory=WikipediaConfig)
    law: LawConfig = field(default_factory=LawConfig)
    anime: AnimeConfig = field(default_factory=AnimeConfig)
    ignored_dirs: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORED_DIRS))
    ignored_extensions: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORED_EXTENSIONS))
    ignored_files: list[str] = field(default_factory=lambda: list(DEFAULT_IGNORED_FILES))
    insight: dict = field(default_factory=lambda: {
        "enabled": False,
        "embedding_provider": "fastembed",
        "embedding_model": "jinaai/jina-embeddings-v2-base-code",
        "embedding_base_url": "http://localhost:11434",
        "embedding_dimension": 768,
        "max_file_bytes": 2 * 1024 * 1024,  # 2MB default
    })
    tool_token_limits: dict[str, Any] = field(default_factory=lambda: {
        "read": 6000,
        "search": 2000,
        "web": 4000
    })
    tool_filtering: dict = field(default_factory=lambda: {
        "denied_tools": ["nagato_shell", "nagato_upload", "nagato_is_agent_running"]
    })  # allowed_tools, denied_tools, allowed_categories
    allowed_roots: list[str] = field(default_factory=list)  # Whitelist of additional workspace roots/directories
    denied_paths: list[str] = field(default_factory=list)  # Hard access blocklist (e.g. [".env", "secrets/"])

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "FunctionsConfig":
        """Create config from dictionary."""
        config = cls()
        if "allowed_roots" in data and isinstance(data["allowed_roots"], list):
            config.allowed_roots = [str(r) for r in data["allowed_roots"]]
        if "denied_paths" in data and isinstance(data["denied_paths"], list):
            config.denied_paths = [str(p) for p in data["denied_paths"]]
        elif "access" in data and isinstance(data["access"], dict):
            access_data = data["access"]
            if "denied_paths" in access_data and isinstance(access_data["denied_paths"], list):
                config.denied_paths = [str(p) for p in access_data["denied_paths"]]
        if "ignored_dirs" in data:
            config.ignored_dirs = data["ignored_dirs"]
        elif "indexing" in data and isinstance(data["indexing"], dict):
            idx_data = data["indexing"]
            if "ignored_dirs" in idx_data and isinstance(idx_data["ignored_dirs"], list):
                config.ignored_dirs = idx_data["ignored_dirs"]
        if "ignored_extensions" in data and isinstance(data["ignored_extensions"], list):
            config.ignored_extensions = data["ignored_extensions"]
        if "ignored_files" in data and isinstance(data["ignored_files"], list):
            config.ignored_files = data["ignored_files"]
        if "insight" in data and isinstance(data["insight"], dict):
            config.insight = data["insight"]
        if "tool_token_limits" in data and isinstance(data["tool_token_limits"], dict):
            config.tool_token_limits = data["tool_token_limits"]
        if "tool_filtering" in data and isinstance(data["tool_filtering"], dict):
            config.tool_filtering = data["tool_filtering"]
        if "wikipedia" in data and isinstance(data["wikipedia"], dict):
            wp_data = data["wikipedia"]
            config.wikipedia = WikipediaConfig(
                db_path=wp_data.get("db_path", ""),
                embedding_model=wp_data.get("embedding_model", "sentence-transformers/all-MiniLM-L6-v2"),
                dimension=wp_data.get("dimension", 384),
                dump_cache_dir=wp_data.get("dump_cache_dir", ""),
                chunk_size=wp_data.get("chunk_size", 512),
            )
        if "law" in data and isinstance(data["law"], dict):
            law_data = data["law"]
            config.law = LawConfig(
                db_path=law_data.get("db_path", ""),
                default_model=law_data.get("default_model", "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"),
                models=law_data.get("models", [
                    "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2",
                    "intfloat/multilingual-e5-large",
                    "BAAI/bge-small-en-v1.5",
                ]),
                packs=law_data.get("packs", {
                    "core": ["bgb", "stgb", "gg", "zpo", "hgb", "bnoto"],
                    "social": ["sgb_1", "sgb_2", "sgb_3", "sgb_4", "sgb_5", "sgb_6", "sgb_7", "sgb_8", "sgb_9_2018", "sgb_10", "sgb_11", "sgb_12", "sgb_14"],
                    "labor": ["arbzg", "kschg", "betrvg", "entgfg", "muschg", "burlg", "tvog"],
                    "admin": ["vwgo", "vwvfg", "bverfg", "thrg", "uvg"],
                    "cases_bgh": ["bgh"],
                    "cases_bverfg": ["bverfg"],
                    "cases_bagh": ["bag"],
                    "cases_bshg": ["bsg"],
                }),
            )
        if "anime" in data and isinstance(data["anime"], dict):
            anime_data = data["anime"]
            config.anime = AnimeConfig(
                db_path=anime_data.get("db_path", ""),
                default_model=anime_data.get("default_model", "sentence-transformers/all-MiniLM-L6-v2"),
                models=anime_data.get("models", [
                    "sentence-transformers/all-MiniLM-L6-v2",
                    "intfloat/multilingual-e5-small",
                    "BAAI/bge-small-en-v1.5",
                ]),
                packs=anime_data.get("packs", {
                    "all": [],
                    "tv": ["TV"],
                    "movie": ["MOVIE"],
                    "ova": ["OVA"],
                    "ona": ["ONA"],
                    "special": ["SPECIAL"],
                    "finished": ["FINISHED"],
                    "ongoing": ["ONGOING"],
                    "upcoming": ["UPCOMING"],
                    "2020s": ["2020", "2021", "2022", "2023", "2024", "2025", "2026"],
                    "2010s": ["2010", "2011", "2012", "2013", "2014", "2015", "2016", "2017", "2018", "2019"],
                    "2000s": ["2000", "2001", "2002", "2003", "2004", "2005", "2006", "2007", "2008", "2009"],
                    "1990s": ["1990", "1991", "1992", "1993", "1994", "1995", "1996", "1997", "1998", "1999"],
                    "1980s": ["1980", "1981", "1982", "1983", "1984", "1985", "1986", "1987", "1988", "1989"],
                    "action": ["action"],
                    "adventure": ["adventure"],
                    "comedy": ["comedy"],
                    "drama": ["drama"],
                    "fantasy": ["fantasy"],
                    "sci-fi": ["sci-fi", "science fiction"],
                    "slice-of-life": ["slice of life", "slice-of-life"],
                    "romance": ["romance"],
                    "horror": ["horror"],
                    "mystery": ["mystery"],
                    "psychological": ["psychological"],
                    "supernatural": ["supernatural"],
                    "mecha": ["mecha"],
                    "sports": ["sports"],
                    "music": ["music"],
                    "isekai": ["isekai"],
                    "shounen": ["shounen"],
                    "shoujo": ["shoujo"],
                    "seinen": ["seinen"],
                    "josei": ["josei"],
                }),
                offline_db_url=anime_data.get("offline_db_url", "https://github.com/manami-project/anime-offline-database/releases/download/{tag}/anime-offline-database.jsonl.zst"),
                anilist_graphql_url=anime_data.get("anilist_graphql_url", "https://graphql.anilist.co"),
                kitsu_api_url=anime_data.get("kitsu_api_url", "https://kitsu.io/api/edge"),
            )
        if "semantic_search" in data:
            ss_data = data["semantic_search"]
            config.semantic_search = SemanticSearchConfig(
                db_path=ss_data.get("db_path", ""),
                embedding_model=ss_data.get("embedding_model", "jina"),
                model_cache_dir=ss_data.get("model_cache_dir", ""),
                dimension=ss_data.get("dimension", 768),
                auto_index=ss_data.get("auto_index", True),
                search_root=ss_data.get("search_root", ""),
                search_dirs=ss_data.get("search_dirs", []),
                docstring_only=ss_data.get("docstring_only", False),
            )
        if "lint" in data:
            lint_data = data["lint"]
            config.lint = LintConfig(
                enabled=lint_data.get("enabled", True),
                soft_mode=lint_data.get("soft_mode", True),
                auto_fix=lint_data.get("auto_fix", False),
                ruff_path=lint_data.get("ruff_path", "ruff"),
                select=lint_data.get("select", []),
                ignore=lint_data.get("ignore", []),
            )
        return config


def get_workspace_root() -> Path:
    """Get the workspace root directory from centralized config."""
    import importlib
    try:
        fsm_config = None  # fsm.config is host-only; standalone uses defaults
        return fsm_config.get_workspace_root()
    except (ImportError, AttributeError):
        return Path.cwd()


def get_config_path(ctx: Optional[Any] = None) -> Path:
    """Get the path to the functions config file."""
    return _get_workspace_root(ctx) / ".nagato" / "functions_config.json"


def initialize_workspace_config(workspace_root: Path) -> None:
    """Create missing workspace configurations without replacing existing settings."""
    import yaml

    config_dir = Path(workspace_root) / ".nagato"
    config = load_functions_config(config_dir / "functions_config.json")
    yaml_path = config_dir / "config.yaml"
    if yaml_path.exists():
        return
    defaults = {
        "fsm": {"project_root": ".", "workspace_root": "."},
        "insight": config.insight,
    }
    try:
        stream = yaml_path.open("x", encoding="utf-8")
    except FileExistsError:
        return
    with stream:
        yaml.safe_dump(defaults, stream, sort_keys=False)


def _write_functions_config(config: FunctionsConfig, config_path: Path) -> None:
    """Write FunctionsConfig to JSON file."""
    # Convert config to dictionary for JSON serialization
    data = {
        "allowed_roots": config.allowed_roots,
        "denied_paths": config.denied_paths,
        "ignored_dirs": config.ignored_dirs,
        "ignored_extensions": config.ignored_extensions,
        "ignored_files": config.ignored_files,
        "insight": config.insight,
        "tool_token_limits": config.tool_token_limits,
        "tool_filtering": config.tool_filtering,
        "wikipedia": {
            "db_path": config.wikipedia.db_path,
            "embedding_model": config.wikipedia.embedding_model,
            "dimension": config.wikipedia.dimension,
            "dump_cache_dir": config.wikipedia.dump_cache_dir,
            "chunk_size": config.wikipedia.chunk_size,
        },
        "semantic_search": {
            "db_path": config.semantic_search.db_path,
            "embedding_model": config.semantic_search.embedding_model,
            "model_cache_dir": config.semantic_search.model_cache_dir,
            "dimension": config.semantic_search.dimension,
            "auto_index": config.semantic_search.auto_index,
            "search_root": config.semantic_search.search_root,
            "search_dirs": config.semantic_search.search_dirs,
            "docstring_only": config.semantic_search.docstring_only,
            "max_file_bytes": config.semantic_search.max_file_bytes,
            "batch_size": config.semantic_search.batch_size,
            "max_memory_mb": config.semantic_search.max_memory_mb,
        },
        "lint": {
            "enabled": config.lint.enabled,
            "soft_mode": config.lint.soft_mode,
            "auto_fix": config.lint.auto_fix,
            "ruff_path": config.lint.ruff_path,
            "select": config.lint.select,
            "ignore": config.lint.ignore,
        }
    }
    
    with config_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def load_functions_config(config_path: Optional[Path] = None, ctx: Optional[Any] = None) -> FunctionsConfig:
    """
    Load functions configuration from JSON file.
    
    Args:
        config_path: Optional custom path to config file. Defaults to .nagato/functions_config.json
        ctx: Optional session context for workspace root resolution
        
    Returns:
        FunctionsConfig with loaded values or defaults
    """
    if config_path is None:
        config_path = get_config_path(ctx)
    
    if not config_path.exists():
        # Create default config and save it to file
        default_config = FunctionsConfig()
        # Ensure the directory exists
        config_path.parent.mkdir(parents=True, exist_ok=True)
        # Write default config to file
        _write_functions_config(default_config, config_path)
        return default_config
    
    try:
        with config_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        return FunctionsConfig.from_dict(data)
    except (json.JSONDecodeError, OSError, KeyError) as e:
        # Log warning but return defaults to not break functionality
        print(f"Warning: Failed to load functions config from {config_path}: {e}")
        return FunctionsConfig()


def get_semantic_search_config(config_path: Optional[Path] = None, ctx: Optional[Any] = None) -> SemanticSearchConfig:
    """Get semantic search configuration with defaults."""
    return load_functions_config(config_path, ctx).semantic_search


def get_lint_config(config_path: Optional[Path] = None, ctx: Optional[Any] = None) -> LintConfig:
    """Get lint configuration with defaults."""
    return load_functions_config(config_path, ctx).lint


def get_ignored_dirs(config_path: Optional[Path] = None, ctx: Optional[Any] = None) -> frozenset[str]:
    """Get ignored directories set as a frozenset."""
    return frozenset(load_functions_config(config_path, ctx).ignored_dirs)


def get_ignored_extensions(config_path: Optional[Path] = None, ctx: Optional[Any] = None) -> frozenset[str]:
    """Get ignored file extensions set as a frozenset."""
    return frozenset(load_functions_config(config_path, ctx).ignored_extensions)


def get_ignored_files(config_path: Optional[Path] = None, ctx: Optional[Any] = None) -> frozenset[str]:
    """Get ignored file patterns set as a frozenset."""
    return frozenset(load_functions_config(config_path, ctx).ignored_files)


def get_allowed_roots(config_path: Optional[Path] = None, ctx: Optional[Any] = None, workspace_root: Optional[Path] = None) -> list[Path]:
    """
    Get all authorized root directories.
    Always includes the primary workspace root, plus any additional roots specified in allowed_roots.
    All returned paths are resolved absolute paths.
    """
    if workspace_root is None:
        workspace_root = _get_workspace_root(ctx)
    primary = workspace_root.resolve()
    roots = [primary]

    cfg = load_functions_config(config_path, ctx)
    for root_str in cfg.allowed_roots:
        if not root_str:
            continue
        p = Path(root_str)
        if not p.is_absolute():
            p = primary / p
        p_resolved = p.resolve()
        if p_resolved not in roots:
            roots.append(p_resolved)
    return roots


def resolve_allowed_path(path_str: str | Path, ctx: Optional[Any] = None, workspace_root: Optional[Path] = None) -> tuple[Optional[Path], bool]:
    """
    Resolve a given path (relative or absolute) and check if it is within authorized roots
    and not blocked by denied_paths.
    
    Args:
        path_str: The path to check (relative to primary workspace or absolute).
        ctx: Optional FSM context.
        workspace_root: Optional workspace root.

    Returns:
        tuple (resolved_path, is_allowed):
          - resolved_path: The resolved Path object.
          - is_allowed: True if path is within primary workspace or any allowed_roots,
                        AND does not match any denied_paths. False otherwise.
    """
    import fnmatch

    if workspace_root is None:
        workspace_root = _get_workspace_root(ctx)
    
    p = Path(path_str)
    if not p.is_absolute():
        resolved = (workspace_root / p).resolve()
    else:
        resolved = p.resolve()

    allowed_roots = get_allowed_roots(ctx=ctx, workspace_root=workspace_root)
    is_within_roots = any(resolved.is_relative_to(root) for root in allowed_roots)
    if not is_within_roots:
        return resolved, False

    # Check hard access deny list
    cfg = load_functions_config(ctx=ctx)
    if cfg.denied_paths:
        resolved_str = str(resolved).replace("\\", "/")
        file_name = resolved.name
        for pattern in cfg.denied_paths:
            norm_pattern = pattern.replace("\\", "/").rstrip("/")
            # Check matching filename or path pattern (e.g. "*.env", ".env*", "secrets/*")
            if fnmatch.fnmatch(file_name, norm_pattern):
                return resolved, False
            if fnmatch.fnmatch(resolved_str, f"*/{norm_pattern}") or fnmatch.fnmatch(resolved_str, f"*/{norm_pattern}/*"):
                return resolved, False
            # Check relative to each root
            for root in allowed_roots:
                if resolved.is_relative_to(root):
                    rel = str(resolved.relative_to(root)).replace("\\", "/")
                    if fnmatch.fnmatch(rel, norm_pattern) or fnmatch.fnmatch(rel, f"{norm_pattern}/*"):
                        return resolved, False

    return resolved, True


def resolve_allowed_write_path(path_str: str | Path, ctx: Optional[Any] = None, workspace_root: Optional[Path] = None, protect_ancestors: bool = False) -> tuple[Optional[Path], bool]:
    if workspace_root is None:
        workspace_root = _get_workspace_root(ctx)
    resolved, allowed = resolve_allowed_path(path_str, ctx=ctx, workspace_root=workspace_root)
    if not allowed or resolved is None:
        return resolved, False
    requested = Path(path_str)
    if not requested.is_absolute():
        requested = workspace_root / requested
    if any(part.casefold() == ".nagato" for part in requested.parts + resolved.parts):
        return resolved, False
    for root in get_allowed_roots(ctx=ctx, workspace_root=workspace_root):
        protected_root = (root / ".nagato").resolve()
        if resolved.is_relative_to(protected_root) or (protect_ancestors and protected_root.is_relative_to(resolved)):
            return resolved, False
    return resolved, True


def get_insight_config(config_path: Optional[Path] = None) -> dict:
    """Get the insight configuration with sensible defaults.
    
    Returns dict with keys: enabled, embedding_provider, embedding_model, embedding_base_url, embedding_dimension, max_file_bytes.
    Checks .nagato/functions_config.json first (standalone / project override), then falls back to fsm.config.
    """
    cfg = load_functions_config(config_path)
    if cfg.insight:
        defaults = {
            "enabled": False,
            "embedding_provider": "fastembed",
            "embedding_model": "jinaai/jina-embeddings-v2-base-code",
            "embedding_base_url": "http://localhost:11434",
            "embedding_dimension": 768,
            "max_file_bytes": 2 * 1024 * 1024,  # 2MB default
        }
        res = dict(defaults)
        res.update(cfg.insight)
        res["enabled"] = bool(res.get("enabled", False))
        return res

    import importlib
    try:
        fsm_config = None  # fsm.config is host-only; standalone uses defaults
        return fsm_config.get_insight_config()
    except (ImportError, AttributeError):
        pass
    return {
        "enabled": False,
        "embedding_provider": "fastembed",
        "embedding_model": "jinaai/jina-embeddings-v2-base-code",
        "embedding_base_url": "http://localhost:11434",
        "embedding_dimension": 768,
        "max_file_bytes": 2 * 1024 * 1024,  # 2MB default
    }


def get_insight_display_config(config_path: Optional[Path] = None) -> dict:
    """Get the display and formatting configuration for insight search and radar tools."""
    cfg = get_insight_config(config_path)
    return {
        "search_fields": cfg.get("search_fields", ["symbol", "type", "path", "summary_compact"]),
        "show_ids": cfg.get("show_ids", False),
        "show_paths": cfg.get("show_paths", True),
        "show_distances": cfg.get("show_distances", False),
        "max_summary_chars": cfg.get("max_summary_chars", 120),
        "deduplicate_identical": cfg.get("deduplicate_identical", True),
    }


def get_anime_config(config_path: Optional[Path] = None) -> dict:
    """Get the anime configuration with sensible defaults.
    
    Returns dict with keys: enabled, sync_tools, default_model, models, packs, offline_db_url, anilist_graphql_url, kitsu_api_url.
    Checks .nagato/functions_config.json first (standalone / project override), then falls back to defaults.
    """
    cfg = load_functions_config(config_path)
    if cfg.anime:
        defaults = {
            "enabled": False,
            "sync_tools": False,
            "default_model": "sentence-transformers/all-MiniLM-L6-v2",
            "models": [
                "sentence-transformers/all-MiniLM-L6-v2",
                "intfloat/multilingual-e5-small",
                "BAAI/bge-small-en-v1.5",
            ],
            "packs": {
                "all": [],
                "tv": ["TV"],
                "movie": ["MOVIE"],
                "ova": ["OVA"],
                "ona": ["ONA"],
                "special": ["SPECIAL"],
                "finished": ["FINISHED"],
                "ongoing": ["ONGOING"],
                "upcoming": ["UPCOMING"],
                "2020s": ["2020", "2021", "2022", "2023", "2024", "2025", "2026"],
                "2010s": ["2010", "2011", "2012", "2013", "2014", "2015", "2016", "2017", "2018", "2019"],
                "2000s": ["2000", "2001", "2002", "2003", "2004", "2005", "2006", "2007", "2008", "2009"],
                "1990s": ["1990", "1991", "1992", "1993", "1994", "1995", "1996", "1997", "1998", "1999"],
                "1980s": ["1980", "1981", "1982", "1983", "1984", "1985", "1986", "1987", "1988", "1989"],
                "action": ["action"],
                "adventure": ["adventure"],
                "comedy": ["comedy"],
                "drama": ["drama"],
                "fantasy": ["fantasy"],
                "sci-fi": ["sci-fi", "science fiction"],
                "slice-of-life": ["slice of life", "slice-of-life"],
                "romance": ["romance"],
                "horror": ["horror"],
                "mystery": ["mystery"],
                "psychological": ["psychological"],
                "supernatural": ["supernatural"],
                "mecha": ["mecha"],
                "sports": ["sports"],
                "music": ["music"],
                "isekai": ["isekai"],
                "shounen": ["shounen"],
                "shoujo": ["shoujo"],
                "seinen": ["seinen"],
                "josei": ["josei"],
            },
            "offline_db_url": "https://github.com/manami-project/anime-offline-database/releases/download/{tag}/anime-offline-database.jsonl.zst",
            "anilist_graphql_url": "https://graphql.anilist.co",
            "kitsu_api_url": "https://kitsu.io/api/edge",
        }
        res = dict(defaults)
        res.update(cfg.anime)
        res["enabled"] = bool(res.get("enabled", False))
        res["sync_tools"] = bool(res.get("sync_tools", False))
        return res

    return {
        "enabled": False,
        "sync_tools": False,
        "default_model": "sentence-transformers/all-MiniLM-L6-v2",
        "models": [
            "sentence-transformers/all-MiniLM-L6-v2",
            "intfloat/multilingual-e5-small",
            "BAAI/bge-small-en-v1.5",
        ],
        "packs": {
            "all": [],
            "tv": ["TV"],
            "movie": ["MOVIE"],
            "ova": ["OVA"],
            "ona": ["ONA"],
            "special": ["SPECIAL"],
            "finished": ["FINISHED"],
            "ongoing": ["ONGOING"],
            "upcoming": ["UPCOMING"],
            "2020s": ["2020", "2021", "2022", "2023", "2024", "2025", "2026"],
            "2010s": ["2010", "2011", "2012", "2013", "2014", "2015", "2016", "2017", "2018", "2019"],
            "2000s": ["2000", "2001", "2002", "2003", "2004", "2005", "2006", "2007", "2008", "2009"],
            "1990s": ["1990", "1991", "1992", "1993", "1994", "1995", "1996", "1997", "1998", "1999"],
            "1980s": ["1980", "1981", "1982", "1983", "1984", "1985", "1986", "1987", "1988", "1989"],
            "action": ["action"],
            "adventure": ["adventure"],
            "comedy": ["comedy"],
            "drama": ["drama"],
            "fantasy": ["fantasy"],
            "sci-fi": ["sci-fi", "science fiction"],
            "slice-of-life": ["slice of life", "slice-of-life"],
            "romance": ["romance"],
            "horror": ["horror"],
            "mystery": ["mystery"],
            "psychological": ["psychological"],
            "supernatural": ["supernatural"],
            "mecha": ["mecha"],
            "sports": ["sports"],
            "music": ["music"],
            "isekai": ["isekai"],
            "shounen": ["shounen"],
            "shoujo": ["shoujo"],
            "seinen": ["seinen"],
            "josei": ["josei"],
        },
        "offline_db_url": "https://github.com/manami-project/anime-offline-database/releases/download/{tag}/anime-offline-database.jsonl.zst",
        "anilist_graphql_url": "https://graphql.anilist.co",
        "kitsu_api_url": "https://kitsu.io/api/edge",
    }


def get_force_insight_config() -> dict:
    """Get the force insight gating configuration."""
    import importlib
    try:
        fsm_config = None  # fsm.config is host-only; standalone uses defaults
        return fsm_config.get_force_insight_config()
    except (ImportError, AttributeError):
        pass
    return {
        "bForceInsight": False,
        "forced_insight_tools": [],
    }


def get_redundant_read_config(config_path: Optional[Path] = None, ctx: Optional[Any] = None) -> dict:
    """
    Get the redundant read detection configuration.
    
    Checks .nagato/functions_config.json first (standalone / project override), 
    then falls back to fsm.config.
    
    Returns dict with keys:
    - enabled: Whether to detect and warn on redundant file reads (default: True)
    """
    # Check if there's a dedicated redundant_read_detection key in the config
    config_path = config_path or get_config_path(ctx)
    if config_path.exists():
        import json
        with config_path.open("r", encoding="utf-8") as f:
            data = json.load(f)
        if "redundant_read_detection" in data and isinstance(data["redundant_read_detection"], dict):
            defaults = {
                "enabled": True,
            }
            res = dict(defaults)
            res.update(data["redundant_read_detection"])
            return res
    
    # Fall back to fsm.config
    import importlib
    try:
        fsm_config = None  # fsm.config is host-only; standalone uses defaults
        return fsm_config.get_redundant_read_config()
    except (ImportError, AttributeError):
        pass
    
    return {
        "enabled": True,
    }


def is_force_insight_enabled() -> bool:
    """Check if force insight gating is enabled."""
    config = get_force_insight_config()
    return config.get("bForceInsight", False)


def get_standalone_config() -> dict:
    """
    Get the standalone mode tool filtering configuration.
    
    Loads from .nagato/standalone.yaml (separate file for security isolation)
    and merges with tool_filtering from .nagato/functions_config.json.
    
    Returns a dict with keys:
    - allowed_tools: List[str] — allowlist of tool names (e.g., ["nagato_read_file"])
    - denied_tools: List[str] — denylist of tool names (e.g., ["nagato_shell"])
    - allowed_categories: List[str] — category-level allowlist (e.g., ["READ", "SEARCH"])
    
    All keys are optional. Empty dict means no filtering.
    """
    config = {}
    
    # Load from separate standalone config file (legacy)
    standalone_path = get_workspace_root() / ".nagato" / "standalone.yaml"
    if standalone_path.exists():
        try:
            import yaml
            with standalone_path.open("r", encoding="utf-8") as f:
                config.update(yaml.safe_load(f) or {})
        except Exception:
            pass
    
    # Load tool_filtering from functions_config.json (new, takes precedence)
    functions_config_path = get_workspace_root() / ".nagato" / "functions_config.json"
    if functions_config_path.exists():
        try:
            with functions_config_path.open("r", encoding="utf-8") as f:
                functions_config = json.load(f)
                if "tool_filtering" in functions_config and isinstance(functions_config["tool_filtering"], dict):
                    config.update(functions_config["tool_filtering"])
        except Exception:
            pass
    
    return config


def is_forced_insight_trigger(tool_name: str, category_name: Optional[str] = None) -> bool:
    """Check if a given tool name or category matches the configured forced_insight_tools list."""
    config = get_force_insight_config()
    forced_tools = config.get("forced_insight_tools", [])
    if tool_name in forced_tools:
        return True
    if tool_name.startswith("nagato_"):
        short_name = tool_name[7:]
        if short_name in forced_tools:
            return True
    return False


def resolve_db_path(config: SemanticSearchConfig, workspace_root: Optional[Path] = None) -> str:
    """
    Resolve the database path from config or use default.
    
    Args:
        config: SemanticSearchConfig instance
        workspace_root: Optional workspace root (defaults to auto-detected)
        
    Returns:
        Resolved absolute path to database file
    """
    if workspace_root is None:
        workspace_root = get_workspace_root()
    
    if config.db_path:
        # If relative path, resolve relative to workspace root
        db_path = Path(config.db_path)
        if not db_path.is_absolute():
            db_path = workspace_root / db_path
        return str(db_path)
    
    # Default: nagato_codebase.db in .nagato folder (consistent with other FSM data)
    return str(workspace_root / ".nagato" / "nagato_codebase.db")


def get_tool_token_limit(category: str, config_path: Optional[Path] = None) -> Optional[int]:
    """
    Get the token limit for a specific tool category with cascading fallback.
    
    Standalone version: checks .nagato/functions_config.json, then returns sensible defaults.
    
    Resolution order:
    1. Explicit category override in functions_config.json: tool_token_limits.<category>
    2. Global default in functions_config.json: tool_token_limits.default
    3. Standalone built-in default for category
    
    If set to 0, negative, null, or 'unlimited' / 'none' / 'off', truncation is disabled (returns None).
    
    Args:
        category: Tool category string (e.g., "read", "search", "web", "edit", "shell")
        config_path: Optional path to custom config file
        
    Returns:
        Token limit int, or None if truncation is disabled
    """
    cat_lower = category.lower()
    try:
        cfg = load_functions_config(config_path)
        if cfg.tool_token_limits:
            raw_val = None
            if cat_lower in cfg.tool_token_limits:
                raw_val = cfg.tool_token_limits[cat_lower]
            elif "default" in cfg.tool_token_limits:
                raw_val = cfg.tool_token_limits["default"]
            
            if raw_val is not None:
                if isinstance(raw_val, str) and raw_val.lower() in ("none", "unlimited", "disabled", "off"):
                    return None
                try:
                    val_int = int(raw_val)
                    if val_int <= 0:
                        return None  # 0 or negative means unlimited (no truncation)
                    return val_int
                except (ValueError, TypeError):
                    pass
    except Exception:
        pass

    # Standalone defaults
    defaults = {
        "read": 6000,
        "search": 2000,
        "web": 4000,
        "edit": 20000,
        "shell": 20000,
        "execute": 20000,
        "lint": 20000,
        "git": 20000,
        "test": 20000,
        "debug": 20000,
    }
    return defaults.get(cat_lower, 20000)


def get_token_limits() -> tuple[int, int, float]:
    """
    Get the linked token limits: (max_context_size, max_context_tokens, history_token_ratio).
    
    Standalone version: returns sensible defaults without YAML config.
    
    Returns:
        tuple: (max_context_size, max_context_tokens, history_token_ratio)
    """
    max_context_tokens = 1200
    max_context_size = int(max_context_tokens * 0.8)  # 960
    history_token_ratio = 0.5  # 50/50 split by default
    return max_context_size, max_context_tokens, history_token_ratio


def limit_or_none(value: Any) -> Optional[int]:
    """Helper converting 0 or None to None (meaning unlimited), and preserving positive ints."""
    if value is None:
        return None
    try:
        val_int = int(value)
        return None if val_int <= 0 else val_int
    except (ValueError, TypeError):
        return None


def get_context_limits() -> dict:
    """
    Get context pruning limits from config with sensible defaults.
    
    Standalone version: returns sensible defaults without YAML config.
    Delegates to canonical fsm.config.get_context_limits if available.
    """
    try:
        from nagato_tools.config import get_context_limits as _canon_limits
        return _canon_limits()
    except Exception:
        return {
            "debug": False,
            "recent_history_limit": 5,
            "recent_entry_max_chars": 4000,
            "call_result_max_chars": 100,
            "context_tier": 1,
            "pending_questions_limit": 5,
            "answered_questions_limit": 3,
            "subgoal_stack_limit": 3,
            "findings_limit": 5,
            "calls_limit": 3,
            "last_errors_limit": 3,
            "subgoal_context_max_depth": 5,
            "subgoal_context_children_limit": 10,
            "subgoal_context_line_max_chars": 120,
            "handoff_context_max_items": 20,
            "handoff_context_max_chars": 500,
            "handoff_context_token_budget": 2000,
        }


def get_context_format() -> str:
    """
    Get the context format from config.
    
    Standalone version: returns "yaml" as default.
    
    Returns:
        "yaml" | "legacy" | "json" - defaults to "yaml"
    """
    return "yaml"


def get_show_token_budget_to_llm() -> bool:
    """
    Whether the LLM-facing [NAGATO_BOOT] block includes the tokens= budget line.
    
    Standalone version: returns False - token accounting becomes a CLI-only human display.
    
    Returns:
        bool - defaults to False
    """
    return False


def save_semantic_search_root(path: str, config_path: Optional[Path] = None) -> None:
    """
    Save the semantic search root path to the config file.
    
    This is a read-modify-write operation that preserves other config keys
    (like lint, ignored_dirs) while updating only the semantic_search.search_root field.
    
    Args:
        path: The directory path to set as the semantic search root
        config_path: Optional custom path to config file. Defaults to .nagato/functions_config.json
    """
    if config_path is None:
        config_path = get_config_path()
    
    # Load existing config as raw dict to preserve all keys
    data = {}
    if config_path.exists():
        try:
            with config_path.open("r", encoding="utf-8") as f:
                data = json.load(f)
        except (json.JSONDecodeError, OSError):
            data = {}
    
    # Ensure semantic_search dict exists
    if "semantic_search" not in data:
        data["semantic_search"] = {}
    
    # Update the search_root field
    data["semantic_search"]["search_root"] = path
    
    # Write back with indentation
    config_path.parent.mkdir(parents=True, exist_ok=True)
    with config_path.open("w", encoding="utf-8") as f:
        json.dump(data, f, indent=2)


def resolve_semantic_search_root(ctx=None, workspace_root: Optional[Path] = None) -> Path:
    """
    Resolve the semantic search root directory based on precedence:
    1. Session override (ctx.semantic_search_root)
    2. Config file base (semantic_search.search_root, relative paths resolved against workspace_root)
    3. workspace_root fallback (current behavior)
    
    Args:
        ctx: Optional session context with semantic_search_root attribute
        workspace_root: Optional workspace root (defaults to auto-detected)
        
    Returns:
        Resolved absolute Path for semantic search root
    """
    if workspace_root is None:
        workspace_root = get_workspace_root()
    
    # 1. Session override (host session mode)
    if ctx is not None:
        session_override = getattr(ctx, "semantic_search_root", None)
        if session_override:
            return Path(session_override).resolve()
    
    # 2. Config file base
    config_path = workspace_root / ".nagato" / "functions_config.json"
    config = load_functions_config(config_path, ctx)
    search_root = config.semantic_search.search_root
    if search_root:
        search_path = Path(search_root)
        if not search_path.is_absolute():
            search_path = workspace_root / search_path
        return search_path.resolve()
    
    # 3. Fallback to workspace_root
    return workspace_root


def get_standalone_config() -> dict:
    """
    Get the standalone mode tool filtering configuration from JSON config.
    
    Loads from .nagato/functions_config.json under the 'tool_filtering' key.
    
    Returns a dict with keys:
    - allowed_tools: List[str] — allowlist of tool names (e.g., ["nagato_read_file"])
    - denied_tools: List[str] — denylist of tool names (e.g., ["nagato_shell"])
    - allowed_categories: List[str] — category-level allowlist (e.g., ["READ", "SEARCH"])
    
    All keys are optional. Empty dict means no filtering.
    """
    cfg = load_functions_config()
    return cfg.tool_filtering or {}
__all__ = []
