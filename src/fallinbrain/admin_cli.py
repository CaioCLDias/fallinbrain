"""``fallinbrain-admin``: server-side bootstrap commands, run where the database is.

Creating the first vault and the first admin token cannot go through the API (nothing can
authenticate yet), so these commands talk to the database directly.
"""

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from alembic import command
from alembic.config import Config

from fallinbrain.api.deps import (
    access_service,
    oauth_service,
    sqlalchemy_repositories,
    vault_service,
)
from fallinbrain.core.config import get_settings
from fallinbrain.core.database import get_session_factory
from fallinbrain.core.errors import DomainError
from fallinbrain.domain.memory import CapturePolicy
from fallinbrain.embeddings import get_embedder
from fallinbrain.repositories.memory import SqlAlchemyMemoryRepository
from fallinbrain.services.indexing import reindex

MIGRATIONS_DIR = Path(__file__).parent / "migrations"


def alembic_config() -> Config:
    config = Config()
    config.set_main_option("script_location", str(MIGRATIONS_DIR))
    return config


def _migrate(_args: argparse.Namespace) -> str:
    command.upgrade(alembic_config(), "head")
    return "Database is at the latest migration."


def _create_vault(args: argparse.Namespace) -> str:
    with get_session_factory()() as session:
        vault = vault_service(sqlalchemy_repositories(session)).create_vault(
            None, args.key, args.name, CapturePolicy(args.policy), args.deny or ()
        )
    return f"Created vault '{vault.key}' (policy {vault.policy})."


def _issue_token(args: argparse.Namespace) -> str:
    with get_session_factory()() as session:
        issued = access_service(sqlalchemy_repositories(session)).issue(
            args.name, args.scope, issued_by=None
        )
    return (
        f"Token for '{issued.credential.name}' ({', '.join(sorted(issued.credential.scopes))}):\n"
        f"{issued.token}\n"
        "It is shown only once. Store it in a keychain or secret manager."
    )


def _reindex(_args: argparse.Namespace) -> str:
    embedder = get_embedder()
    if embedder is None:
        return "Embeddings are off (FALLINBRAIN_EMBEDDINGS=none): nothing to do."
    with get_session_factory()() as session:
        count = reindex(SqlAlchemyMemoryRepository(session), embedder, session)
    return f"Embedded {count} memories."


def _prune(_args: argparse.Namespace) -> str:
    with get_session_factory()() as session:
        removed = oauth_service(sqlalchemy_repositories(session), get_settings()).prune()
    return f"Removed {removed} expired OAuth tokens and requests."


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fallinbrain-admin", description=__doc__)
    commands = parser.add_subparsers(required=True)

    migrate = commands.add_parser("migrate", help="Apply database migrations.")
    migrate.set_defaults(handler=_migrate)

    vault = commands.add_parser("create-vault", help="Create a vault.")
    vault.add_argument("key", help="Lowercase slug, e.g. personal")
    vault.add_argument("name")
    vault.add_argument("--policy", choices=[p.value for p in CapturePolicy], default="review")
    vault.add_argument("--deny", action="append", help="Denylisted term (repeatable)")
    vault.set_defaults(handler=_create_vault)

    token = commands.add_parser("issue-token", help="Issue a personal access token.")
    token.add_argument("name", help="What the token is for, e.g. 'laptop claude code'")
    token.add_argument(
        "--scope",
        action="append",
        required=True,
        help="'admin' or 'vault:<key>:read|write|review' (repeatable)",
    )
    token.set_defaults(handler=_issue_token)

    index = commands.add_parser(
        "reindex", help="Embed memories that have no vector yet (after enabling embeddings)."
    )
    index.set_defaults(handler=_reindex)

    prune = commands.add_parser("prune", help="Delete expired OAuth tokens and requests.")
    prune.set_defaults(handler=_prune)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        print(args.handler(args))
    except DomainError as exc:
        print(f"error [{exc.code}]: {exc.message}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
