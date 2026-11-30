"""Operator commands. Run from the backend directory:

    python -m app.cli create-staff --email ops@example.com --name "Ops" --role ADMIN
    python -m app.cli seed-demo --admin-email admin@example.com --admin-name "Admin"

Passwords are read from a hidden prompt, or from the SUPPORTIQ_PASSWORD variable for
automation, so they never appear in shell history or the process list.
"""

import argparse
import asyncio
import getpass
import os
import sys

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.db.session import create_engine, create_session_factory
from app.models.enums import UserRole
from app.seed import seed_demo
from app.services.auth import AuthService

MIN_PASSWORD = 12


async def _create_staff(email: str, name: str, role: UserRole, password: str) -> int:
    settings = get_settings()
    engine = create_engine(settings.database_url)
    try:
        factory = create_session_factory(engine)
        async with factory() as session:
            user = await AuthService(session, settings).create_staff_account(
                email=email, full_name=name, password=password, role=role
            )
            print(f"Created {user.role} account {user.email} ({user.id})")
        return 0
    except (AppError, ValueError, SQLAlchemyError) as exc:  # reported to the operator
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        await engine.dispose()


async def _seed(admin_email: str, admin_name: str, password: str) -> int:
    try:
        counts = await seed_demo(get_settings(), admin_email, admin_name, password)
    except (AppError, ValueError, SQLAlchemyError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    print(
        "Demo data ready: "
        f"{counts['knowledge_bases']} knowledge base(s), {counts['documents']} document(s) ingested, "
        f"{counts['skipped']} already present, {counts['accounts']} account(s) created"
    )
    return 0


def _password(prompt: str) -> str | None:
    password = os.environ.get("SUPPORTIQ_PASSWORD") or getpass.getpass(prompt)
    if len(password) < MIN_PASSWORD:
        print(f"Error: password must be at least {MIN_PASSWORD} characters", file=sys.stderr)
        return None
    return password


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)

    create = sub.add_parser("create-staff", help="Create an ADMIN or SUPPORT_AGENT account")
    create.add_argument("--email", required=True)
    create.add_argument("--name", required=True)
    create.add_argument("--role", required=True, choices=[UserRole.ADMIN.value, UserRole.SUPPORT_AGENT.value])

    seed = sub.add_parser("seed-demo", help="Load the ShopSphere demo knowledge base")
    seed.add_argument("--admin-email", required=True)
    seed.add_argument("--admin-name", required=True)

    args = parser.parse_args(argv)
    password = _password("Password (min 12 characters): ")
    if password is None:
        return 2
    if args.command == "create-staff":
        return asyncio.run(_create_staff(args.email, args.name, UserRole(args.role), password))
    return asyncio.run(_seed(args.admin_email, args.admin_name, password))


if __name__ == "__main__":
    raise SystemExit(main())
