"""Review and explicitly approve a bounded, local-only CPU or GPU smoke run."""

import argparse
import json
import signal
import sys
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(description="Local developer llama.cpp runner, not server consent")
    commands = parser.add_subparsers(dest="command", required=True)
    review = commands.add_parser("review", help="Print the complete request and its approval digest")
    review.add_argument("--request", type=Path, required=True)
    run = commands.add_parser("run", help="Execute locally with explicit digest approval")
    run.add_argument("--request", type=Path, required=True)
    run.add_argument("--runtime", type=Path, required=True, help="Pinned local runtime archive")
    run.add_argument("--runtime-extra", type=Path, action="append", default=[],
                     help="Pinned local archive for each request runtime_extras entry, in order")
    run.add_argument("--model", type=Path, action="append", required=True,
                     help="Pinned local GGUF; repeat in manifest order for split files")
    run.add_argument("--workspace", type=Path, required=True, help="Existing parent for private jobs")
    run.add_argument("--approve-development-digest", required=True)
    fetch = commands.add_parser("fetch-model", help="Download an explicitly approved public model")
    fetch.add_argument("--request", type=Path, required=True)
    fetch.add_argument("--cache", type=Path, required=True, help="Private model cache directory")
    fetch.add_argument("--approve-development-digest", required=True)
    fetch.add_argument("--timeout", type=float, default=60, help="Total acquisition deadline in seconds")
    fetch.add_argument("--attempts", type=int, default=3, help="At most three complete download attempts")
    cleanup = commands.add_parser("cleanup", help="Remove a finished job's runtime, retaining evidence")
    cleanup.add_argument("--job", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        from .planning_validation import PlanError, load_json
        from .runner_contract import DEVELOPMENT_REQUESTS, validate_request
    except ModuleNotFoundError as error:
        if error.name not in {"jsonschema", "packaging"}:
            raise
        print("Runner commands require agent[plan].", file=sys.stderr)
        return 2
    handlers = {}
    runner = None
    download_cancel = None
    interrupted = []
    try:
        if args.command == "cleanup":
            from .runner import cleanup_run

            cleanup_run(args.job)
            print(json.dumps({"state": "cleaned", "evidence_retained": True}))
            return 0
        spec = load_json(args.request)
        digest = validate_request(spec)
        if spec["schema_version"] not in DEVELOPMENT_REQUESTS:
            # Job requests are built only by the connected agent from a checked lease.
            raise PlanError("development_request_required")
        if args.command == "review":
            print(json.dumps({"request": spec, "development_approval_digest": digest,
                              "server_consent_verified": False}, ensure_ascii=False, indent=2))
            return 0
        if args.command == "fetch-model":
            from threading import Event

            from .model_cache import acquire_model

            download_cancel = Event()
        else:
            from .runner import LlamaRunner

            if not spec.get("model_files") and len(args.model) != 1:
                raise PlanError("model_file_paths_mismatch")
            runner = LlamaRunner(spec, args.runtime, args.model if spec.get("model_files") else args.model[0], args.workspace,
                                 approved_digest=args.approve_development_digest,
                                 extra_paths=args.runtime_extra)

        def handle_signal(number, _frame):
            interrupted.append(number)
            if download_cancel is not None:
                download_cancel.set()
            elif number == signal.SIGINT:
                runner.cancel()
            else:
                runner.stop()

        for number in (signal.SIGINT, signal.SIGTERM):
            handlers[number] = signal.signal(number, handle_signal)
        if args.command == "fetch-model":
            result = acquire_model(
                spec, args.cache, approved_digest=args.approve_development_digest,
                cancel_event=download_cancel, timeout_seconds=args.timeout,
                max_attempts=args.attempts,
            )
            paths = result["model_path"]
            print(json.dumps({**result, "state": "cached",
                              "model_path": [str(path) for path in paths] if isinstance(paths, list) else str(paths)}))
            return 128 + interrupted[0] if interrupted else 0
        runner.start()
        print(json.dumps({"state": "started", "job_dir": str(runner.job_dir),
                          "server_consent_verified": False}), flush=True)
        manifest = runner.wait()
        print(json.dumps({"state": manifest["state"], "job_dir": str(runner.job_dir),
                          "manifest": "manifest.json", "server_consent_verified": False}), flush=True)
        if interrupted:
            return 128 + interrupted[0]
        return 0 if manifest["state"] == "succeeded" else 2
    except PlanError as error:
        if args.command == "fetch-model" and interrupted and error.code == "model_download_cancelled":
            state = "cancelled" if interrupted[0] == signal.SIGINT else "stopped"
            print(json.dumps({"state": state, "reason": error.code}), file=sys.stderr)
            return 128 + interrupted[0]
        print(json.dumps({"state": "failed", "reason": error.code}), file=sys.stderr)
        return 2
    except (OSError, ValueError):
        print(json.dumps({"state": "failed", "reason": "runner_io_failed"}), file=sys.stderr)
        return 1
    finally:
        # Handles caller stdout disappearing while the child is still alive.
        if runner is not None:
            try:
                runner.close()
            except OSError:
                # Reached only after a failure already reported above; a manifest that
                # could not be finalized stays unfinished, so cleanup keeps refusing it.
                pass
        for number, handler in handlers.items():
            signal.signal(number, handler)


if __name__ == "__main__":
    raise SystemExit(main())
