"""The task Dockerfile: the Helix template's realm blocks byte for byte, plus the task's own dependency steps."""
from __future__ import annotations

import json
import re
from pathlib import Path

DEPS_START = "# === task dependencies (edit me) ==="
DEPS_END = "# === BEGIN realm repo setup (do not edit) ==="
REPO_END = "# === END realm repo setup ==="
POST_START = "# === task build steps after the repo (edit me) ==="
POST_END = "# === end task build steps ==="
POST_NOTE = ("# Runs after the history is flattened: whatever it writes under /app must be ignored by the repo's\n"
             "# .gitignore (node_modules, target/, build output), or it would show up in the agent's patch.\n")
REALM_BLOCK = re.compile(r"# === BEGIN (realm [^=(]+?)\s*(?:\(do not edit\))?\s*===.*?# === END \1\s*===", re.S)


def realm_blocks(text: str) -> dict[str, str]:
    return {m.group(1).strip(): m.group(0) for m in REALM_BLOCK.finditer(text)}


def realm_blocks_match(template_text: str, text: str) -> list[str]:
    """Names of the template's realm blocks that are missing or changed in text (empty = untouched)."""
    want, have = realm_blocks(template_text), realm_blocks(text)
    problems = [name for name, block in want.items() if have.get(name) != block]
    tail_want = template_text[template_text.index(REPO_END):].split(POST_START)[0] if REPO_END in template_text else ""
    for line in ("COPY media/ /media/", "COPY skills/ /opt/helix-skills/"):
        if line in tail_want and line not in text:
            problems.append(line)
    return problems


def section(text: str, start: str, end: str) -> str:
    if start not in text or end not in text:
        return ""
    return text.split(start, 1)[1].split(end, 1)[0]


def compose(template_text: str, deps: str, post: str = "") -> str:
    """The template with the deps block filled and a post-repo block after the realm repo setup."""
    head, rest = template_text.split(DEPS_START, 1)
    comment_lines = []
    for line in rest.split(DEPS_END, 1)[0].splitlines():
        if line.startswith("#"):
            comment_lines.append(line)
        else:
            break
    tail = DEPS_END + rest.split(DEPS_END, 1)[1]
    deps_block = DEPS_START + "\n" + "\n".join(comment_lines) + "\n" + deps.strip("\n") + "\n\n"
    if post.strip():
        before, after = tail.split(REPO_END, 1)
        after = after.split("\n", 1)[1] if "\n" in after else ""
        tail = (before + REPO_END + "\n\n" + POST_START + "\n" + POST_NOTE + post.strip("\n") + "\n" + POST_END + "\n"
                + after)
    return head + deps_block + tail


def defaults(language: str, repo: Path) -> tuple[str, str, dict]:
    """(deps, post-repo steps, runner info) for a language, from files at the repo root. A starting point: the
    authoring engine edits these when the build or the tests fail."""
    root = Path(repo)
    if language == "python":
        deps = "RUN uv pip install --system --break-system-packages pytest"
        return deps, "", {"runner": "pytest", "log_parser": "parse_log_pytest"}
    if language in ("typescript", "javascript"):
        pkg = {}
        try:
            pkg = json.loads((root / "package.json").read_text())
        except (OSError, ValueError):
            pass
        deps_text = json.dumps({**(pkg.get("devDependencies") or {}), **(pkg.get("dependencies") or {})})
        runner = "vitest" if "vitest" in deps_text else "jest" if "jest" in deps_text else "mocha" if "mocha" in deps_text else "unknown"
        pm = str(pkg.get("packageManager") or "")
        if (root / "pnpm-lock.yaml").exists():
            ver = pm.split("@", 1)[1].split("+")[0] if pm.startswith("pnpm@") else "9"
            deps = f"RUN npm install -g pnpm@{ver}"
            post = "RUN pnpm install --frozen-lockfile --ignore-scripts"
        elif (root / "yarn.lock").exists():
            ver = pm.split("@", 1)[1].split("+")[0] if pm.startswith("yarn@") else "1.22.22"
            deps = f"RUN corepack enable && corepack prepare yarn@{ver} --activate"
            post = "RUN yarn install --frozen-lockfile --ignore-scripts || yarn install --immutable"
        else:
            deps = "RUN npm --version"
            post = "RUN npm ci --ignore-scripts --no-audit --no-fund || npm install --ignore-scripts --no-audit --no-fund"
        deps = "ENV CI=true HUSKY=0 PUPPETEER_SKIP_DOWNLOAD=1 PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1\n" + deps
        parser = {"vitest": "parse_log_vitest", "jest": "parse_log_jest", "mocha": "parse_log_js"}.get(runner, "parse_log_jest")
        return deps, post, {"runner": runner, "log_parser": parser}
    if language == "rust":
        deps = ("RUN apt-get update \\\n && apt-get install -y --no-install-recommends build-essential pkg-config \\\n"
                " && rm -rf /var/lib/apt/lists/*\n"
                "ENV CARGO_HOME=/usr/local/cargo \\\n    RUSTUP_HOME=/usr/local/rustup \\\n    PATH=/usr/local/cargo/bin:${PATH}\n"
                "RUN curl --proto '=https' --tlsv1.2 -sSf https://sh.rustup.rs \\\n"
                "      | sh -s -- -y --default-toolchain 1.95.0 --profile minimal")
        post = 'RUN cargo fetch && cargo test --no-run -j"$M1_BUILD_JOBS"\nENV CARGO_NET_OFFLINE=true'
        return deps, post, {"runner": "cargo", "log_parser": "parse_log_cargo"}
    if language == "go":
        deps = "COPY --from=golang:1.26-bookworm /usr/local/go /usr/local/go\nENV PATH=/usr/local/go/bin:${PATH}"
        post = "RUN go mod download && (go test -count=1 -run '^$' ./... > /dev/null 2>&1 || true)\nENV GOFLAGS=-mod=mod GOPROXY=off"
        return deps, post, {"runner": "go test", "log_parser": "parse_log_gotest"}
    return "", "", {"runner": "unknown", "log_parser": "parse_log_pytest"}


def test_cmd(runner: str, targets: list[str]) -> str:
    t = " ".join(_q(x) for x in targets)
    if runner == "pytest":
        return f"python -m pytest -v -rA -p no:cacheprovider --color=no {t}".strip()
    if runner == "vitest":
        return f"npx vitest run --reporter=verbose --no-color {t}".strip()
    if runner == "jest":
        return f"npx jest --ci --verbose --colors=false {t}".strip()
    if runner == "mocha":
        return f"npx mocha --reporter spec {t}".strip()
    if runner == "go test":
        return f"go test -v -count=1 {t or './...'}"
    if runner == "cargo":
        return "cargo test --no-fail-fast -j\"$M1_BUILD_JOBS\""
    return t


def _q(s: str) -> str:
    return s if re.fullmatch(r"[A-Za-z0-9_./@:+=-]+", s) else "'" + s.replace("'", "'\\''") + "'"
