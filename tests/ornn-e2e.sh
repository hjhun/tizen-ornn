#!/usr/bin/env bash
# VM end-to-end scenario for ornn dependency resolution (U3 BR5.1, BR5.2).
# Run in a Tizen guest as tizen with the ornn under test on PATH. The consumer
# spec must list a package of the producer in BuildRequires, and both projects
# need server RPMs so that ornn restore can bring them back:
#
#     tests/ornn-e2e.sh PRODUCER_DIR CONSUMER_DIR
#
# Every round runs, checking each exit code against docs/ornn-contract.md:
#   producer ornn build --no-install      0
#   consumer ornn build                   0, using the producer's local RPM
#                                         when the requirement was unmet
#                                         before the build, else skipped
#   producer ornn install PACKAGE...      0
#   producer and consumer ornn status     0
#   consumer ornn restore                 0 or 10
#   producer ornn restore PACKAGE...      0 or 10
#
# ORNN_E2E_ROUNDS sets the round count (default 3). ORNN_E2E_DESTRUCTIVE=1
# also removes the consumer packages and one producer package the consumer
# build requires, then checks that the next consumer build installs it again.
# Without it that step changes nothing and is reported as skipped.
# The output of every step stays under /var/tmp/ornn-e2e.*/ for inspection and
# is also copied to stderr, so the su password prompt of ornn install stays
# visible. ornn install runs su - root, which needs a terminal on stdin, so the
# script refuses to start without one.
set -uo pipefail

usage() {
    echo 'Usage: tests/ornn-e2e.sh PRODUCER_DIR CONSUMER_DIR' >&2
    exit 2
}
(( $# == 2 )) || usage
producer=$(cd -- "$1" && pwd -P) || usage
consumer=$(cd -- "$2" && pwd -P) || usage
rounds=${ORNN_E2E_ROUNDS:-3}
if ! [[ $rounds =~ ^[1-9][0-9]*$ ]]; then
    echo "ORNN_E2E_ROUNDS must be a positive integer: $rounds" >&2
    exit 2
fi
user=$(id -un)
if [[ $user != tizen ]]; then
    echo "Run as tizen (current: $user). Use: su - tizen" >&2
    exit 1
fi
command -v ornn >/dev/null || { echo 'ornn is not on PATH' >&2; exit 1; }
if [[ ! -t 0 ]]; then
    echo 'tests/ornn-e2e.sh needs a terminal for su: run it from a tizen login shell, not with redirected stdin' >&2
    exit 1
fi
shopt -s nullglob
specs=("$consumer"/*.spec "$consumer"/packaging/*.spec)
if (( ${#specs[@]} != 1 )); then
    echo "expected one spec in $consumer or its packaging/" >&2
    exit 2
fi
# The guest runs bash 3.2: no mapfile, and an empty "${array[@]}" is unbound
# under set -u, so arrays that may be empty expand as ${a[@]+"${a[@]}"}.
build_requires=()
while IFS= read -r line; do
    build_requires+=("$line")
done < <(rpmspec -q --buildrequires "${specs[0]}" | awk '{ print $1 }' | sort -u)
logs=$(mktemp -d /var/tmp/ornn-e2e.XXXXXXXX)
echo "# logs: $logs"

passed=0 skipped=0 round=0 step=0 round_failed=0 out=
ok() { echo "ok - round $round: $1"; }
not_ok() {
    echo "not ok - round $round: $1"
    [[ -z $out ]] || tail -n 20 "$out" | sed 's/^/#   /'
    round_failed=1
}
skip() {
    echo "ok - round $round: $1 # SKIP $2"
    skipped=$((skipped + 1))
}
# run CODES DIR ARGS...: run ornn ARGS in DIR, accepting any of CODES. ornn
# keeps the caller's terminal on stdin for su; its stdout and stderr go to the
# step log and to stderr. PIPESTATUS[0] is the exit code of ornn, not tee.
run() {
    local codes=$1 dir=$2 code
    shift 2
    step=$((step + 1))
    out=$logs/round$round-step$step.log
    (cd -- "$dir" && ornn "$@") 2>&1 | tee "$out" >&2
    code=${PIPESTATUS[0]}
    if [[ " $codes " == *" $code "* ]]; then
        ok "ornn $* in $dir exited $code"
        return 0
    fi
    not_ok "ornn $* in $dir exited $code, expected ${codes// / or }"
    return 1
}
# Print the real path of the run directory a build reported in $out.
workspace() {
    local attempt
    attempt=$(sed -n 's/^Ornn build workspace: //p' "$out" | head -n 1)
    [[ -n $attempt ]] && readlink -f -- "$attempt"
}
package_names() {
    local -a files=("$1"/RPMS/*/*.rpm)
    (( ${#files[@]} )) && rpm -qp --qf '%{NAME}\n' "${files[@]}" | sort -u
}

one_round() {
    local producer_run consumer_run dep name line
    local -a produced=() consumed=() installed=() required=() unmet=()
    run 0 "$producer" build --no-install || return
    producer_run=$(workspace) || { not_ok 'the producer build named no workspace'; return; }
    while IFS= read -r line; do
        produced+=("$line")
    done < <(package_names "$producer_run")
    while IFS= read -r line; do
        required+=("$line")
    done < <(comm -12 <(printf '%s\n' ${produced[@]+"${produced[@]}"}) \
        <(printf '%s\n' ${build_requires[@]+"${build_requires[@]}"}))
    if (( ${#required[@]} == 0 )); then
        not_ok "the consumer spec requires none of: ${produced[*]+${produced[*]}}"
        return
    fi
    dep=${required[0]}
    # Before the build: which producer packages the consumer requires are not
    # provided by anything installed. Only those make ornn use a local build.
    for name in "${required[@]}"; do
        rpm -q --whatprovides "$name" >/dev/null 2>&1 || unmet+=("$name")
    done
    run 0 "$consumer" build || return
    consumer_run=$(workspace) || { not_ok 'the consumer build named no workspace'; return; }
    if (( ${#unmet[@]} == 0 )); then
        skip 'the consumer uses the local producer RPM' \
            "its BuildRequires ${required[*]} were already installed"
    elif grep -Fq "ornn: using local build $producer_run/" "$out"; then
        ok 'the consumer used the local producer RPM'
    else
        not_ok "the consumer did not report a local RPM from $producer_run"
    fi
    run 0 "$producer" install "${produced[@]}" || return
    run 0 "$producer" status || return
    run 0 "$consumer" status || return
    run '0 10' "$consumer" restore || return
    run '0 10' "$producer" restore "${produced[@]}" || return

    if [[ ${ORNN_E2E_DESTRUCTIVE:-} != 1 ]]; then
        skip "removing $dep and rebuilding the consumer" 'set ORNN_E2E_DESTRUCTIVE=1'
        return
    fi
    while IFS= read -r line; do
        consumed+=("$line")
    done < <(package_names "$consumer_run")
    for name in ${consumed[@]+"${consumed[@]}"}; do
        if rpm -q "$name" >/dev/null 2>&1; then installed+=("$name"); fi
    done
    run 0 "$consumer" uninstall ${installed[@]+"${installed[@]}"} "$dep" || return
    run 0 "$consumer" build || return
    if grep -qx 'error: Failed build dependencies:' "$out" && rpm -q "$dep" >/dev/null 2>&1; then
        ok "the consumer build installed the removed $dep again"
    else
        not_ok "the consumer build did not install the removed $dep"
    fi
}

for (( round = 1; round <= rounds; round++ )); do
    round_failed=0 step=0 out=
    one_round
    (( round_failed )) || passed=$((passed + 1))
done
echo "# rounds $rounds, passed $passed, skipped $skipped"
(( passed == rounds ))
