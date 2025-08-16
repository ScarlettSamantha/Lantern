#!/usr/bin/env python3

import argparse
import concurrent.futures
import fnmatch
import json
from glob import glob
import logging
import os
import shlex
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, Iterable, List, Literal, Sequence, Set, cast

LOG: logging.Logger = logging.getLogger("autostart")
DEFAULT_COMPOSE_FILES: tuple[
    Literal["compose.yaml"],
    Literal["compose.yml"],
    Literal["docker-compose.yaml"],
    Literal["docker-compose.yml"],
] = (
    "compose.yaml",
    "compose.yml",
    "docker-compose.yaml",
    "docker-compose.yml",
)
GLOB_CHARS: Set[str] = set("*?[]")


def _is_running_state(state: str) -> bool:
    s = state.lower()
    return s == "running" or s.startswith("up") or s == "healthy" or s == "starting"


class ComposeError(RuntimeError):
    pass


@dataclass(frozen=True)
class PsEntry:
    name: str
    project: str
    service: str
    state: str  # e.g., "running", "exited", "restarting", etc.


@dataclass
class ComposeProject:
    root: Path
    compose_file: Path | None
    services_should_run: Set[str]
    services_running: Set[str]
    services_to_start: Set[str] = field(default_factory=set)  # type: ignore
    services_started: Set[str] = field(default_factory=set)  # type: ignore

    def decide_actions(self, allow: Set[str] | None) -> None:
        target: Set[str] = filter_by_allowlist(self.services_should_run, allow)
        self.services_to_start = target - self.services_running


class ComposeRunner:
    def __init__(self, logger: logging.Logger) -> None:
        self.logger = logger
        self.cmd_base: List[str] = self._detect_compose_command()

    def _detect_compose_command(self) -> List[str]:
        def ok(argv: List[str]) -> bool:
            try:
                res: subprocess.CompletedProcess[str] = subprocess.run(
                    argv + ["version"],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    check=False,
                    text=True,
                )
                return res.returncode == 0
            except FileNotFoundError:
                return False

        if ok(["docker", "compose"]):
            self.logger.debug("Using 'docker compose'.")
            return ["docker", "compose"]
        if ok(["docker-compose"]):
            self.logger.debug("Using 'docker-compose'.")
            return ["docker-compose"]
        raise ComposeError(
            "Neither 'docker compose' nor 'docker-compose' is available in PATH."
        )

    def _run(
        self,
        args: Sequence[str],
        cwd: Path,
        check: bool = True,
        capture: bool = True,
    ) -> subprocess.CompletedProcess[str]:
        cmd: List[str] = [*self.cmd_base, *args]
        self.logger.debug(
            "Running: %s (cwd=%s)", " ".join(shlex.quote(c) for c in cmd), cwd
        )
        try:
            cp: subprocess.CompletedProcess[str] = subprocess.run(
                cmd,
                cwd=str(cwd),
                stdout=subprocess.PIPE if capture else None,
                stderr=subprocess.PIPE if capture else None,
                text=True,
                check=False,
            )
        except FileNotFoundError as e:
            raise ComposeError(f"Failed to execute {cmd[0]!r}: {e}") from e

        if check and cp.returncode != 0:
            msg = cp.stderr.strip() if cp.stderr else f"exit code {cp.returncode}"
            raise ComposeError(f"Command failed: {' '.join(cmd)} :: {msg}")
        return cp

    def config_as_json(self, cwd: Path) -> Dict[str, Any]:
        cp: subprocess.CompletedProcess[str] = self._run(
            ["config", "--format", "json"], cwd=cwd, check=True
        )
        try:
            return json.loads(cp.stdout)
        except json.JSONDecodeError as e:
            raise ComposeError(
                "Unable to parse 'docker compose config' JSON output."
            ) from e

    def ps(self, cwd: Path) -> List[PsEntry]:
        cp: subprocess.CompletedProcess[str] = self._run(
            ["ps", "--format", "json"], cwd=cwd, check=False
        )
        if cp.returncode == 0 and cp.stdout.strip():
            try:
                raw: Dict[str, Any] = json.loads(cp.stdout)
                if isinstance(raw, list):
                    return [
                        PsEntry(
                            name=str(item.get("Name", "")),  # type: ignore
                            project=str(item.get("Project", "")),  # type: ignore
                            service=str(item.get("Service", "")),  # type: ignore
                            state=str(item.get("State", "")),  # type: ignore
                        )
                        for item in raw
                    ]
            except json.JSONDecodeError:
                pass

        cp = self._run(["ps"], cwd=cwd, check=True)
        lines: List[str] = [ln for ln in (cp.stdout or "").splitlines() if ln.strip()]
        entries: List[PsEntry] = []
        if len(lines) >= 2:
            hdr = lines[0]
            try:
                svc_col: int = hdr.index("SERVICE")
                state_col: int = hdr.index("STATE")
            except ValueError:
                svc_col = 0
                state_col = 0
            for ln in lines[1:]:
                parts: List[str] = ln.split()
                if not parts:
                    continue
                service = parts[0] if parts else ""
                state = parts[1] if len(parts) > 1 else ""
                entries.append(
                    PsEntry(name="", project="", service=service, state=state)
                )
        return entries

    def up_detached(self, cwd: Path, services: Sequence[str]) -> None:
        args: List[str] = ["up", "-d", *services] if services else ["up", "-d"]
        self._run(args, cwd=cwd, check=True, capture=True)


def find_candidate_dirs(
    patterns: Sequence[str],
    level: int,
    compose_files: Sequence[str] = DEFAULT_COMPOSE_FILES,
) -> List[Path]:
    results: Set[Path] = set()

    def dirs_at_exact_depth(base: Path, exact: int) -> Iterable[Path]:
        base = base.resolve()
        base_depth = len(base.parts)
        for root, dirs, _files in os.walk(base):
            cur = Path(root)
            depth = len(cur.parts) - base_depth
            if depth < exact:
                yield cur
                dirs[:] = [d for d in dirs if not d.startswith(".")]
            if depth == exact:
                yield cur
                dirs[:] = []
            else:
                dirs[:] = []

    any_match = False
    for pat in patterns:
        matches = [Path(p) for p in glob(pat, recursive=True)]
        if not matches:
            LOG.warning("Pattern matched nothing: %s", pat)
        for base in matches:
            any_match = True
            if not base.is_dir():
                continue
            for d in dirs_at_exact_depth(base, level):
                auto = d / ".auto_start"
                if not auto.is_file():
                    continue
                if any((d / name).is_file() for name in compose_files):
                    LOG.debug("Found compose file in %s; will scan.", d)
                else:
                    LOG.debug("No known compose file in %s; will still attempt.", d)
                results.add(d.resolve())

    if not any_match:
        LOG.warning("No patterns produced directories to scan.")
    return sorted(results)


def parse_auto_start_file(path: Path) -> Set[str] | None:
    try:
        text: str = path.read_text(encoding="utf-8")
    except Exception:
        return None
    services: Set[str] = set()
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        services.add(line)
    return services or None


def service_should_run(policy: Dict[str, Any]) -> bool:
    restart = str(policy.get("restart", "")).strip().lower()
    if restart in {"always", "unless-stopped", "on-failure"}:
        return True

    deploy: Any | None = policy.get("deploy")
    if isinstance(deploy, dict):
        rp: Any | None = deploy.get("restart_policy")  # type: ignore
        if isinstance(rp, dict):
            cond: str = str(cast(str, rp.get("condition", "")).strip().lower())  # type: ignore
            if cond in {"any", "on-failure"}:
                return True
    return False


def compute_should_run_services(cfg: Dict[str, Any]) -> Set[str]:
    services: Any = cfg.get("services", {})
    should: set[str] = set()
    if not isinstance(services, dict):
        return should
    for name, svc in services.items():
        if not isinstance(svc, dict):
            continue
        if service_should_run(svc):
            should.add(name)
    return should


def filter_by_allowlist(services: Set[str], allow: Set[str] | None) -> Set[str]:
    if not allow:
        return services
    out: Set[str] = set()
    for s in services:
        if any(fnmatch.fnmatch(s, pat) for pat in allow):
            out.add(s)
    return out


def scan_project(
    runner: ComposeRunner,
    proj_dir: Path,
    dry_run: bool,
) -> tuple[ComposeProject | None, str | None]:
    try:
        cfg: Dict[str, Any] = runner.config_as_json(proj_dir)
    except ComposeError as e:
        return (None, f"{proj_dir}: unable to read compose config: {e}")

    should: Set[str] = compute_should_run_services(cfg)
    if not should:
        return (
            None,
            f"{proj_dir}: no services with restart policy requiring auto-start; skipping.",
        )

    entries: List[PsEntry] = runner.ps(proj_dir)
    running: Set[str] = {e.service for e in entries if _is_running_state(e.state)}

    proj = ComposeProject(
        root=proj_dir,
        compose_file=None,
        services_should_run=should,
        services_running=running,
    )
    allow: Set[str] | None = parse_auto_start_file(proj_dir / ".auto_start")
    proj.decide_actions(allow=allow)

    if not proj.services_to_start:
        return (proj, None)

    if dry_run:
        return (proj, None)

    to_start: List[str] = sorted(proj.services_to_start)
    proj.services_started = set(to_start)

    try:
        runner.up_detached(proj.root, to_start)
    except ComposeError as e:
        return (
            proj,
            f"{proj.root}: failed to start {to_start} :: {e}",
        )

    refreshed: List[PsEntry] = runner.ps(proj.root)

    proj.services_running = {e.service for e in refreshed if _is_running_state(e.state)}
    proj.decide_actions(allow=allow)
    return (proj, None)


def setup_logging(verbosity: int, log_file: Path | None) -> None:
    level = logging.WARNING
    if verbosity == 1:
        level = logging.INFO
    elif verbosity >= 2:
        level = logging.DEBUG

    handlers: List[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        fh = logging.FileHandler(str(log_file), encoding="utf-8")
        fh.setLevel(level)
        handlers.append(fh)

    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-8s %(name)s :: %(message)s",
        handlers=handlers,
    )


def main(argv: Sequence[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        prog="lantern",
        description="Scan directories for .auto_start and ensure docker compose services (with restart policy) are running.",
    )
    p.add_argument(
        "patterns",
        nargs="+",
        help="Glob patterns for base directories (e.g. '/srv/*', '/opt/projects/*').",
    )
    p.add_argument(
        "--level",
        type=int,
        default=0,
        help="Exact depth (levels below each matched base dir) to check for '.auto_start'. 0 = the base dir itself.",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Show what would be started without making changes.",
    )
    p.add_argument(
        "-j",
        "--jobs",
        type=int,
        default=os.cpu_count() or 4,
        help="Parallelism for scanning/starting (default: number of CPUs).",
    )
    p.add_argument(
        "-v",
        "--verbose",
        action="count",
        default=0,
        help="Increase verbosity (-v, -vv).",
    )
    p.add_argument(
        "--log-file",
        type=Path,
        help="Optional path to write a detailed log file.",
    )
    args: argparse.Namespace = p.parse_args(argv)

    setup_logging(args.verbose, args.log_file)

    LOG.info(
        "Starting scan. patterns=%s level=%d dry_run=%s",
        args.patterns,
        args.level,
        args.dry_run,
    )

    try:
        runner = ComposeRunner(LOG)
    except ComposeError as e:
        LOG.error("Compose not available: %s", e)
        return 2

    dirs: List[Path] = find_candidate_dirs(args.patterns, level=args.level)
    if not dirs:
        LOG.warning(
            "No candidate directories with .auto_start found at level %d with path.",
            args.level,
        )
        return 0

    LOG.info("Found %d candidate directories.", len(dirs))

    results: List[tuple[ComposeProject | None, str | None]] = []

    with concurrent.futures.ThreadPoolExecutor(
        max_workers=max(1, int(args.jobs))
    ) as ex:
        futs: List[
            concurrent.futures.Future[tuple[ComposeProject | None, str | None]]
        ] = [ex.submit(scan_project, runner, d, args.dry_run) for d in dirs]
        for fut in concurrent.futures.as_completed(futs):
            try:
                results.append(fut.result())
            except Exception as e:
                LOG.exception("Unhandled error while scanning: %s", e)

    started_total = 0
    errors: List[str] = []
    skipped: List[str] = []

    for proj, err in results:
        if err:
            if proj and not proj.services_should_run:
                skipped.append(f"{proj.root} :: {err}")
            else:
                errors.append(err)
            continue
        if not proj:
            continue

        if args.dry_run:
            if proj.services_to_start:
                LOG.info(
                    "[DRY] %s: would start -> %s",
                    proj.root,
                    ", ".join(sorted(proj.services_to_start)),
                )
            else:
                LOG.info("[DRY] %s: all target services already running.", proj.root)
        else:
            if proj.services_started:
                LOG.info(
                    "[RUN] %s: started -> %s",
                    proj.root,
                    ", ".join(sorted(proj.services_started)),
                )
            else:
                LOG.info("%s: all target services running.", proj.root)

        if not args.dry_run:
            started_total += len(proj.services_started)

    logging.shutdown()
    try:
        import gc, threading  # local refs so module globals are alive

        gc.collect()
        shutdown = getattr(threading, "_shutdown", None)
        if callable(shutdown):  # type: ignore[attr-defined]
            shutdown()
    except Exception:
        pass

    if args.dry_run:
        print("\nDRY-RUN summary:")
    else:
        print("\nSummary:")

    print(f"  Projects inspected: {len(dirs)}")
    print(f"  Errors:            {len(errors)}")
    if errors and args.verbose:
        for e in errors:
            print(f"    - {e}")

    if args.dry_run:
        print("  Actions:           shown above (no changes made)")
    else:
        print(f"  Services started:  {started_total}")

    return 0 if not errors else 1


if __name__ == "__main__":
    raise SystemExit(main())
