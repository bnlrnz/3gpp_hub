from __future__ import annotations

import argparse
import json

from .config import load
from .daily import run_daily
from .jobs import JobBusy, JobRunner


def main() -> int:
    parser = argparse.ArgumentParser(prog="3gpp-hub")
    parser.add_argument("-c", "--config", default="config.toml")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("serve", help="run the landing page")
    sub.add_parser("daily", help="run daily jobs and send the digest")
    run = sub.add_parser("run", help="run one job now")
    run.add_argument("job")
    sub.add_parser("status", help="print the last run of every job")
    publish = sub.add_parser(
        "publish", help="publish one reviewed analytics image to the public gallery"
    )
    publish.add_argument("--tool", required=True, help="analytics tool slug")
    publish.add_argument("--run", required=True, help="run id, or 'imported'")
    publish.add_argument("--artifact", required=True, help="image path from the run manifest")
    publish.add_argument("--title", required=True, help="public title")
    publish.add_argument("--description", default="", help="public description")
    publish.add_argument("--id", dest="release_id", help="stable release id (default: title slug)")
    unpublish = sub.add_parser("unpublish", help="remove a public analytics image")
    unpublish.add_argument("release_id")
    sub.add_parser("publications", help="list public analytics releases")
    args = parser.parse_args()

    config = load(args.config)

    if args.command == "serve":
        from .web import create_app

        create_app(config).run(host=config.server_host, port=config.server_port)
        return 0

    if args.command == "daily":
        results, failed = run_daily(config)
        for result in results:
            print(f"{result['name']}: {result['status']}")
        return 1 if failed else 0

    if args.command == "run":
        try:
            status = JobRunner(config).run(args.job)
        except KeyError:
            print(f"unknown job: {args.job}")
            return 2
        except JobBusy as error:
            print(error)
            return 3
        print(json.dumps(status, indent=2))
        return 0 if status["status"] == "ok" else 1

    if args.command == "status":
        runner = JobRunner(config)
        for name in config.jobs:
            status = runner.read_status(name) or {"status": "never run"}
            print(f"{name}: {status.get('status')}")
        return 0

    if args.command == "publish":
        from . import publications

        try:
            entry = publications.publish(
                config,
                tool_slug=args.tool,
                run_id=args.run,
                artifact_path=args.artifact,
                title=args.title,
                description=args.description,
                release_id=args.release_id,
            )
        except ValueError as error:
            print(f"cannot publish: {error}")
            return 2
        print(json.dumps(entry, indent=2))
        return 0

    if args.command == "unpublish":
        from . import publications

        if not publications.unpublish(config, args.release_id):
            print(f"unknown public release: {args.release_id}")
            return 1
        print(f"unpublished {args.release_id}")
        return 0

    if args.command == "publications":
        from . import publications

        releases = publications.public_releases(config)
        for release in releases:
            print(f"{release['id']}\t{release['digest']}\t{release['title']}")
        return 0

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
