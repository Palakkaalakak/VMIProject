#!/bin/bash
# Double-click in Finder. Ctrl+C or closing Terminal stops VMI.
cd -P -- "$(dirname -- "$0")" || exit 1

# Finder/Terminal may not load the shell configuration that adds Homebrew to PATH.
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"

fail() {
    printf '\n[VMI] %s\n' "$1" >&2
    if [[ -t 0 ]]; then read -r -p 'Press Return to close...' _; fi
    exit 1
}

venv_python="$PWD/.venv/bin/python"
supported() {
    "$1" -c 'import sys; sys.exit(sys.version_info < (3, 11))' >/dev/null 2>&1
}

if ! supported "$venv_python"; then
    if [[ -e .venv || -L .venv ]]; then
        fail 'This .venv does not work on this Mac. Rename or remove only .venv (not data), then reopen Start VMI.command.'
    fi
    python_path=
    for candidate in python3 python3.{15,14,13,12,11}; do
        candidate_path=$(command -v "$candidate") || continue
        # Avoid invoking the Xcode installation prompt for the system Python stub.
        if [[ "$candidate_path" == /usr/bin/python3 ]] && ! xcode-select -p >/dev/null 2>&1; then
            continue
        fi
        if supported "$candidate_path"; then python_path="$candidate_path"; break; fi
    done
    [[ -n "$python_path" ]] || fail 'Install Python 3.11 or newer from https://www.python.org/downloads/macos/ and reopen Start VMI.command.'
    printf '[VMI] Creating the private Python environment, one time only...\n'
    "$python_path" -m venv .venv || fail 'Could not create .venv. See the error above.'
fi

"$venv_python" -m vmi.launch "$@"
result=$?
if [[ "$result" -eq 130 || "$result" -eq 129 ]]; then exit 0; fi
if [[ "$result" -ne 0 ]]; then fail 'VMI stopped with an error. See the messages above.'; fi
