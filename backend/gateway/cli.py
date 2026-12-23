"""Administration from the server's shell: python -m gateway.cli --help"""

import argparse
import asyncio
from dataclasses import replace
from typing import get_args

from sqlalchemy.exc import IntegrityError

from gateway.auth import new_team
from gateway.config import get_settings
from gateway.db import SqlTeamStore
from gateway.dependencies import create_engine
from gateway.errors import ApiError
from gateway.routing import RoutingPolicy

POLICIES = get_args(RoutingPolicy)


async def run(args: argparse.Namespace) -> None:
    settings = get_settings()
    engine = create_engine(settings)
    store = SqlTeamStore(engine)
    try:
        if args.command == "create-team":
            key, team = new_team(settings, args.name)
            await store.create_team(
                replace(
                    team,
                    default_provider=args.default_provider,
                    default_model=args.default_model,
                    routing_policy=args.routing_policy,
                )
            )
            print(f"Team slug: {team.slug}\nKey prefix: {team.key_prefix}")
            print(f"API key (shown only once): {key}")
        elif args.command == "set-routing-policy":
            policy = None if args.policy == "none" else args.policy
            try:
                found = await store.set_routing_policy(args.slug, policy)
            except IntegrityError:
                raise SystemExit(
                    "This team has a default provider or model, so it cannot have a policy."
                ) from None
            if not found:
                raise SystemExit("No such team.")
            print("Routing policy updated.")
        elif args.command == "revoke-key":
            if not await store.revoke_key(args.prefix):
                raise SystemExit("No such key.")
            print("Key revoked.")
        else:
            if not await store.deactivate_team(args.slug):
                raise SystemExit("No such team.")
            print("Team deactivated.")
    finally:
        await engine.dispose()


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m gateway.cli")
    commands = parser.add_subparsers(dest="command", required=True)
    create = commands.add_parser("create-team", help="create a team and its API key")
    create.add_argument("--name", required=True)
    create.add_argument("--default-provider", choices=["openai", "groq"])
    create.add_argument("--default-model")
    create.add_argument("--routing-policy", choices=POLICIES)
    route = commands.add_parser("set-routing-policy", help="set or clear a team's policy")
    route.add_argument("--slug", required=True)
    route.add_argument("--policy", required=True, choices=[*POLICIES, "none"])
    commands.add_parser("revoke-key").add_argument("--prefix", required=True)
    commands.add_parser("deactivate-team").add_argument("--slug", required=True)
    args = parser.parse_args()
    if args.command == "create-team" and args.routing_policy:
        # An empty string is still a value the database would reject beside a policy.
        if args.default_provider is not None or args.default_model is not None:
            parser.error("--routing-policy cannot be combined with a default provider or model")
    try:
        asyncio.run(run(args))
    except ApiError as error:
        raise SystemExit(f"{error.message} Set TAP_API_KEY_PEPPER.") from None


if __name__ == "__main__":
    main()
