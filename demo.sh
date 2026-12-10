#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

TASK='Build a tiny Secret Santa web app: Node + Express API with an in-memory store (create a group, add people, draw names so nobody gets themselves), a single-page festive frontend in vanilla HTML/CSS/JS served by the same server, and tests with node:test. Must run with npm install && npm start on port 3000.'

usage() {
    cat <<'USAGE'
Usage: ./demo.sh [--mock]

Run the Secret Santa demo with three elves and keep the finished app live for 10 minutes.

Options:
  --mock       Use scripted mock elves for a dry run on real Archil infrastructure: no Claude calls and no Claude quota.
  -h, --help   Show this help.
USAGE
}

mock=0
while (($#)); do
    case "$1" in
        --mock)
            mock=1
            ;;
        -h|--help)
            usage
            exit 0
            ;;
        *)
            echo "Unknown argument: $1" >&2
            usage >&2
            exit 2
            ;;
    esac
    shift
done

if ((mock)); then
    mode_line='mock: scripted elves, no Claude calls and no Claude quota'
    mock_suffix=' --mock'
else
    mode_line='Claude: real Claude Code elf brains'
    mock_suffix=''
fi

cat <<INFO
Elves demo: Secret Santa
Mode: ${mode_line}

This terminal will run:
  uv run elves run "${TASK}" --elves 3 --keep-alive 10${mock_suffix}

As soon as the job starts, open a second terminal in this directory and run:
  uv run elves watch <job>

To find the job id, run this in the second terminal:
  uv run elves jobs

The newest job is normally the first row. This terminal also prints it near the start as:
  >> Job <job> (...): creating Santa's sandbox

Starting now...
INFO

if ((mock)); then
    uv run elves run "$TASK" --elves 3 --keep-alive 10 --mock
else
    uv run elves run "$TASK" --elves 3 --keep-alive 10
fi
