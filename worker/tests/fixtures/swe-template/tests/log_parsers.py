import json, re, sys
from pathlib import Path

_NAME_FIRST = re.compile(r"^(?P<name>\S+::\S+)\s+(?P<status>PASSED|FAILED|SKIPPED|ERROR)\b")
_STATUS_FIRST = re.compile(r"^(?P<status>PASSED|FAILED|SKIPPED|ERROR)\s+(?P<name>\S+::\S+)")

def parse_log_pytest(log):
    out = {}
    for line in log.splitlines():
        s = line.strip()
        if not s:
            continue
        m = _NAME_FIRST.match(s) or _STATUS_FIRST.match(s)
        if m:
            out[m.group("name")] = m.group("status")
    return out

NAME_TO_PARSER = {"parse_log_pytest": parse_log_pytest}

def main():
    stdout_log, stderr_log, output_path = sys.argv[1:4]
    config_path = sys.argv[4] if len(sys.argv) > 4 else None
    name = "parse_log_pytest"
    if config_path and Path(config_path).is_file():
        name = json.loads(Path(config_path).read_text()).get("log_parser") or name
    parser = NAME_TO_PARSER.get(name, parse_log_pytest)
    combined = ""
    for p in (stdout_log, stderr_log):
        if p and Path(p).is_file():
            combined += Path(p).read_text(errors="replace") + "\n"
    results = parser(combined)
    Path(output_path).write_text(json.dumps({"tests": [{"name": n, "status": s} for n, s in results.items()]}))

if __name__ == "__main__":
    main()
