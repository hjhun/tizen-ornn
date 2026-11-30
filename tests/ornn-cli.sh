#!/usr/bin/env bash
# Host checks for guest/ornn. Fake id, su, rpm, rpmspec, rpmbuild, zypper and
# a fake Python rpm module go first on PATH, so no VM is needed:
#
#     bash tests/ornn-cli.sh
#
# Real rpmbuild and zypper behaviour is covered by tests/ornn-build.sh in a VM.
set -euo pipefail
repo=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd -P)
ornn_bin=$repo/guest/ornn
if (( EUID == 0 )); then
    echo 'Run as a regular user so that ornn reaches root through the fake su.' >&2
    exit 1
fi
fixture=$(mktemp -d "${TMPDIR:-/tmp}/ornn-cli.XXXXXXXX")
fixture=$(cd "$fixture" && pwd -P)
trap 'rm -rf -- "$fixture"' EXIT
bin=$fixture/bin
mkdir -p "$bin" "$fixture/home" "$fixture/py"
export PATH=$bin:$PATH HOME=$fixture/home PYTHONPATH=$fixture/py
export XDG_DATA_HOME=$fixture/state ORNN_BUILD_ROOT=$fixture/build
export FAKE_RPM_DB=$fixture/rpmdb FAKE_SERVER=$fixture/server
unset ORNN_EXPORT_DIR FAKE_USER FAKE_RPMBUILD FAKE_DEPS FAKE_INSTALL_EXIT \
    FAKE_DOWNLOAD_EXIT FAKE_BP FAKE_NEEDS FAKE_NEEDS_STAY FAKE_PACKAGE \
    FAKE_VERSION FAKE_DIGEST
export FAKE_ZYPPER_LOG=$fixture/zypper.log

cat > "$bin/id" <<'FAKE'
#!/bin/bash
if [[ ${1:-} == -un ]]; then echo "${FAKE_USER:-tizen}"; else exec /usr/bin/id "$@"; fi
FAKE

# su - root -c CMD -- ARG0 ARGS...: run CMD as the caller and keep PATH.
cat > "$bin/su" <<'FAKE'
#!/bin/bash
while (( $# )) && [[ $1 != -c ]]; do shift; done
command=$2
shift 2
[[ ${1:-} != -- ]] || shift
args=()
for arg do
    [[ $arg != /usr/bin/zypper ]] || arg=zypper
    args+=("$arg")
done
exec bash -c "$command" "${args[@]}"
FAKE

# The database and each package file hold "NAME ARCH SIGMD5" lines.
cat > "$bin/rpm" <<'FAKE'
#!/bin/bash
format() {
    local f=$1
    f=${f//'%{NAME}'/$2}
    f=${f//'%{ARCH}'/$3}
    f=${f//'%{SIGMD5}'/$4}
    printf '%b' "$f"
}
lookup() {
    awk -v want="$1" '$1 == want || ($1 "." $2) == want { print; found = 1; exit }
        END { exit !found }' "$FAKE_RPM_DB"
}
mode= fmt='%{NAME}\n'
names=()
while (( $# )); do
    case $1 in
        -q|-qp|-e) mode=$1 ;;
        --qf) fmt=$2; shift ;;
        --) ;;
        *) names+=("$1") ;;
    esac
    shift
done
status=0
case $mode in
    -q)
        for name in "${names[@]}"; do
            if line=$(lookup "$name"); then
                format "$fmt" $line
            else
                echo "package $name is not installed"
                status=1
            fi
        done ;;
    -qp)
        for file in "${names[@]}"; do format "$fmt" $(cat "$file"); done ;;
    -e)
        for name in "${names[@]}"; do
            lookup "$name" >/dev/null || { echo "error: package $name is not installed" >&2; exit 1; }
        done
        for name in "${names[@]}"; do
            awk -v want="$name" '!($1 == want || ($1 "." $2) == want)' \
                "$FAKE_RPM_DB" > "$FAKE_RPM_DB.new"
            mv "$FAKE_RPM_DB.new" "$FAKE_RPM_DB"
        done ;;
esac
exit "$status"
FAKE

# Every call is logged to FAKE_ZYPPER_LOG. Install items are files or names;
# a capability "NAME OP EVR" installs the server package NAME.
cat > "$bin/zypper" <<'FAKE'
#!/bin/bash
printf '%s\n' "$*" >> "$FAKE_ZYPPER_LOG"
cache= sub= after=false
items=()
while (( $# )); do
    if [[ $after == true ]]; then items+=("$1"); shift; continue; fi
    case $1 in
        --pkg-cache-dir) cache=$2; shift ;;
        --cache-dir|--reposd-dir|--repo|--plus-repo) shift ;;
        --) after=true ;;
        repos|refresh|download|install) [[ -n $sub ]] || sub=$1 ;;
    esac
    shift
done
upsert() {
    set -- $1
    awk -v n="$1" -v a="$2" '!($1 == n && $2 == a)' "$FAKE_RPM_DB" > "$FAKE_RPM_DB.new"
    echo "$1 $2 $3" >> "$FAKE_RPM_DB.new"
    mv "$FAKE_RPM_DB.new" "$FAKE_RPM_DB"
}
case $sub in
    repos)
        echo '<stream><repo-list><repo alias="fake" enabled="1"><url>http://repo.invalid/fake/</url></repo></repo-list></stream>' ;;
    download)
        missing=0
        for name in "${items[@]}"; do
            if line=$(awk -v want="$name" '($1 "." $2) == want { print; f = 1; exit }
                    END { exit !f }' "$FAKE_SERVER" 2>/dev/null); then
                mkdir -p "$cache/fake/x86_64"
                echo "$line" > "$cache/fake/x86_64/$name.rpm"
            else
                missing=1
            fi
        done
        [[ -z ${FAKE_DOWNLOAD_EXIT:-} ]] || exit "$FAKE_DOWNLOAD_EXIT"
        (( ! missing )) || exit 104 ;;
    install)
        [[ -z ${FAKE_INSTALL_EXIT:-} ]] || exit "$FAKE_INSTALL_EXIT"
        for item in "${items[@]}"; do
            if [[ -f $item ]]; then
                upsert "$(cat "$item")"
            elif line=$(awk -v want="${item%% *}" '$1 == want { print; f = 1; exit }
                    END { exit !f }' "$FAKE_SERVER" 2>/dev/null); then
                upsert "$line"
            fi
        done ;;
esac
FAKE

cat > "$bin/rpmspec" <<'FAKE'
#!/bin/bash
echo fake-devel
FAKE

# The BuildRequires check reports each FAKE_NEEDS line ("NAME[ OP EVR]") whose
# NAME is not in the fake database, or every line with FAKE_NEEDS_STAY=1.
# FAKE_DEPS=missing needs fake-devel; FAKE_BP=fail fails the check for another
# reason. FAKE_RPMBUILD=build or check fails that rpmbuild section. The built
# RPM is FAKE_PACKAGE (ornn-fixture) at FAKE_VERSION (1) with FAKE_DIGEST.
cat > "$bin/rpmbuild" <<'FAKE'
#!/bin/bash
topdir=
for arg do
    case $arg in _topdir\ *) topdir=${arg#_topdir } ;; esac
done
case " $* " in
    *" --nobuild "*)
        if [[ ${FAKE_BP:-} == fail ]]; then
            echo 'error: Bad source: /fake/missing.tar.gz: No such file or directory'
            exit 1
        fi
        needs=${FAKE_NEEDS:-}
        [[ ${FAKE_DEPS:-} != missing ]] || needs=fake-devel
        unmet=()
        while IFS= read -r need; do
            [[ -n $need ]] || continue
            if [[ -n ${FAKE_NEEDS_STAY:-} ]] ||
               ! awk -v n="${need%% *}" '$1 == n { f = 1 } END { exit !f }' "$FAKE_RPM_DB"; then
                unmet+=("$need")
            fi
        done <<< "$needs"
        (( ${#unmet[@]} )) || exit 0
        echo 'error: Failed build dependencies:'
        printf '\t%s is needed by ornn-fixture-1-1.x86_64\n' "${unmet[@]}"
        exit 1 ;;
esac
echo 'Executing(%prep): /bin/sh -e /var/tmp/rpm-tmp.1'
echo 'Executing(%build): /bin/sh -e /var/tmp/rpm-tmp.2'
if [[ ${FAKE_RPMBUILD:-} == build ]]; then
    echo 'error: Bad exit status from /var/tmp/rpm-tmp.2 (%build)'
    exit 1
fi
echo 'Executing(%install): /bin/sh -e /var/tmp/rpm-tmp.3'
echo 'Executing(%check): /bin/sh -e /var/tmp/rpm-tmp.4'
if [[ ${FAKE_RPMBUILD:-} == check ]]; then
    echo 'error: Bad exit status from /var/tmp/rpm-tmp.4 (%check)'
    exit 1
fi
mkdir -p "$topdir/RPMS/x86_64"
package=${FAKE_PACKAGE:-ornn-fixture}
echo "$package x86_64 ${FAKE_DIGEST:-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa} ${FAKE_VERSION:-1}" \
    > "$topdir/RPMS/x86_64/$package-1-1.x86_64.rpm"
FAKE
chmod +x "$bin"/*

cat > "$fixture/py/rpm.py" <<'FAKE'
"""Fake rpm module for ornn-packages.py: installed headers from FAKE_RPM_DB.

Package files hold "NAME ARCH SIGMD5 VERSION"; each provides NAME = VERSION.
"""
import os

RPMTAG_PROVIDENAME = "provides"
RPMTAG_REQUIRENAME = "requires"
RPMTAG_FILENAMES = "filenames"
RPMSENSE_LESS, RPMSENSE_GREATER, RPMSENSE_EQUAL = 2, 4, 8


class error(Exception):
    pass


class ds:
    def __init__(self, entry, tag=None):
        self.name = entry[0]
        self.flags = entry[1] if len(entry) > 1 else 0
        self.evr = entry[2] if len(entry) > 2 else ""

    def N(self):
        return self.name

    def Compare(self, other):
        if self.name != other.name:
            return False
        if not self.flags or not other.flags:
            return True
        have = [int(p) for p in other.evr.split(".")]
        want = [int(p) for p in self.evr.split(".")]
        return bool((have < want and self.flags & RPMSENSE_LESS)
                    or (have == want and self.flags & RPMSENSE_EQUAL)
                    or (have > want and self.flags & RPMSENSE_GREATER))


class Header(dict):
    def dsFromHeader(self, tag):
        if tag == RPMTAG_PROVIDENAME:
            return [ds((self["name"], RPMSENSE_EQUAL, self["version"]))]
        return []


class TransactionSet:
    def dbMatch(self, tag, name):
        rows = []
        with open(os.environ["FAKE_RPM_DB"]) as database:
            for line in database:
                n, arch, digest = line.split()
                if n == name:
                    rows.append({"name": n, "arch": arch,
                                 "sigmd5": bytes.fromhex(digest)})
        return rows

    def hdrFromFdno(self, package):
        fields = package.read().decode().split()
        if len(fields) != 4:
            raise error("error reading package header")
        name, arch, digest, version = fields
        return Header(name=name, arch=arch, sigmd5=bytes.fromhex(digest),
                      version=version, filenames=[])
FAKE

digest_a=11111111111111111111111111111111
digest_b=22222222222222222222222222222222
digest_s=33333333333333333333333333333333
reset_db() {
    printf 'filesystem x86_64 %s\n' 44444444444444444444444444444444 > "$FAKE_RPM_DB"
    : > "$FAKE_SERVER"
}
reset_db

checkout() {
    mkdir -p "$fixture/$1/repo/packaging"
    touch "$fixture/$1/repo/packaging/fixture.spec"
    printf '%s\n' "$fixture/$1/repo"
}
hash_of() { printf '%s\n' "$1" | sha256sum | cut -d' ' -f1; }
state_of() { printf '%s/ornn/projects/%s\n' "$XDG_DATA_HOME" "$(hash_of "$1")"; }
a=$(checkout a)
b=$(checkout b)
c=$(checkout c)

passed=0
failed=0
code=0
# ornn tees its build output asynchronously. Reading through a pipe makes the
# capture end only after every writer, including tee, has closed it.
ornn() {
    set +e
    "$ornn_bin" "$@" < /dev/null 2>&1 | cat > "$fixture/out"
    code=${PIPESTATUS[0]}
    set -e
}
report() {
    if [[ $1 == ok ]]; then
        passed=$((passed + 1))
        echo "ok - $2"
    else
        failed=$((failed + 1))
        echo "not ok - $2"
        sed 's/^/#   /' "$fixture/out"
    fi
}
# expect CODE DESCRIPTION [LAST_LINE]: check the exit code and optionally
# the exact final output line.
expect() {
    local last
    last=$(tail -n 1 "$fixture/out")
    if [[ $code == "$1" && ( $# -lt 3 || $last == "$3" ) ]]; then
        report ok "$2"
    else
        echo "#   exit $code, expected $1"
        report fail "$2"
    fi
}
check() {
    local what=$1
    shift
    if "$@"; then report ok "$what"; else report fail "$what"; fi
}
output_has() { grep -Fq -- "$1" "$fixture/out"; }
last_line_matches() { tail -n 1 "$fixture/out" | grep -Eq -- "$1"; }

# Bash 3.2 compatibility: the Tizen guest runs GNU bash 3.2.57, so the scripts
# that run there must not use bash 4 or later syntax. Comments are ignored.
bash4_patterns=(
    '(declare|local|typeset)[[:space:]]+(-[[:alnum:]]+[[:space:]]+)*-[[:alnum:]]*[AgnlLu]'
    '(^|[^[:alnum:]_])(mapfile|readarray)([^[:alnum:]_]|$)'
    '\$\{[[:alpha:]_][[:alnum:]_]*(\[[^]]*\])?(\^|,)'
    '\$\{[[:alpha:]_][[:alnum:]_]*(\[[^]]*\])?@[[:alpha:]]\}'
    '\|&'
    '(^|[^[:alnum:]_])coproc([^[:alnum:]_]|$)'
    'wait[[:space:]]+-n'
    '(^|[^$[:alnum:]_])\{[[:alpha:]_][[:alnum:]_]*\}[<>]'
    '(\[\[|\[|test)[[:space:]]+-[vR][[:space:]]'
    '\[-[0-9]+\]'
    ';;?&'
    '&>>'
    'globstar|lastpipe|inherit_errexit|BASHPID|EPOCHSECONDS|EPOCHREALTIME|SRANDOM'
)
# bash4_lines FILE: print the numbered lines of FILE that use bash 4 syntax.
bash4_lines() {
    local pattern
    for pattern in "${bash4_patterns[@]}"; do
        sed -e 's/^[[:space:]]*#.*//' -e 's/[[:space:]]#.*//' -- "$1" |
            grep -nE -- "$pattern" || true
    done
}
no_bash4_syntax() {
    local found
    found=$(bash4_lines "$1")
    [[ -z $found ]] || { printf '#   %s\n' "$found"; return 1; }
}
for script in guest/ornn tests/ornn-e2e.sh tests/ornn-build.sh; do
    check "$script uses no bash 4 syntax" no_bash4_syntax "$repo/$script"
done
# Each listed construct is found, and bash 3.2 syntax is left alone.
bash4_samples() {
    local sample missed=0
    while IFS= read -r sample; do
        printf '%s\n' "$sample" > "$fixture/bash4-sample"
        if [[ -z $(bash4_lines "$fixture/bash4-sample") ]]; then
            echo "#   missed: $sample"
            missed=1
        fi
    done <<'SAMPLES'
declare -A reason=()
local -n ref=value
declare -g name
mapfile -t lines < file
readarray lines < file
echo "${name,,}"
echo "${name^^}"
echo "${name@Q}"
command |& cat
coproc worker
wait -n
exec {fd}> file
[[ -v name ]]
echo "${list[-1]}"
    a) echo a ;;&
    a) echo a ;&
shopt -s globstar
echo "$BASHPID"
echo hi &>> log
SAMPLES
    printf '%s\n' '# declare -A reason=()' 'local -a list=() skipped=()' \
        'echo "${name:-x}" "${#list[@]}" "${name: -1}" "${list[@]/#/x}"' \
        "printf '%s\\n' \"\${list[@]}\" 2>&1 >&2 &&" 'case $x in a) echo a ;; esac' \
        'echo done # mapfile in a comment' 'exec 9<&-' > "$fixture/bash4-sample"
    if [[ -n $(bash4_lines "$fixture/bash4-sample") ]]; then
        bash4_lines "$fixture/bash4-sample" | sed 's/^/#   flagged: /'
        missed=1
    fi
    return "$missed"
}
check 'the bash 4 syntax check finds each construct and nothing else' bash4_samples
# Parse the guest scripts with a real bash 3.2 when the host has one
# (ORNN_BASH32, or bash-3.2 / bash3.2 / bash3 on PATH).
bash32=${ORNN_BASH32:-}
if [[ -z $bash32 ]]; then
    bash32=$(command -v bash-3.2 || command -v bash3.2 || command -v bash3 || true)
fi
if [[ -n $bash32 ]] &&
        [[ $("$bash32" -c 'echo "${BASH_VERSINFO[0]}"' 2>/dev/null) == 3 ]]; then
    for script in guest/ornn tests/ornn-e2e.sh tests/ornn-build.sh; do
        check "bash 3.2 parses $script" "$bash32" -n "$repo/$script"
    done
else
    echo 'ok - bash 3.2 parses the guest scripts # SKIP no bash 3.2 on the host; the static check above stands in'
fi

# Account rule (BR1.1, BR1.2): every command rejects other users before work.
cd "$a"
reject='ornn: account: must run as tizen (current: root). Use: su - tizen'
for command in build clean status 'install foo' 'uninstall foo' restore; do
    FAKE_USER=root ornn $command
    expect 3 "root is rejected by ornn $command" "$reject"
done
check 'a rejected command leaves no state or workspace' \
    test ! -e "$XDG_DATA_HOME" -a ! -e "$ORNN_BUILD_ROOT"
FAKE_USER=owner ornn status
expect 3 'owner is rejected' \
    'ornn: account: must run as tizen (current: owner). Use: su - tizen'
for command in '' build clean status install uninstall restore; do
    FAKE_USER=root ornn $command --help
    expect 0 "ornn ${command:+$command }--help works for root"
done
check 'build --help lists the exit codes' bash -c \
    "'$ornn_bin' build --help | grep -Fq '12 both workspace names'"
# BR4.1: the help states the local-first BuildRequires order of the contract.
check 'build --help says local builds come before the repositories' bash -c \
    "'$ornn_bin' build --help | tr -s ' \n' '  ' |
     grep -Fq 'comes first from the last successful local build of another project, then from the configured repositories.'"
FAKE_USER=root ornn status --bogus
expect 2 'a usage error is reported before the account check'
check 'the usage failure has the contract stage' last_line_matches '^ornn: usage: '

# --wait (BR4.2) and lock messages (BR4.1).
for value in abc -1 1.5; do
    ornn status --wait "$value"
    expect 2 "--wait $value is a usage error"
done
ornn status --wait
expect 2 '--wait without a value is a usage error'
state=$(state_of "$a")
mkdir -p "$state"
exec 3< "$state"
flock -x 3
ornn status --wait 0
expect 8 'status --wait 0 stops at once on a busy state lock'
check 'the lock failure names the lock' last_line_matches '^ornn: lock: state is busy '
ornn --wait=1 status
expect 8 '--wait before the command times out after one second'
check 'a lock wait is announced once' \
    test "$(grep -c '^ornn: waiting for state ' "$fixture/out")" = 1
exec 3<&-
exec 3< "$a"
flock -s 3
ornn clean --wait 0
expect 8 'clean --wait 0 keeps the old non-blocking behaviour with code 8'
exec 3<&-

# status exit codes (BR2.1) and --porcelain (BR7.1).
ornn status
expect 11 'status without a record exits 11' \
    'ornn: status: no recorded build for this project'
printf 'a.x86_64 %s\nb.x86_64 %s\n' "$digest_a" "$digest_b" > "$state/.last-build"
printf 'a x86_64 %s\nb x86_64 %s\n' "$digest_a" "$digest_b" >> "$FAKE_RPM_DB"
ornn status
expect 0 'status exits 0 when every package is local'
check 'the default status output keeps its header' \
    bash -c "head -n 1 '$fixture/out' | grep -q '^PACKAGE'"
ornn status --porcelain
expect 0 'status --porcelain exits 0 when every package is local'
check 'porcelain output has no header and four columns' \
    awk -F '\t' 'NF != 4 || $2 != "local" { exit 1 } END { exit NR != 2 }' "$fixture/out"
printf 'c.x86_64 %s\n' "$digest_s" >> "$state/.last-build"
ornn status --porcelain
expect 9 'status exits 9 when a package is missing' \
    'ornn: status: 1 package(s) are not local'
check 'the missing package is reported in porcelain form' \
    grep -qxF "$(printf 'c.x86_64\tmissing\t%s\t-' "$digest_s")" "$fixture/out"
printf 'c.x86_64 %s\n' "$digest_s" > "$state/.install-pending"
ornn status --porcelain
expect 7 'status exits 7 with an unfinished install' \
    'ornn: install: unfinished install; retry the build or run ornn restore'
check 'the unfinished install keeps its warning' output_has 'Unfinished install.'
rm -f -- "$state/.install-pending" "$state/.last-build"

# Workspaces (BR3.1, BR3.2) and build exit codes (BR2.2, BR2.4, BR6.3).
ornn build --no-install
expect 0 'build --no-install succeeds with the fake rpmbuild'
check 'the first checkout keeps the basename workspace' \
    cmp -s "$ORNN_BUILD_ROOT/repo/.ornn-build-dir" <(printf '%s\n' "$a")
cd "$b"
ornn build --no-install
expect 0 'a second checkout with the same name builds'
workspace_b=$ORNN_BUILD_ROOT/repo-$(hash_of "$b" | cut -c1-8)
check 'the second checkout uses <basename>-<hash8>' \
    cmp -s "$workspace_b/.ornn-build-dir" <(printf '%s\n' "$b")
cd "$c"
mkdir -p "$ORNN_BUILD_ROOT/repo-$(hash_of "$c" | cut -c1-8)"
echo /elsewhere > "$ORNN_BUILD_ROOT/repo-$(hash_of "$c" | cut -c1-8)/.ornn-build-dir"
ornn build --no-install
expect 12 'build exits 12 when both workspace names belong to others'
check 'the conflict names the workspace stage' last_line_matches '^ornn: workspace: both '
cd "$b"
ornn clean
expect 0 'clean of the second checkout succeeds'
check 'clean removes only the hashed workspace of that checkout' \
    test ! -e "$workspace_b" -a -e "$ORNN_BUILD_ROOT/repo/.ornn-build-dir"
cd "$a"
FAKE_RPMBUILD=build ornn build --no-install
expect 5 'an rpmbuild failure before %check exits 5'
check 'the build failure repeats the log path' \
    last_line_matches '^ornn: build: rpmbuild failed; log: .*/run\.[A-Za-z0-9]+/build\.log \(rpmbuild exit 1\)$'
log=$(tail -n 1 "$fixture/out" | sed -n 's/.*; log: \(.*build\.log\).*/\1/p')
check 'the repeated build.log path exists' test -s "$log"
FAKE_RPMBUILD=check ornn build --no-install
expect 6 'a %check failure exits 6'
check 'the %check failure names the check stage' \
    last_line_matches '^ornn: check: %check failed; log: .*build\.log \(rpmbuild exit 1\)$'
FAKE_DEPS=missing FAKE_INSTALL_EXIT=104 ornn build --no-install
expect 4 'a BuildRequires install failure exits 4'
check 'the dependency failure keeps the zypper code' \
    last_line_matches '^ornn: dependency: cannot install the BuildRequires; log: .*\(zypper exit 104\)$'
check 'the failed BuildRequires are listed with the zypper code' \
    output_has '  fake-devel: zypper exit 104'

# BuildRequires resolution (U3 BR1.1-BR3.1).
drop_packages() {
    local name
    for name do
        awk -v n="$name" '$1 != n' "$FAKE_RPM_DB" > "$FAKE_RPM_DB.new"
        mv "$FAKE_RPM_DB.new" "$FAKE_RPM_DB"
    done
}
FAKE_BP=fail ornn build --no-install
expect 5 'a BuildRequires check failure unrelated to dependencies exits 5'
check 'the check failure names the build stage' \
    last_line_matches '^ornn: build: rpmbuild could not prepare the spec; log: .*\(rpmbuild exit 1\)$'
printf 'have-devel x86_64 %s\n' "$digest_a" >> "$FAKE_RPM_DB"
printf 'fake-devel x86_64 %s\nsrv-devel x86_64 %s\n' "$digest_s" "$digest_s" > "$FAKE_SERVER"
: > "$FAKE_ZYPPER_LOG"
FAKE_NEEDS=$'fake-devel\nhave-devel' ornn build --no-install
expect 0 'a build installs a missing BuildRequires from the repositories'
check 'only the unmet requirement reaches zypper' \
    test "$(grep -c -- '--capability' "$FAKE_ZYPPER_LOG")" = 1 -a \
    "$(grep -- '--capability' "$FAKE_ZYPPER_LOG" | sed 's/.* -- //')" = fake-devel
p=$(checkout p)
q=$(checkout q)
cd "$p"
FAKE_PACKAGE=prod-devel FAKE_VERSION=2.1 FAKE_DIGEST=$digest_b ornn build --no-install
expect 0 'a producer builds prod-devel without installing it'
prod_rpm=$(grep -m 1 '/RPMS/x86_64/prod-devel-1-1.x86_64.rpm$' "$fixture/out")
cd "$a"
: > "$FAKE_ZYPPER_LOG"
FAKE_NEEDS=$'prod-devel >= 2\nsrv-devel' ornn build --no-install
expect 0 'a consumer build resolves local and repository BuildRequires'
check 'the local build used is reported' \
    output_has "ornn: using local build $prod_rpm for prod-devel >= 2"
check 'the local RPM is installed by file without --capability' \
    bash -c "grep -n -F -- '$prod_rpm' '$FAKE_ZYPPER_LOG' | grep -v -e --capability | grep -q '^1:'"
check 'the repository requirement uses a separate --capability call' \
    bash -c "sed -n 2p '$FAKE_ZYPPER_LOG' | grep -- '--capability' | grep -q -- '-- srv-devel$'"
check 'the local RPM is in the fake database' \
    grep -qx "prod-devel x86_64 $digest_b" "$FAKE_RPM_DB"
drop_packages prod-devel
printf 'prod-devel x86_64 %s\n' "$digest_s" >> "$FAKE_SERVER"
: > "$FAKE_ZYPPER_LOG"
FAKE_NEEDS='prod-devel >= 3' ornn build --no-install
expect 0 'a local build below the required version is not used'
check 'the newer requirement goes to the repositories' \
    bash -c "! grep -qF -- '$prod_rpm' '$FAKE_ZYPPER_LOG' && grep -qF -- '--capability -- prod-devel >= 3' '$FAKE_ZYPPER_LOG'"
drop_packages prod-devel
cd "$q"
FAKE_PACKAGE=prod-devel FAKE_VERSION=2.1 FAKE_DIGEST=$digest_a ornn build --no-install
cd "$a"
FAKE_NEEDS='prod-devel' ornn build --no-install
expect 4 'two local builds of one BuildRequires exit 4'
check 'the conflict names the requirement and both RPMs' \
    last_line_matches "^ornn: dependency: multiple local builds provide prod-devel: .*/run\.[A-Za-z0-9]+/RPMS/x86_64/prod-devel-1-1\.x86_64\.rpm .*/prod-devel-1-1\.x86_64\.rpm; run ornn clean in the obsolete checkout; log: "
(cd "$q" && ornn clean)
FAKE_NEEDS=$'fake-devel\nprod-devel' FAKE_NEEDS_STAY=1 ornn build --no-install
expect 4 'a requirement still unmet after installation exits 4'
check 'the remaining requirements are listed' \
    last_line_matches '^ornn: dependency: BuildRequires still unmet after installation: fake-devel, prod-devel; log: '
check 'each remaining requirement has a reason' \
    bash -c "grep -qx '  fake-devel: no local build or repository package satisfies it' '$fixture/out' && grep -q '^  prod-devel: local build .*prod-devel-1-1.x86_64.rpm did not satisfy it$' '$fixture/out'"
drop_packages prod-devel
FAKE_NEEDS=prod-devel FAKE_INSTALL_EXIT=7 ornn build --no-install
expect 4 'a failed local BuildRequires install exits 4'
check 'the local install failure keeps the zypper code' \
    last_line_matches '^ornn: dependency: cannot install the local BuildRequires; log: .*\(zypper exit 7\)$'
(cd "$p" && ornn clean)
drop_packages prod-devel fake-devel srv-devel have-devel
: > "$FAKE_SERVER"
ornn build
expect 0 'a native build installs its packages'
check 'the built package is in the fake database' \
    grep -qx 'ornn-fixture x86_64 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa' "$FAKE_RPM_DB"
ornn status --porcelain
expect 0 'status is 0 after the installing build'
printf 'ghost.x86_64 %s\n' "$digest_s" > "$state/.install-pending"
ornn build
expect 7 'an unfinished install from an earlier build exits 7 after a good build'
check 'the unfinished install names the remedy' \
    last_line_matches '^ornn: install: unfinished install from an earlier build; run ornn restore; log: '
rm -f -- "$state/.install-pending"
FAKE_INSTALL_EXIT=8 ornn build
expect 7 'a failed result install exits 7'
check 'the install failure keeps the zypper code' \
    last_line_matches '^ornn: install: cannot install the packages; log: .*\(zypper exit 8\)$'

# uninstall updates every project install list (BR6.1).
state_b=$(state_of "$b")
mkdir -p "$state_b"
printf 'ornn-fixture.x86_64 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\na.x86_64 %s\n' \
    "$digest_a" > "$state/.installed-rpms"
printf 'ornn-fixture.x86_64 aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n' > "$state_b/.installed-rpms"
ornn uninstall ornn-fixture
expect 0 'uninstall succeeds'
check 'uninstall drops the package from this project list' \
    test "$(cat "$state/.installed-rpms")" = "a.x86_64 $digest_a"
check 'an install list left empty is removed' test ! -e "$state_b/.installed-rpms"
ornn uninstall ornn-fixture
expect 7 'uninstall of a missing package exits 7'
check 'the removal failure keeps the rpm code' \
    last_line_matches '^ornn: install: cannot remove the packages \(rpm exit 1\)$'

# install by name (BR6.4) without local builds.
ORNN_BUILD_ROOT=$fixture/no-builds ornn install ghost
expect 7 'a name zypper did not install exits 7' \
    'ornn: install: ghost is not installed after zypper'
printf 'srv-only x86_64 %s\n' "$digest_s" > "$FAKE_SERVER"
ORNN_BUILD_ROOT=$fixture/no-builds ornn install srv-only
expect 0 'a server package installs by name'

# restore (BR6.2): skip packages without a server RPM.
printf 'a.x86_64 %s\nb.x86_64 %s\n' "$digest_a" "$digest_b" > "$state/.installed-rpms"
printf 'a x86_64 %s\n' "$digest_s" > "$FAKE_SERVER"
ornn restore
expect 10 'restore skips a local-only package and exits 10'
check 'the skipped package is listed' output_has 'Skipped b.x86_64: no matching server RPM.'
check 'the server package replaced the local one' \
    grep -qx "a x86_64 $digest_s" "$FAKE_RPM_DB"
printf 'b x86_64 %s\n' "$digest_s" >> "$FAKE_SERVER"
ornn restore
expect 0 'restore exits 0 when every package has a server RPM'
FAKE_DOWNLOAD_EXIT=8 ornn restore
expect 4 'a download failure exits 4 even when packages were fetched'
: > "$FAKE_SERVER"
ornn restore
expect 4 'restore exits 4 when no server RPM matches' \
    'ornn: dependency: no matching server RPMs downloaded'
ornn restore not-installed
expect 7 'restore of a package that is not installed exits 7' \
    'ornn: install: package is not installed: not-installed'
rm -f -- "$state/.installed-rpms"
ornn restore
expect 11 'restore without an install list exits 11'

echo "# $passed passed, $failed failed"
(( ! failed ))
