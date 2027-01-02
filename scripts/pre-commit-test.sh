#!/usr/bin/env bash
# Run pyguitest-recorder's check suite -- tests, ruff lint, ruff format, mypy,
# the shell and workflow linters, and the coverage floor -- and report a
# pass/fail summary. Intended as the gate to clear before committing.
#
# The command list mirrors .github/workflows/ci.yml rather than inventing a
# house style, so a green run here means what CI means: CI's `lint` job (its
# five commands), the `tests` job's suite, and the coverage floor the
# `tests (evdev)` job holds. Three of those report SKIP rather than failing
# when the tool is absent, because they are pinned in CI's lint job rather
# than carried by the `dev` extra (see the comment on `dev` in
# pyproject.toml): shellcheck, actionlint, and coverage -- the last also
# needs evdev, since the floor is the number measured *with* the wayland
# extra, and without it the evdev reader counts as entirely uncovered.
#
# What is deliberately not here
# are the parts of those jobs which describe the runner rather than the tree --
# `pip install -e '.[x11,dev]'` -- so run this with the extra installed in the
# interpreter it points at.
#
# Two of `.[x11,dev]`'s contents it does check up front, because a green run
# without them means less than it looks: pytest, mypy and ruff, or there is
# nothing to run; and pyguitest, which the generator asks for the installed
# API before it will emit a call. CI installs that extra for exactly this
# reason -- without pyguitest the generator's own checks pass vacuously, which
# is worse than failing -- so its absence here is a setup problem, not a skip.
#
# `--full` adds CI's `build` job, so far as it is checkable here: the sdist and
# wheel built into a temporary directory (CI's `python -m build` fills dist/;
# this writes nothing into the tree), `twine check --strict` over them, and --
# when HEAD is exactly a v* tag -- the tag-matches-the-packaged-version check.
# An interpreter without the build and twine packages reports SKIP, not a pass.
#
# It also checks that PyPI has been serving the pyguitest floor for long enough
# that every CI runner can install it, and runs the suite on the oldest
# supported Python.
#
# The `hosts` check repeats the suite with the package seeing Windows and then
# macOS. `scripts/hooks/pre-push` runs all of this before a push; enable it with
# `git config core.hooksPath scripts/hooks`.
#
# Not covered, deliberately:
#
#   live     records a real application on a real X server (Xvfb, zenity, the
#            at-spi packages) and checks what came out. That job earns its
#            place -- its first two runs found a RECORD context enabled on the
#            wrong connection and a window context taken from the compositor,
#            neither reachable from a unit test, both with a green suite. It
#            is not a thing to do to the desktop you are sitting at, even
#            headless in a nested server. Run `./scripts/live-capture-check.py`
#            by hand when capture or the decoder is what you changed.
#   publish  runs on a v* tag and uploads to PyPI. Not a gate.
#
# Note it checks the working tree, not the index. If you have unstaged
# changes, that is not what `git commit` is about to record.
#
# Usage:
#   ./scripts/pre-commit-test.sh             run everything
#   ./scripts/pre-commit-test.sh -k mypy     only checks whose name matches (repeatable)
#   ./scripts/pre-commit-test.sh -v          stream each check's output as it runs
#   ./scripts/pre-commit-test.sh -q          summary only; do not dump failure logs
#   ./scripts/pre-commit-test.sh -x          stop at the first failure
#   ./scripts/pre-commit-test.sh --full      also build the sdist and wheel,
#                                            twine-check them, and check the
#                                            tag when HEAD is one; check the
#                                            pyguitest floor is published; run
#                                            the suite on the oldest Python
#   ./scripts/pre-commit-test.sh --no-skip   fail, not SKIP, on a missing tool
#
# Exit status: 0 all passed (a SKIP is not a pass, but is not a failure
# either), 1 one or more checks failed, 2 setup problem.

set -uo pipefail

# Repo root, not this script's own directory (scripts/): every check below runs
# `cd "$ROOT"`, and pyproject.toml/src/tests live one level up.
ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
PYTHON="${PYTHON:-python3}"
RUFF="${RUFF:-ruff}"

# name|command[|guard|needs]. Run from the repository root, via eval, so the
# quoting here is ordinary shell quoting. CI's `lint` job, then its `tests`
# job, then the coverage floor from `tests (evdev)`. Bare `.`, not
# `src tests`: this repo's own config lints everything it ships, including the
# scripts the live job runs.
#
# The last three carry a guard, so a machine without the tool reports SKIP and
# names what it could not check -- the same contract `--full`'s build check
# has, and the reason these are not preflight requirements: the gate is run on
# the macOS, Windows and FreeBSD boxes too.
CHECKS=(
    "ruff|$RUFF check ."
    "format|$RUFF format --check ."
    "mypy|$PYTHON -m mypy"
    "tests|$PYTHON -m pytest -q"
    "hosts|check_hosts"
    "shell|shellcheck scripts/*.sh scripts/hooks/*|needs_shellcheck|shellcheck"
    "actions|actionlint|needs_actionlint|actionlint"
    "coverage|$PYTHON -m coverage run -m pytest -q && $PYTHON -m coverage report|needs_coverage|coverage and evdev (the floor is measured with the wayland extra)"
)

# name|command|guard|needs -- only with --full. The guard answers "are the
# tools here?" and is what turns a missing package into a SKIP instead of a
# failure; `needs` is what to name in the SKIP line.
FULL_CHECKS=(
    "build|check_build|needs_build|the build and twine packages"
    "floor|$PYTHON scripts/check-floor-published.py"
    "floorpy|check_floorpy|needs_uv|uv (for the floor-interpreter suite)"
)

# ---------------------------------------------------------------- arguments

verbose=0
quiet=0
fail_fast=0
full=0
no_skip=0
want_checks=()

# The usage text is this script's own header: every comment line from line 2
# down to the first line that is not one. Extracted by pattern rather than by
# line number, so adding a paragraph up there cannot silently truncate --help
# -- or leak the `set` line below into it.
usage() {
    awk 'NR > 1 && !/^#/ { exit } NR > 1 { sub(/^# ?/, ""); print }' "${BASH_SOURCE[0]}"
}

while (($#)); do
    case "$1" in
        -k|--check)   [[ ${2:-} ]] || { echo "-k needs a value" >&2; exit 2; }
                      want_checks+=("$2"); shift 2 ;;
        -v|--verbose) verbose=1; shift ;;
        -q|--quiet)   quiet=1; shift ;;
        -x|--fail-fast) fail_fast=1; shift ;;
        --full)       full=1; shift ;;
        --no-skip)    no_skip=1; shift ;;
        -h|--help)    usage; exit 0 ;;
        *) echo "pre-commit-test.sh: unknown option '$1' (try --help)" >&2; exit 2 ;;
    esac
done

# ------------------------------------------------------------------ display

if [[ -t 1 ]]; then
    TTY=1
    BOLD=$'\033[1m'; DIM=$'\033[2m'; RED=$'\033[31m'; GREEN=$'\033[32m'
    YELLOW=$'\033[33m'; RESET=$'\033[0m'
else
    TTY=0
    BOLD=; DIM=; RED=; GREEN=; YELLOW=; RESET=
fi

now() { date +%s.%N; }

# ----------------------------------------------------------------- preflight

matches() {  # matches <needle-array-name> <value>; empty array matches all
    local -n _pats="$1"; local val="$2" pat
    ((${#_pats[@]} == 0)) && return 0
    for pat in "${_pats[@]}"; do [[ $val == *"$pat"* ]] && return 0; done
    return 1
}

[[ -f "$ROOT/pyproject.toml" ]] || {
    echo "pre-commit-test.sh: $ROOT does not look like the pyguitest-recorder repo" >&2
    exit 2
}

missing=()
command -v "$PYTHON" >/dev/null || missing+=("$PYTHON")
command -v "$RUFF" >/dev/null || missing+=("$RUFF")
"$PYTHON" -c 'import pytest' 2>/dev/null || missing+=("pytest (for $PYTHON)")
"$PYTHON" -c 'import mypy' 2>/dev/null || missing+=("mypy (for $PYTHON)")
# pyguitest is this package's hard dependency, not an optional one: the
# generator asks the installed Session which methods exist before it will emit
# a call to one, and validates what it wrote against that. CI installs it for
# exactly this reason -- without it those checks pass vacuously, which is worse
# than failing -- so its absence is a setup problem rather than a skip.
"$PYTHON" -c 'import pyguitest' 2>/dev/null || missing+=("pyguitest (for $PYTHON)")
# python-xlib earns the same treatment, by the same argument. `tests/test_x11.py`
# skips at *module* level without it -- `pytest.importorskip` on the very first
# import -- so the whole XRecord parse path, the keysym resolution under the
# shift state, the base-spelling rule and the restart contract report as one
# tidy "1 skipped" and the run still says it passed. Measured on this script's
# own venv: installing it took the suite from 1570 tests to 1753. The command
# below already tells the user to install `.[x11,dev]`; this makes it true
# rather than advisory.
"$PYTHON" -c 'import Xlib' 2>/dev/null || missing+=("python-xlib (for $PYTHON)")
if ((${#missing[@]})); then
    printf '%spre-commit-test.sh: not installed:%s %s\n' "$RED" "$RESET" "${missing[*]}" >&2
    echo "install with: pip install -e '.[x11,dev]'" >&2
    exit 2
fi

# evdev is *not* in the list above, and the asymmetry is deliberate rather than
# an oversight: the wayland extra needs a C extension and a Linux kernel header
# set, so requiring it would refuse this script on the macOS and FreeBSD boxes
# where it is also run. What that costs is said out loud instead of passing
# quietly -- `tests/test_wayland.py` and the evdev half of
# `tests/test_keysyms.py` (the check that keeps `_EVDEV_NAMES` honest against
# the real table) skip wholesale without it. CI's `tests (evdev)` job is what
# actually runs them.
if ! "$PYTHON" -c 'import evdev' 2>/dev/null; then
    printf '%spre-commit-test.sh: evdev is absent,%s so tests/test_wayland.py and the evdev half of tests/test_keysyms.py will skip entirely. Install with: pip install -e %s.[wayland]%s\n' \
        "$YELLOW" "$RESET" "'" "'" >&2
fi

LOGDIR="$(mktemp -d "${TMPDIR:-/tmp}/recorder-checks.XXXXXX")"

# -------------------------------------------------------------------- guards
#
# Named in the CHECKS table above and called through that name, which is why
# each carries a shellcheck disable: the call is `"$guard"` in the run loop,
# and no static reading of this file can see it.
#
# Two things to know before editing comments in this file, both learned the
# hard way: a comment line must not *begin* with the word "shellcheck", which
# that tool reads as a malformed directive to itself and refuses to parse; and
# the header block above is what `--help` prints, so a note meant for whoever
# edits this script belongs down here instead.

# shellcheck disable=SC2329 # invoked by name from the CHECKS table
needs_shellcheck() { command -v shellcheck >/dev/null 2>&1; }

# shellcheck disable=SC2329 # invoked by name from the CHECKS table
needs_actionlint() { command -v actionlint >/dev/null 2>&1; }

# Both, not just coverage: the floor in `[tool.coverage.report]` is the number
# CI's `tests (evdev)` job measures, and without evdev the whole evdev reader
# counts as missed -- a floor failure that says nothing about the change in
# front of you.
# shellcheck disable=SC2329 # invoked by name from the CHECKS table
needs_coverage() { "$PYTHON" -c 'import coverage, evdev' 2>/dev/null; }

# -------------------------------------------------------------------- hosts

# The suite twice more, with the package seeing Windows and then macOS: what
# CI's `windows` and `macos` jobs catch that a Linux run cannot, so far as it
# is a platform branch rather than a real platform API (tests/_host_view.py
# says where that line is). Both at once, since neither needs the other.
# shellcheck disable=SC2329 # invoked by name from the CHECKS table
check_hosts() {
    local host status=0
    local -A pids=()
    for host in win32 darwin; do
        "$PYTHON" -m pytest -q -p no:cacheprovider --as-platform "$host" \
            >"$LOGDIR/hosts-$host.log" 2>&1 &
        pids[$host]=$!
    done
    for host in win32 darwin; do
        wait "${pids[$host]}" || status=1
        printf -- '-- as %s\n' "$host"
        tail -n 18 "$LOGDIR/hosts-$host.log"
    done
    return "$status"
}

# --------------------------------------------------------------- full checks

# shellcheck disable=SC2329 # invoked by name from the FULL_CHECKS table
needs_build() { "$PYTHON" -c 'import build, twine' 2>/dev/null; }

# shellcheck disable=SC2329 # invoked by name from the FULL_CHECKS table
needs_uv() { command -v uv >/dev/null 2>&1; }

# The suite once more, on the floor interpreter against the pyguitest PyPI
# resolves today, with no display in the environment -- which is what CI's
# `tests` matrix actually runs and the dev box never does. The gap this
# closes is the recurring green-here-red-there shape: stdlib behavior that
# differs between the floor and the dev interpreter (the measured one:
# subprocess's bounded wait polls the child through time.sleep up to 3.13,
# so a global sleep patch races `ps` exiting), and a pyguitest published
# between the last local run and the push. One leg rather than a matrix,
# because the floor is where the differences accumulate; uv's cache makes
# the repeat runs cheap. The floor version is read off `requires-python`
# so this cannot drift from pyproject.toml.
# shellcheck disable=SC2329 # invoked by name from the FULL_CHECKS table
check_floorpy() {
    local venv floor status=0
    floor="$(sed -n 's/^requires-python *= *">=\([0-9.]*\)".*/\1/p' \
        "$ROOT/pyproject.toml")"
    if [[ -z $floor ]]; then
        echo "could not read requires-python from pyproject.toml"
        return 1
    fi
    venv="$(mktemp -d "${TMPDIR:-/tmp}/recorder-floorpy.XXXXXX")" || return 1
    (
        set -e
        uv venv --quiet --python "$floor" "$venv/env"
        VIRTUAL_ENV="$venv/env" uv pip install --quiet pytest -e "$ROOT"
        env -u DISPLAY -u WAYLAND_DISPLAY -u DBUS_SESSION_BUS_ADDRESS \
            "$venv/env/bin/python" -m pytest -q "$ROOT/tests"
    )
    status=$?
    rm -rf "$venv"
    return "$status"
}

# CI's build job, minus the artifact upload. Everything happens in a temporary
# directory rather than in dist/, so a release artifact already sitting in the
# tree is neither clobbered nor mistaken for this run's output.
# shellcheck disable=SC2329 # invoked by name from the FULL_CHECKS table
check_build() {
    local dist status=0
    dist="$(mktemp -d "${TMPDIR:-/tmp}/recorder-build.XXXXXX")" || return 1

    # A subshell under `set -e`, so the first failing step is where it stops --
    # the shape CI has, where each step is its own `run:`.
    (
        set -e
        "$PYTHON" -m build --outdir "$dist"
        "$PYTHON" -m twine check --strict "$dist"/*

        # CI's tag check, which only means anything when HEAD *is* a tag. A
        # PyPI version number can never be reused, so a tag disagreeing with
        # the packaged version has to fail rather than ship -- read back out of
        # the built artifact, not out of the source. The version is read from
        # __init__.py here, so this is the check that keeps `--version`, the
        # wheel and the tag telling the same story.
        tagged=""
        if command -v git >/dev/null &&
            tag="$(git -C "$ROOT" describe --exact-match --tags HEAD 2>/dev/null)"; then
            # Only when the tree is clean does HEAD's tag describe what was
            # just built. Preparing the next release leaves the version bumped
            # and uncommitted on top of the previous release's tag, which is
            # the normal state here and is not a mismatch -- the artifact
            # describes the working tree, which HEAD's tag does not claim to.
            # CI, which is what this check is for, always builds a clean
            # checkout.
            if [[ $tag == v* ]] &&
                [[ -z "$(git -C "$ROOT" status --porcelain 2>/dev/null)" ]]; then
                tagged="$tag"
            fi
        fi
        if [[ $tagged ]]; then
            built="$(cd "$dist" && printf '%s' pyguitest_recorder-*.tar.gz)"
            built="${built#pyguitest_recorder-}"
            built="${built%.tar.gz}"
            printf 'tag=%s packaged=%s\n' "$tagged" "$built"
            if [[ ${tagged#v} != "$built" ]]; then
                echo "tag $tagged does not match the packaged version $built" \
                    "-- fix __version__ in src/pyguitest_recorder/__init__.py" \
                    "or retag."
                exit 1
            fi
        fi
    )
    status=$?

    rm -rf "$dist"
    return "$status"
}

# --------------------------------------------------------------------- run

results=()   # "check|status|duration|logfile"
failed=0
ran=0
skipped=0
run_start="$(now)"

printf '%s%s%s  %s  %s\n' "$BOLD" "pre-commit-test" "$RESET" \
       "$("$PYTHON" -V 2>&1)" "${DIM}$(date '+%F %T')${RESET}"
printf '\n%s== pyguitest-recorder ==%s\n' "$BOLD" "$RESET"

active_checks=("${CHECKS[@]}")
((full)) && active_checks+=("${FULL_CHECKS[@]}")

for entry in "${active_checks[@]}"; do
    IFS='|' read -r name cmd guard needs <<<"$entry"
    matches want_checks "$name" || continue

    # A guard that says no is a SKIP: printed, counted, and not a failure.
    # --full on a machine without the build packages is a legitimate run, and
    # the summary says which claims it did not check.
    if [[ $guard ]] && ! "$guard"; then
        if ((no_skip)); then
            printf '  %-8s %sFAIL%s  %s(%s not available)%s\n' \
                   "$name" "$RED" "$RESET" "$DIM" "$needs" "$RESET"
            echo "$needs not available, and --no-skip was given" \
                >"$LOGDIR/$name.log"
            results+=("$name|FAIL|-|$LOGDIR/$name.log")
            ((ran++)); ((failed++))
            ((fail_fast)) && break
            continue
        fi
        printf '  %-8s %sSKIP%s  %s(%s not available)%s\n' \
               "$name" "$YELLOW" "$RESET" "$DIM" "$needs" "$RESET"
        results+=("$name|SKIP|-|")
        ((skipped++))
        continue
    fi

    log="$LOGDIR/$name.log"
    if ((verbose)); then
        printf '  %-8s %s$ %s%s\n' "$name" "$DIM" "$cmd" "$RESET"
    elif ((TTY)); then
        printf '  %-8s %s...%s' "$name" "$DIM" "$RESET"
    fi

    start="$(now)"
    if ((verbose)); then
        ( cd "$ROOT" && eval "$cmd" ) 2>&1 | tee "$log"
        status=${PIPESTATUS[0]}
    else
        ( cd "$ROOT" && eval "$cmd" ) >"$log" 2>&1
        status=$?
    fi
    dur="$(awk -v a="$start" -v b="$(now)" 'BEGIN { printf "%.1fs", b - a }')"
    ((ran++))

    cr=$'\r'; { ((verbose)) || ((!TTY)); } && cr=''
    if ((status == 0)); then
        printf '%s  %-8s %sPASS%s  %6s\n' "$cr" "$name" "$GREEN" "$RESET" "$dur"
        results+=("$name|PASS|$dur|$log")
    else
        printf '%s  %-8s %sFAIL%s  %6s  %s(exit %d)%s\n' "$cr" \
               "$name" "$RED" "$RESET" "$dur" "$DIM" "$status" "$RESET"
        results+=("$name|FAIL|$dur|$log")
        ((failed++))
        ((fail_fast)) && break
    fi
done

((ran + skipped)) || { echo "pre-commit-test.sh: no checks matched" >&2; rm -rf "$LOGDIR"; exit 2; }

# ----------------------------------------------------------------- summary

total_dur="$(awk -v a="$run_start" -v b="$(now)" 'BEGIN { printf "%.1fs", b - a }')"

if ((failed && !quiet && !verbose)); then
    for entry in "${results[@]}"; do
        IFS='|' read -r name status dur log <<<"$entry"
        [[ $status == FAIL ]] || continue
        printf '\n%s---- %s ----%s\n' "$YELLOW" "$name" "$RESET"
        # Long test failures are the norm; the tail is where the summary is.
        tail -n 40 "$log"
        printf '%sfull log: %s%s\n' "$DIM" "$log" "$RESET"
    done
fi

# Named rather than counted alone: a skip is --full telling you which claims
# this machine could not check, and a run without them is still a pass.
list_skipped() {
    local entry name status
    for entry in "${results[@]}"; do
        IFS='|' read -r name status _ _ <<<"$entry"
        [[ $status == SKIP ]] && printf '  %sSKIP%s %s\n' "$YELLOW" "$RESET" "$name"
    done
}

printf '\n%s%s%s  ' "$BOLD" "summary" "$RESET"
if ((failed == 0)); then
    printf '%s%d/%d passed%s' "$GREEN" "$ran" "$ran" "$RESET"
    ((skipped)) && printf ', %s%d skipped%s' "$YELLOW" "$skipped" "$RESET"
    printf ' in %s\n' "$total_dur"
    list_skipped
    rm -rf "$LOGDIR"
    exit 0
fi

printf '%s%d of %d failed%s' "$RED" "$failed" "$ran" "$RESET"
((skipped)) && printf ', %s%d skipped%s' "$YELLOW" "$skipped" "$RESET"
printf ' in %s\n' "$total_dur"
list_skipped
for entry in "${results[@]}"; do
    IFS='|' read -r name status dur log <<<"$entry"
    [[ $status == FAIL ]] && printf '  %sFAIL%s %s\n' "$RED" "$RESET" "$name"
done
printf '%slogs kept in %s%s\n' "$DIM" "$LOGDIR" "$RESET"
exit 1