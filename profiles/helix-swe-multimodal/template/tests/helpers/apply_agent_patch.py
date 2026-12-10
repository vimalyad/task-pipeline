"""Apply the recorded agent patch to a clean verifier checkout."""

from __future__ import annotations

import argparse
import fnmatch
import json
import subprocess
import sys
from pathlib import Path


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo", required=True, type=Path)
    parser.add_argument("--patch", required=True, type=Path)
    parser.add_argument("--config", required=True, type=Path)
    parser.add_argument("--test-patch", required=True, type=Path)
    parser.add_argument("--manifest", required=True, type=Path)
    parser.add_argument("--agent-diff", required=True, type=Path)
    args = parser.parse_args()

    if not args.patch.is_file():
        print(f"agent patch is missing: {args.patch}", file=sys.stderr)
        return 1
    if not args.test_patch.is_file() or not args.test_patch.stat().st_size:
        print(f"graded test patch is missing: {args.test_patch}", file=sys.stderr)
        return 1

    try:
        config = json.loads(args.config.read_text(encoding="utf-8"))
        protected = config.get("protected_paths")
        if not isinstance(protected, list) or not protected or any(
            not isinstance(path, str)
            or not path
            or path.startswith("/")
            or ".." in Path(path).parts
            for path in protected
        ):
            raise ValueError("protected_paths must list relative test file patterns")
        targets = subprocess.run(
            ["git", "apply", "--numstat", str(args.test_patch)],
            capture_output=True, text=True, check=True,
        ).stdout.splitlines()
        test_paths = [line.split("\t", 2)[2] for line in targets]
        if not test_paths or any(
            not any(fnmatch.fnmatchcase(path, pattern) for pattern in protected)
            for path in test_paths
        ):
            raise ValueError("protected_paths must cover every test_patch.diff path")
        excluded = ["tests/**", *protected]
        model_paths = [
            line.split("\t", 2)[2]
            for line in subprocess.run(
                ["git", "apply", "--allow-empty", "--numstat", str(args.patch)],
                capture_output=True, text=True, check=True,
            ).stdout.splitlines()
        ]
        modified_tests = [
            path for path in model_paths
            if any(fnmatch.fnmatchcase(path, pattern) for pattern in excluded)
        ]
        # Agent-created test files can also affect discovery and fixtures.
        excludes = [f"--exclude={path}" for path in excluded]
        base = subprocess.run(
            ["git", "-C", str(args.repo), "rev-list", "--max-parents=0", "HEAD"],
            capture_output=True,
            text=True,
            check=True,
        ).stdout.splitlines()[-1]
        # The agent patch is captured against this commit. Dockerfile build
        # steps may have changed tracked files after it, so restore the same
        # preimage before applying the patch in the verifier.
        subprocess.run(
            ["git", "-C", str(args.repo), "reset", "--hard", base],
            capture_output=True,
            text=True,
            check=True,
        )
        command = ["git", "-C", str(args.repo), "apply", "--allow-empty", *excludes]
        for flags in (["--check"], []):
            result = subprocess.run(
                [*command, *flags, str(args.patch)],
                capture_output=True,
                text=True,
                check=False,
            )
            if result.returncode:
                print(
                    result.stderr.strip() or "agent patch did not apply",
                    file=sys.stderr,
                )
                return 1
        subprocess.run(
            ["git", "-C", str(args.repo), "add", "-A"],
            capture_output=True, text=True, check=True,
        )
        args.agent_diff.write_bytes(subprocess.check_output(
            ["git", "-C", str(args.repo), "diff", "--cached", "--binary", base]
        ))
        for flags in (["--check"], []):
            result = subprocess.run(
                ["git", "-C", str(args.repo), "apply", *flags, str(args.test_patch)],
                capture_output=True, text=True, check=False,
            )
            if result.returncode:
                print(result.stderr.strip() or "test patch did not apply", file=sys.stderr)
                return 1
        args.manifest.write_text(json.dumps({
            "restored": test_paths,
            "modified_by_agent": modified_tests,
            "absent_before_restore": [],
        }))
    except (
        OSError,
        ValueError,
        json.JSONDecodeError,
        subprocess.CalledProcessError,
        IndexError,
    ) as exc:
        print(f"could not apply agent patch: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
