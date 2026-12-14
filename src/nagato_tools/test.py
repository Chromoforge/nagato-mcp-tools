import asyncio
import json
import os
import re
import sys
import time
from pathlib import Path
from typing import Any, Optional

from nagato_tools.config import get_workspace_root
from nagato_tools.ctx_mock import get_mock_context
from nagato_tools.errors import _nagato_error as nagato_error
from nagato_tools.lint import nagato_lint


def _determine_test_outcome(output: str, exit_code: int) -> str:
    """
    Determine structured test outcome from pytest output and exit code.
    
    Returns one of: "PASSED", "FAILED", "XPASS", "ERROR", "TIMEOUT", "NO_TESTS"
    """
    if not output:
        return "ERROR"
    
    # Check for timeout (shouldn't happen here as timeout is handled earlier)
    if "Hard timeout" in output or "idle timeout" in output:
        return "TIMEOUT"
    
    # Check for no tests collected
    if "no tests collected" in output.lower() or "collected 0 items" in output.lower():
        return "NO_TESTS"
    
    # Check for XPASS (test passed but was marked xfail)
    if "XPASS" in output:
        return "XPASS"
    
    # Check for explicit PASSED/FAILED/ERROR headers
    if "=== PASSED ===" in output:
        return "PASSED"
    elif "=== FAILED" in output:
        return "FAILED"
    elif "=== ERROR" in output:
        return "ERROR"
    
    # Fallback to exit code
    if exit_code == 0:
        return "PASSED"
    elif exit_code == 5:  # pytest exit code 5 = no tests collected
        return "NO_TESTS"
    else:
        return "FAILED"


def _get_workspace_root(ctx: Optional[Any] = None) -> Path:
    """Get workspace root from context or fall back to config_paths."""
    if ctx is not None and hasattr(ctx, 'workspace_root'):
        return ctx.workspace_root
    return get_workspace_root()


# V1 Suite Provider Architecture (optional, for gradual migration)
try:
    from nagato_tools.suite_dispatcher import run_suite_via_provider, get_latest_suite_result
    from nagato_tools.provider_loader import ProviderLoadError, load_provider_config
    PROVIDER_AVAILABLE = True
except ImportError:
    PROVIDER_AVAILABLE = False

# Standalone mode: detect core session tooling availability and provide stubs when unavailable
try:
    # Check that all core dependencies are importable
    from nagato_tools.lint import nagato_lint  # noqa: F401
    FSM_MODE_AVAILABLE = True
except ImportError:
    FSM_MODE_AVAILABLE = False

# Standalone fallback stubs for when full host tooling is unavailable
if not FSM_MODE_AVAILABLE:
    async def nagato_run_test(test_node_id: str, timeout_seconds: int = 120, idle_timeout_seconds: int = 30, _ctx = None) -> str:
        """Standalone stub: host tools unavailable."""
        return (
            "STANDALONE MODE: nagato_run_test is unavailable — core host tooling not installed.\n"
            "Install NagatoFSM or host tooling to enable full test runner support."
        )

    async def nagato_run_gold_full(_ctx = None) -> str:
        """Standalone stub: host tools unavailable."""
        return (
            "STANDALONE MODE: nagato_run_gold_full is unavailable — core host tooling not installed.\n"
            "Install NagatoFSM or host tooling to enable full gold test suite support."
        )

    async def nagato_run_configured_suite(semantic_role: Optional[str] = None, _ctx = None) -> str:
        """Standalone stub: host tools unavailable."""
        return (
            "STANDALONE MODE: nagato_run_configured_suite is unavailable — core host tooling not installed.\n"
            "Install NagatoFSM or host tooling to enable configured suite support."
        )


def _get_context(ctx: Optional[Any] = None) -> Any:
    """Get context from injected parameter or fall back to mock."""
    if ctx is not None:
        return ctx
    return get_mock_context(_get_workspace_root(ctx))


def _read_gold_status(workspace_root: Optional[Path] = None) -> Optional[dict]:
    """Read the latest gold test status from the status file."""
    if workspace_root is None:
        workspace_root = _get_workspace_root()
    status_file = workspace_root / "debug_outputs" / "gold_full_latest.status.json"
    if not status_file.exists():
        return None
    try:
        payload = json.loads(status_file.read_text(encoding="utf-8"))
    except Exception:
        return None
    return payload if isinstance(payload, dict) else None


def _resolve_python_executable(workspace_root: Optional[Path] = None) -> str:
    if workspace_root is None:
        workspace_root = _get_workspace_root()
    venv_python = workspace_root / ".venv" / "Scripts" / "python.exe"
    if venv_python.exists():
        return str(venv_python)
    return sys.executable


async def _try_dispatch_suite_via_provider(
    semantic_role: str,
    session_id: str,
    fsm_state: str,
    target: str | None = None,
    baseline_reds: int | None = None,
    workspace_root: Optional[Path] = None,
) -> dict[str, object] | None:
    """
    Try to run a suite via the new provider architecture.
    
    If provider configuration exists and is valid, dispatch to the provider.
    Otherwise, return None to indicate fallback to legacy behavior.
    
    Returns:
        Normalized suite result dict (compat format), or None if provider unavailable.
    """
    if workspace_root is None:
        workspace_root = _get_workspace_root()
    
    if not PROVIDER_AVAILABLE:
        return None
    
    try:
        # Attempt to dispatch via new provider architecture
        result = await run_suite_via_provider(
            workspace_root=workspace_root,
            semantic_role=semantic_role,
            session_id=session_id,
            fsm_state=fsm_state,
            target=target,
            baseline_reds=baseline_reds,
        )
        
        # Convert normalized result to legacy compat shape for host consumption
        from nagato_tools.suite_contract import project_to_legacy_gold_status
        return project_to_legacy_gold_status(result)
        
    except ProviderLoadError:
        # Provider config missing or invalid; fall back to legacy behavior
        return None
    except Exception as e:
        # Log but don't crash; let the host fall back to legacy gold runner
        import traceback
        traceback.print_exc()
        return None


async def nagato_run_test(
    test_node_id: str,
    timeout_seconds: int = 600,
    idle_timeout_seconds: int = 30,
    _ctx: Optional[Any] = None,
) -> str:
    """
    Executes an isolated pytest and returns the full result directly.
    Streams output line-by-line for hang detection and real-time progress.

    Args:
        test_node_id: The pytest node identifier or test file path (e.g., TitanTest/test_xy.py::test_name).
        timeout_seconds: Maximum total runtime in seconds (default 600). Safety net for runaway suites.
        idle_timeout_seconds: Maximum seconds without new output before aborting due to a hang (default 30).
        _ctx: Optional session context (injected by facade).
    """
    if not test_node_id or not isinstance(test_node_id, str):
        return nagato_error("test_node_id must be a non-empty string specifying a pytest node or test file path.", tool="nagato_run_test")

    # Validate test_node_id: reject option-like inputs and paths outside workspace
    if test_node_id.startswith("-"):
        return nagato_error(f"test_node_id cannot start with '-': {test_node_id}. Use pytest node IDs like 'path/to/test.py::test_name'.", tool="nagato_run_test")
    
    ctx = _get_context(_ctx)
    workspace_root = _get_workspace_root(_ctx)
    
    # Resolve file portion of node ID against workspace
    file_part = test_node_id.split("::")[0] if "::" in test_node_id else test_node_id
    if file_part and not file_part.startswith("-"):
        try:
            from nagato_tools.config import resolve_allowed_path
            resolved_path, is_allowed = resolve_allowed_path(file_part, ctx=ctx)
            if not is_allowed:
                return nagato_error(f"Test path '{file_part}' resolves outside workspace root.", tool="nagato_run_test")
        except Exception:
            # If resolution fails, let pytest handle it (will fail with collection error)
            pass

    python_executable = _resolve_python_executable(workspace_root)

    try:
        log_dir = workspace_root / "debug_outputs"
        log_dir.mkdir(parents=True, exist_ok=True)
        
        # Generate unique run ID and log path
        import uuid
        run_id = f"run_{uuid.uuid4().hex[:8]}"
        log_path = log_dir / f"nagato_run_test_{run_id}.log"

        env = {
            **os.environ,
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(workspace_root),
        }
        cmd = [python_executable, "-m", "pytest", test_node_id, "--tb=short", "-o", "log_cli=false", "-v"]

        process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(workspace_root),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )

        output_lines: list[str] = []
        loop = asyncio.get_running_loop()
        start_time = loop.time()
        hard_deadline = start_time + timeout_seconds

        timed_out_reason: Optional[str] = None
        while True:
            now = loop.time()
            remaining_hard = hard_deadline - now
            if remaining_hard <= 0:
                timed_out_reason = f"Hard timeout after {timeout_seconds}s. Test aborted."
                break

            current_timeout = min(float(idle_timeout_seconds), remaining_hard)
            try:
                assert process.stdout is not None
                line_bytes = await asyncio.wait_for(process.stdout.readline(), timeout=current_timeout)
            except asyncio.TimeoutError:
                if loop.time() >= hard_deadline:
                    timed_out_reason = f"Hard timeout after {timeout_seconds}s. Test aborted."
                else:
                    timed_out_reason = f"No test progress/output for {idle_timeout_seconds}s (idle timeout). Test aborted — likely hung."
                break

            if not line_bytes:  # EOF reached
                break

            line = line_bytes.decode("utf-8", errors="replace")
            output_lines.append(line)

        if timed_out_reason is not None:
            from nagato_tools.errors import kill_subprocess_tree
            await kill_subprocess_tree(process)
            partial_output = "".join(output_lines)
            log_path.write_text(partial_output, encoding="utf-8")
            # Record timeout in recent_tests
            if hasattr(ctx, 'push_recent_test'):
                duration = loop.time() - start_time
                ctx.push_recent_test({
                    "test_tool": "nagato_run_test",
                    "test_node": test_node_id,
                    "status": "TIMEOUT",
                    "exit_code": -1,
                    "summary": f"TIMEOUT: {timed_out_reason}",
                    "duration_seconds": round(duration, 2),
                    "run_id": run_id,
                    "log_path": str(log_path),
                })
            return nagato_error(f"{timed_out_reason}\nLog: {log_path}", tool="nagato_run_test")

        await process.wait()

        output = "".join(output_lines)
        log_path.write_text(output, encoding="utf-8")

        # Determine structured outcome
        outcome_status = _determine_test_outcome(output, process.returncode)
        status_display = "PASSED" if process.returncode == 0 else f"FAILED (exit {process.returncode})"
        # Output last 4000 characters — enough for pytest --tb=short output
        tail = output[-4000:] if len(output) > 4000 else output
        result_text = f"=== {status_display} ===\n{tail}"
        
        # Push to recent_tests buffer (NEW: separate test observation buffer)
        if hasattr(ctx, 'push_recent_test'):
            duration = loop.time() - start_time
            ctx.push_recent_test({
                "test_tool": "nagato_run_test",
                "test_node": test_node_id,
                "status": outcome_status,
                "exit_code": process.returncode,
                "summary": result_text,
                "duration_seconds": round(duration, 2),
                "run_id": run_id,
                "log_path": str(log_path),
            })
        
        # Return structured result as JSON for programmatic consumption
        import json
        structured_result = {
            "status": outcome_status,
            "exit_code": process.returncode,
            "summary": result_text,
            "duration_seconds": round(loop.time() - start_time, 2),
            "run_id": run_id,
            "log_path": str(log_path),
            "test_node": test_node_id,
        }
        return json.dumps(structured_result)

    except Exception as e:
        return nagato_error(str(e), tool="nagato_run_test")


async def nagato_run_gold_full(_ctx: Optional[Any] = None) -> str:
    """
    Executes the Gold Full acceptance run via configured suite provider.

    Args:
        _ctx: Optional session context (injected by facade).

    Returns:
        Clean, machine-readable result.
    """
    ctx = _get_context(_ctx)
    workspace_root = _get_workspace_root(_ctx)
    
    # Get session ID and state from context if available
    session_id = getattr(ctx, 'session_id', 'unknown')
    fsm_state = getattr(ctx, 'GetState', lambda: 'VERIFYING')()
    
    try:
        # Try provider dispatch (if available and configured)
        if PROVIDER_AVAILABLE:
            provider_result = _try_dispatch_suite_via_provider(
                semantic_role="gold",
                session_id=session_id,
                fsm_state=fsm_state,
                target=None,
                baseline_reds=None,
                workspace_root=workspace_root,
            )
            if provider_result is not None:
                # Provider succeeded; extract result and format for the host
                state = provider_result.get("state", "unknown")
                reds = provider_result.get("reds", -1)
                passed = provider_result.get("passed", 0)
                exit_code = provider_result.get("exit_code", 1 if reds > 0 else 0)
                failed_files = provider_result.get("failed_files", [])
                xfailed = provider_result.get("xfailed", 0)
                xpassed = provider_result.get("xpassed", 0)
                skipped = provider_result.get("skipped", 0)
                
                summary = f"reds={reds}, passed={passed}, exit={exit_code}"
                header = "GOLD FULL DONE" if exit_code == 0 else f"GOLD FULL FAILED ({summary})"
                detail_msg = f"{header}\n{summary}\n"
                detail_msg += f"XFailed: {xfailed}, XPassed: {xpassed}, Skipped: {skipped}\n"
                if failed_files:
                    detail_msg += "Failed/Error Files:\n" + "\n".join(f"  - {f}" for f in failed_files) + "\n"
                detail_msg += f"[Executed via provider: {provider_result.get('suite_name', 'unknown')}]\n"
                
                # Push to recent_tests buffer (NEW: separate test observation buffer)
                if hasattr(ctx, 'push_recent_test'):
                    ctx.push_recent_test({
                        "test_tool": "nagato_run_gold_full",
                        "test_node": "gold_full",
                        "status": "PASSED" if exit_code == 0 else "FAILED",
                        "exit_code": exit_code,
                        "summary": detail_msg,
                        "duration_seconds": None,  # Provider doesn't return duration
                        "reds": reds,
                        "passed": passed,
                        "failed_files": failed_files,
                    })
                
                return detail_msg

        return nagato_error(
            "Gold suite provider is not available or not configured in TitanTest/config.json.",
            tool="nagato_run_gold_full",
        )

    except Exception as e:
        return nagato_error(str(e), tool="nagato_run_gold_full")


async def nagato_run_configured_suite(semantic_role: Optional[str] = None, _ctx: Optional[Any] = None) -> str:
    """
    Runs whichever suite is configured as 'primary_suite' in TitanTest/config.json
    (default: "gold"), or an explicit semantic_role override.

    Args:
        semantic_role: Optional override for the suite to run.
        _ctx: Optional session context (injected by facade).
    """
    ctx = _get_context(_ctx)
    workspace_root = _get_workspace_root(_ctx)

    # Get session ID and state from context if available
    session_id = getattr(ctx, 'session_id', 'unknown')
    fsm_state = getattr(ctx, 'GetState', lambda: 'VERIFYING')()

    role = semantic_role
    if role is None:
        role = "gold"
        if PROVIDER_AVAILABLE:
            try:
                config = load_provider_config(workspace_root)
                role = config.primary_suite
            except ProviderLoadError:
                pass

    if role == "gold":
        return await nagato_run_gold_full(_ctx=ctx)

    if not PROVIDER_AVAILABLE:
        return nagato_error(
            f"Cannot run suite '{role}': provider architecture unavailable and no legacy runner "
            f"exists for non-gold suites. Configure TitanTest/config.json with a provider_module.",
            tool="nagato_run_configured_suite",
        )

    provider_result = _try_dispatch_suite_via_provider(
        semantic_role=role,
        session_id=session_id,
        fsm_state=fsm_state,
        target=None,
        baseline_reds=None,
        workspace_root=workspace_root,
    )
    if provider_result is None:
        return nagato_error(
            f"Suite '{role}' could not be dispatched (missing/invalid provider config, "
            f"or '{role}' not mapped in suite_roles).",
            tool="nagato_run_configured_suite",
        )

    reds = provider_result.get("reds", -1)
    passed = provider_result.get("passed", 0)
    exit_code = provider_result.get("exit_code", 1 if reds > 0 else 0)
    failed_files = provider_result.get("failed_files", [])
    xfailed = provider_result.get("xfailed", 0)
    xpassed = provider_result.get("xpassed", 0)
    skipped = provider_result.get("skipped", 0)

    summary = f"reds={reds}, passed={passed}, exit={exit_code}"
    header = f"SUITE '{role}' DONE" if exit_code == 0 else f"SUITE '{role}' FAILED ({summary})"
    detail_msg = f"{header}\n{summary}\n"
    detail_msg += f"XFailed: {xfailed}, XPassed: {xpassed}, Skipped: {skipped}\n"
    if failed_files:
        detail_msg += "Failed/Error Files:\n" + "\n".join(f"  - {f}" for f in failed_files) + "\n"
    detail_msg += f"[Executed via provider: {provider_result.get('suite_name', role)}]\n"
    
    # Push to recent_tests buffer (NEW: separate test observation buffer)
    if hasattr(ctx, 'push_recent_test'):
        ctx.push_recent_test({
            "test_tool": "nagato_run_configured_suite",
            "test_node": role,
            "status": "PASSED" if exit_code == 0 else "FAILED",
            "exit_code": exit_code,
            "summary": detail_msg,
            "duration_seconds": None,
            "reds": reds,
            "passed": passed,
            "failed_files": failed_files,
        })
    
    return detail_msg


async def nagato_discover_tests(
    pattern: str = "test_*.py",
    _ctx: Optional[Any] = None,
) -> str:
    """
    Discover pytest test nodes matching a pattern without running them.
    
    Args:
        pattern: File or directory pattern to search for tests (e.g., "TitanTest", "TitanTest/test_unit.py", "check_*.py").
        _ctx: Optional session context (injected by facade).
    
    Returns:
        List of discovered test node IDs, one per line.
    """
    ctx = _get_context(_ctx)
    workspace_root = _get_workspace_root(_ctx)
    python_executable = _resolve_python_executable(workspace_root)

    try:
        env = {
            **os.environ,
            "PYTHONUTF8": "1",
            "PYTHONUNBUFFERED": "1",
            "PYTHONPATH": str(workspace_root),
        }
        # Use pytest --collect-only to discover tests
        # Pattern is passed as-is; pytest handles directory traversal and globbing
        cmd = [python_executable, "-m", "pytest", "--collect-only", "-q", pattern]

        process = await asyncio.create_subprocess_exec(
            *cmd,
            cwd=str(workspace_root),
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
        )

        stdout, _ = await process.communicate()
        output = stdout.decode("utf-8", errors="replace")

        if process.returncode != 0:
            return f"Collection failed (exit {process.returncode}):\n{output[-2000:]}"

        # Parse collected test nodes
        lines = output.strip().split("\n")
        test_nodes = []
        for line in lines:
            line = line.strip()
            if line and ("::" in line or line.endswith(".py")):
                # Filter out non-test lines
                if "test_" in line or "check_" in line:
                    test_nodes.append(line)

        if not test_nodes:
            return f"No tests found matching pattern: {pattern}"

        return f"Discovered {len(test_nodes)} test node(s):\n" + "\n".join(test_nodes)

    except Exception as e:
        return nagato_error(str(e), tool="nagato_discover_tests")


# Non-prefixed aliases for MCP server compatibility
run_test = nagato_run_test
run_gold_full = nagato_run_gold_full
run_configured_suite = nagato_run_configured_suite
discover_tests = nagato_discover_tests
__all__ = ['nagato_run_test', 'nagato_run_gold_full', 'nagato_run_configured_suite', 'nagato_discover_tests']
