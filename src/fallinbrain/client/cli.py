"""fallinbrain: log in to a server, install the assistant hooks, and run them."""

import argparse
import dataclasses
import getpass
import json
import logging
import logging.handlers
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from fallinbrain.client import hooks, install
from fallinbrain.client.api import BrainClient, RejectedError, ServerUnavailableError
from fallinbrain.client.config import (
    ClientConfig,
    ConfigError,
    Paths,
    default_paths,
    load_config,
    save_config,
)
from fallinbrain.client.distill import DistillError, choose_distiller
from fallinbrain.client.queue import QueueWorker, pending_jobs
from fallinbrain.client.routing import detect_git_remote, resolve
from fallinbrain.client.tokens import KeyringTokenStore, TokenStore

log = logging.getLogger("fallinbrain.client")
LOG_BYTES = 1_000_000


@dataclasses.dataclass
class App:
    paths: Paths
    tokens: TokenStore
    client_factory: Callable[..., BrainClient] = BrainClient
    out: Callable[[str], None] = print
    ask: Callable[[str], str] = input

    def config(self) -> ClientConfig:
        return load_config(self.paths)


def _configure_logging(paths: Paths) -> None:
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        paths.log_file, maxBytes=LOG_BYTES, backupCount=2, encoding="utf-8"
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    root = logging.getLogger("fallinbrain")
    root.handlers = [handler]
    root.setLevel(logging.INFO)


def _read_token(args: argparse.Namespace) -> str:
    if args.token_stdin:
        return sys.stdin.readline().strip()
    return getpass.getpass("Token (fb_...): ").strip()


def cmd_login(app: App, args: argparse.Namespace) -> int:
    config = app.config()
    server = (args.server or config.server or "").rstrip("/")
    if not server:
        app.out("Pass --server the first time you log in.")
        return 2
    token = _read_token(args)
    try:
        with app.client_factory(server, token) as client:
            visible = {vault["key"] for vault in client.list_vaults()}
    except (RejectedError, ServerUnavailableError) as error:
        app.out(f"Login failed: {error}")
        return 1
    if args.vault not in visible:
        app.out(f"This token cannot reach vault '{args.vault}'.")
        return 1
    app.tokens.set(server, args.vault, token)
    vaults = config.vaults if args.vault in config.vaults else (*config.vaults, args.vault)
    default = args.vault if args.default or not config.default_vault else config.default_vault
    save_config(
        app.paths,
        dataclasses.replace(config, server=server, vaults=vaults, default_vault=default),
    )
    app.out(f"Token for vault '{args.vault}' stored in the OS keychain.")
    return 0


def cmd_logout(app: App, args: argparse.Namespace) -> int:
    config = app.config()
    app.tokens.delete(config.require_server(), args.vault)
    vaults = tuple(vault for vault in config.vaults if vault != args.vault)
    default = None if config.default_vault == args.vault else config.default_vault
    save_config(app.paths, dataclasses.replace(config, vaults=vaults, default_vault=default))
    app.out(f"Token for vault '{args.vault}' removed.")
    return 0


def cmd_status(app: App, args: argparse.Namespace) -> int:
    config = app.config()
    app.out(f"config: {app.paths.config_file}")
    app.out(f"server: {config.server or '(not set)'}")
    for vault in config.vaults:
        has_token = bool(config.server and app.tokens.get(config.server, vault))
        mark = " (default)" if vault == config.default_vault else ""
        app.out(f"vault {vault}{mark}: token {'stored' if has_token else 'missing'}")
    cwd = Path(args.cwd).resolve()
    remote = detect_git_remote(cwd)
    try:
        target = resolve(config, cwd, remote)
        capture = "on" if target.capture else "off"
        app.out(f"here: vault {target.vault}, capture {capture}, remote {remote or '(none)'}")
    except ConfigError as error:
        app.out(f"here: {error}")
    try:
        app.out(f"distiller: {choose_distiller(config.distiller).name}")
    except DistillError as error:
        app.out(f"distiller: {error}")
    jobs = pending_jobs(app.paths)
    sends = sum(1 for job in jobs if job.stage == "send")
    app.out(f"queue: {len(jobs) - sends} to distill, {sends} to send")
    return 0


def cmd_context(app: App, args: argparse.Namespace) -> int:
    deps = hooks.HookDeps(app.config(), app.paths, app.tokens, app.client_factory, lambda: None)
    output = hooks.session_start({"cwd": str(Path(args.cwd).resolve())}, deps)
    app.out(output["hookSpecificOutput"]["additionalContext"] if output else "No memories.")
    return 0


def cmd_flush(app: App, args: argparse.Namespace) -> int:
    config = app.config()
    worker = QueueWorker(
        config, app.paths, app.tokens, choose_distiller(config.distiller), app.client_factory
    )
    stats = worker.run()
    log.info(
        "flush: distilled %s, sent %s, duplicates %s, rejected %s, dropped %s, waiting %s",
        stats.distilled,
        stats.sent,
        stats.duplicates,
        stats.rejected,
        stats.dropped,
        stats.waiting,
    )
    if not args.quiet:
        reasons = f" ({', '.join(sorted(set(stats.rejections)))})" if stats.rejections else ""
        app.out(
            f"distilled {stats.distilled}, sent {stats.sent}, duplicates {stats.duplicates},"
            f" rejected {stats.rejected}{reasons},"
            f" dropped {stats.dropped}, waiting {stats.waiting}"
        )
    return 0


def _describe(memory: dict[str, Any]) -> str:
    lines = [f"[{memory['kind']}] {memory['title']}", memory["body"]]
    if memory.get("tags"):
        lines.append("Tags: " + ", ".join(memory["tags"]))
    if memory.get("project"):
        lines.append(f"Project: {memory['project']}")
    if memory.get("supersedes"):
        lines.append(f"Replaces: {memory['supersedes']}")
    return "\n".join(lines)


def cmd_review(app: App, args: argparse.Namespace) -> int:
    """Walk the memories waiting for review: accept, forget or skip each one."""
    config = app.config()
    server = config.require_server()
    token = app.tokens.get(server, args.vault)
    if token is None:
        app.out(f"No token for vault '{args.vault}'. Run `fallinbrain login` first.")
        return 1
    with app.client_factory(server, token) as client:
        pending = client.pending(args.vault)
        app.out(f"{len(pending)} memories waiting for review in '{args.vault}'.")
        for memory in pending:
            app.out("\n" + _describe(memory))
            if args.list:
                continue
            answer = app.ask("[a]ccept, [f]orget, [s]kip, [q]uit? ").strip().lower()[:1]
            if answer == "q":
                break
            if answer == "a":
                client.accept(args.vault, memory["id"])
                app.out("Accepted.")
            elif answer == "f":
                client.forget(args.vault, memory["id"])
                app.out("Forgotten.")
    return 0


def cmd_hook(app: App, args: argparse.Namespace) -> int:
    """Run one hook. Always exits 0: a broken hook must never block the assistant."""
    try:
        payload: Any = json.loads(sys.stdin.read() or "{}")
        deps = hooks.HookDeps(app.config(), app.paths, app.tokens, app.client_factory)
        if args.action == "session-start":
            output = hooks.session_start(payload, deps)
            if output:
                app.out(json.dumps(output))
        else:
            hooks.capture(payload, deps)
    except Exception:  # logged, never raised into the assistant
        log.exception("hook %s failed", args.action)
    return 0


def cmd_install_hooks(app: App, args: argparse.Namespace) -> int:
    path = Path(args.settings) if args.settings else install.default_settings_path()
    install.install(path)
    app.out(f"Hooks installed in {path}")
    return 0


def cmd_uninstall_hooks(app: App, args: argparse.Namespace) -> int:
    path = Path(args.settings) if args.settings else install.default_settings_path()
    removed = install.uninstall(path)
    app.out(f"Hooks removed from {path}" if removed else f"No fallinbrain hooks in {path}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fallinbrain", description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    login = sub.add_parser("login", help="store a vault token in the OS keychain")
    login.add_argument("--server", help="server URL (needed the first time)")
    login.add_argument("--vault", required=True)
    login.add_argument("--default", action="store_true", help="make it the default vault")
    login.add_argument("--token-stdin", action="store_true", help="read the token from stdin")
    login.set_defaults(handler=cmd_login)

    logout = sub.add_parser("logout", help="remove a vault token")
    logout.add_argument("--vault", required=True)
    logout.set_defaults(handler=cmd_logout)

    for name, handler, text in (
        ("status", cmd_status, "show configuration, routing and queue"),
        ("context", cmd_context, "print the briefing a session here would get"),
    ):
        command = sub.add_parser(name, help=text)
        command.add_argument("--cwd", default=".")
        command.set_defaults(handler=handler)

    review = sub.add_parser("review", help="accept or forget memories waiting for review")
    review.add_argument("--vault", required=True)
    review.add_argument("--list", action="store_true", help="only list them")
    review.set_defaults(handler=cmd_review)

    flush = sub.add_parser("flush", help="distill and send queued captures now")
    flush.add_argument("--quiet", action="store_true")
    flush.set_defaults(handler=cmd_flush)

    hook = sub.add_parser("hook", help="run a Claude Code hook (reads its JSON on stdin)")
    hook.add_argument("action", choices=["session-start", "capture"])
    hook.set_defaults(handler=cmd_hook)

    for name, handler, text in (
        ("install-hooks", cmd_install_hooks, "add the hooks to Claude Code settings"),
        ("uninstall-hooks", cmd_uninstall_hooks, "remove the hooks"),
    ):
        command = sub.add_parser(name, help=text)
        command.add_argument("--settings", help="settings file (default ~/.claude/settings.json)")
        command.set_defaults(handler=handler)
    return parser


def main(argv: Sequence[str] | None = None, app: App | None = None) -> int:
    args = build_parser().parse_args(argv)
    app = app or App(default_paths(), KeyringTokenStore())
    _configure_logging(app.paths)
    handler: Callable[[App, argparse.Namespace], int] = args.handler
    try:
        return handler(app, args)
    except (ConfigError, DistillError, RejectedError, ServerUnavailableError) as error:
        app.out(f"error: {error}")
        return 2
