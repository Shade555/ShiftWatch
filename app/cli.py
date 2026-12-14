import argparse
import json
import sys
from pathlib import Path

from .jobs import process
from .store import ROOT, RULES, RUNTIME, event, load_rules, read_json, setup_logging


def main():
    p = argparse.ArgumentParser(prog="python -m app.cli")
    sub = p.add_subparsers(dest="command", required=True)
    for name in ("run", "ingest", "analyze", "answers", "benchmark", "serve", "verify"):
        cmd = sub.add_parser(name)
        cmd.add_argument("--runtime", type=Path, default=RUNTIME)
        if name in {"run", "ingest", "benchmark", "verify"}:
            cmd.add_argument("--data-dir", type=Path, default=ROOT / "data")
        if name in {"run", "ingest", "analyze", "benchmark"}:
            cmd.add_argument("--config", type=Path, default=RULES)
        if name in {"run", "ingest"}:
            cmd.add_argument("--workers", type=int, choices=range(1, 33))
        if name == "benchmark":
            cmd.add_argument("--repeats", type=int, choices=range(1, 11), default=3)
        if name in {"run", "serve"}:
            cmd.add_argument("--port", type=int, default=8000)
    args = p.parse_args()
    setup_logging()
    event("command_start", command=args.command)
    try:
        if hasattr(args, "config"):
            rules = load_rules(args.config)
            if getattr(args, "workers", None):
                rules.pipeline.workers = args.workers
            event("configuration_validated")
        if args.command in {"run", "analyze", "ingest"}:
            result = process(args.command, args.runtime, getattr(args, "data_dir", None), rules)
            print(json.dumps(result.get("answers", result.get("metrics")), indent=2), flush=True)
        elif args.command == "answers":
            ref = read_json(args.runtime / "published.json")
            if not ref:
                raise ValueError("No published analysis")
            print(json.dumps(read_json(args.runtime / (ref["id"] + ".json"))["answers"], indent=2))
        elif args.command == "benchmark":
            from .verification import benchmark

            print(json.dumps(benchmark(args.data_dir, args.runtime, rules, args.repeats), indent=2))
        elif args.command == "verify":
            from .verification import verify

            print(json.dumps(verify(args.data_dir, args.runtime), indent=2))
        if args.command in {"serve", "run"}:
            import uvicorn
            from .web import create_app

            uvicorn.run(create_app(args.runtime), host="127.0.0.1", port=args.port)
        return 0
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        print(f"ShiftWatch: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
