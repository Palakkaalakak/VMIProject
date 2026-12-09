#!/bin/bash
# Double-click in Finder to update the existing clone without discarding local work.
cd -P -- "$(dirname -- "$0")" || exit 1
export PATH="$PATH:/opt/homebrew/bin:/usr/local/bin"

finish() {
    printf '\n[VMI] %s\n' "$2"
    if [[ -t 0 ]]; then read -r -p 'Press Return to close...' _; fi
    exit "$1"
}

if ! git --version >/dev/null 2>&1; then
    finish 1 'Install Git (run xcode-select --install in Terminal, or install it from https://git-scm.com/download/mac), then reopen Update VMI.command.'
fi
if [[ "$(git symbolic-ref --quiet --short HEAD)" != main ]]; then
    finish 1 'Update requires a Git clone of VMI on the main branch. A downloaded ZIP cannot update itself.'
fi

# Git restores tracked edits after the fast-forward; ignored account data and the venv stay in place.
git pull --ff-only --autostash origin main || finish 1 'Update failed. See Git’s output above; no local commits were overwritten.'
if [[ -n "$(git diff --name-only --diff-filter=U)" ]]; then
    finish 1 'The code updated, but some local edits conflict. See Git’s output and git stash list before restarting VMI.'
fi

if [[ -e .venv || -L .venv ]]; then
    bash './Start VMI.command' --install-only </dev/null || finish 1 'Code updated, but package setup failed. See the error above, then retry with Start VMI.command.'
fi

git log -1 --format='  %h  %cs  %s'
finish 0 'Updated. Close any running VMI window, then double-click Start VMI.command.'
