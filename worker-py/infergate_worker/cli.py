import argparse
import os
import subprocess
import sys

import uvicorn

from infergate_worker.worker import replay_dlq, run_worker_loop


def main() -> None:
    parser = argparse.ArgumentParser(prog="infergate-worker")
    sub = parser.add_subparsers(dest="command", required=True)

    sub.add_parser("run-worker", help="Start the SQS job consumer worker")

    api_p = sub.add_parser("run-api", help="Start the internal Jobs API server")
    api_p.add_argument("--host", default="0.0.0.0")
    api_p.add_argument("--port", type=int, default=int(os.getenv("JOBS_API_PORT", "8082")))

    dlq_p = sub.add_parser("replay-dlq", help="Re-drive messages from SQS DLQ back to main queue")
    dlq_p.add_argument("--max-messages", type=int, default=100)

    sub.add_parser("migrate", help="Run Alembic database migrations to head")

    args = parser.parse_args()
    if args.command == "run-worker":
        run_worker_loop()
    elif args.command == "run-api":
        uvicorn.run("infergate_worker.jobs_api:app", host=args.host, port=args.port, access_log=False)
    elif args.command == "replay-dlq":
        count = replay_dlq(max_messages=args.max_messages)
        print(f"Replayed {count} DLQ message(s).")
    elif args.command == "migrate":
        rc = subprocess.call([sys.executable, "-m", "alembic", "upgrade", "head"])
        sys.exit(rc)


if __name__ == "__main__":
    main()
