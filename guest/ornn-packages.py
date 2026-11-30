"""Repository settings and local RPM selection for the guest ornn CLI."""
from collections import defaultdict
import configparser
import fcntl
import hashlib
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit


def repositories(src, dst):
    urls = []
    section = None
    for number, line in enumerate(src.read_text().splitlines(), 1):
        line = line.strip()
        if not line or line.startswith(('#', ';')):
            continue
        if line == '[repos]':
            section = line
            continue
        key, sep, url = line.partition('=')
        url = url.strip()
        if (section != '[repos]' or key.strip() != 'url' or not sep
                or urlsplit(url).scheme not in ('http', 'https') or not urlsplit(url).hostname
                or any(c.isspace() for c in url)):
            sys.exit(f'{src}:{number}: expected url = https://server/repository/')
        if url not in urls:
            urls.append(url)
    if not urls:
        sys.exit(f'{src}: [repos] needs at least one URL')

    def read_repos(directory):
        config = configparser.ConfigParser(interpolation=None, strict=False)
        config.read(sorted(directory.glob('*.repo')))
        return config

    system = read_repos(Path('/etc/zypp/repos.d'))
    snapshot = read_repos(Path('/usr/share/tizen-snapshot/repos.d'))
    # The image carries a countersigned copy of its pinned snapshot indexes.
    pinned = {system[a].get('baseurl', '').rstrip('/'): a
              for a in ('tizen-base', 'tizen-emulator') if a in system and a in snapshot}
    seed = dst.parents[1] / 'seed' / 'ornn.repo'
    with dst.open('w') as live, seed.open('w') as initial:
        for priority, url in enumerate(urls, 2):
            alias = pinned.get(url.rstrip('/'))
            seed_url = snapshot[alias]['baseurl'] if alias else url
            refresh = 0 if alias else 1
            alias = alias or 'ornn-' + hashlib.sha256(url.encode()).hexdigest()[:20]
            for out, source in ((live, url), (initial, seed_url)):
                print(f'[{alias}]\nbaseurl={source}\nenabled=1\nautorefresh={refresh}\n'
                      f'type=rpm-md\npriority={priority}\ngpgcheck=1\n', file=out)


def last_success(target):
    """Return the run named by target/.last-success, or None without one."""
    # Windows-backed 9P needs a move-aside step to replace a closed file.
    # Hold the same directory lock as the publisher while reading the pointer.
    fd = os.open(target, os.O_RDONLY | os.O_DIRECTORY)
    try:
        fcntl.flock(fd, fcntl.LOCK_SH)
        marker = target / '.last-success'
        if not marker.is_file():
            return None
        return marker.read_text().strip()
    finally:
        os.close(fd)


def read_build(database, target, run, arch):
    """Return (top, [(path, header)]) for the native RPMs of one build.

    Raises ValueError when the build record and its RPMs disagree.
    """
    if not re.fullmatch(r'run\.[a-zA-Z0-9]+', run):
        raise ValueError(f'invalid .last-success entry {run!r}')
    top = target / run
    built = {}
    for line in (top / 'built').read_text().splitlines():
        fields = line.split()
        if len(fields) != 2:
            raise ValueError(f'malformed line in {top / "built"}: {line!r}')
        built[fields[0]] = fields[1]
    found = []
    for path in sorted((top / 'RPMS').glob('*/*.rpm')):
        with path.open('rb') as package:
            header = database.hdrFromFdno(package)
        identity = f"{header['name']}.{header['arch']}"
        if identity not in built:
            continue
        if built.pop(identity) != header['sigmd5'].hex():
            raise ValueError(f'{path} differs from its completed build')
        if header['arch'] in (arch, 'noarch'):
            found.append((path, header))
    if built:
        raise ValueError(f'missing RPMs under {top}: {", ".join(sorted(built))}')
    return top, found


def local_builds(rpm, database, root, arch, exclude=None):
    """Yield (top, [(path, header)]) for each project's last successful build.

    Projects under exclude are left out. A damaged record of another project
    is skipped with a warning so it cannot block this command.
    """
    for target in sorted(Path(root).resolve().glob(f'*/{arch}')):
        if not target.is_dir() or target.is_symlink():
            continue
        if exclude is not None and target.parent == exclude:
            continue
        try:
            run = last_success(target)
            if run is None:
                continue
            yield read_build(database, target, run, arch)
        except (OSError, ValueError, rpm.error) as error:
            print(f'ornn: warning: skipping {target}: {error}', file=sys.stderr)


def packages(root, arch, scratch, wanted):
    import rpm
    database = rpm.TransactionSet()
    catalog = defaultdict(list)
    providers = defaultdict(list)
    local = Path(scratch) / 'local'
    local.mkdir()

    for top, found in local_builds(rpm, database, root, arch):
        for path, header in found:
            name = header['name']
            catalog[name].append((path, header))
            link = local / path.name
            if not link.exists():
                link.symlink_to(path)
            for capability in header.dsFromHeader(rpm.RPMTAG_PROVIDENAME):
                providers[capability.N()].append((capability, name, top))

    seen = set()
    while wanted:
        name = wanted.pop(0)
        if name in seen:
            continue
        seen.add(name)
        matches = catalog.get(name, [])
        if len(matches) > 1:
            # Exit code 4 is the ornn dependency failure (BR5.2).
            print(f'Multiple local builds provide {name}:', file=sys.stderr)
            for path, _ in matches:
                print(f'  {path}', file=sys.stderr)
            sys.exit(4)
        installed = list(database.dbMatch('name', name))
        if not matches:
            if not any(h['arch'] in (arch, 'noarch') for h in installed):
                print(name)
            continue
        path, header = matches[0]
        if not any(h['arch'] == header['arch'] and h['sigmd5'] == header['sigmd5']
                   for h in installed):
            print(path)
        # A version match alone can leave headers with an older local library.
        for requirement in header.dsFromHeader(rpm.RPMTAG_REQUIRENAME):
            candidates = [(n, top) for cap, n, top in providers[requirement.N()]
                          if requirement.Compare(cap)]
            same_build = {n for n, top in candidates if top == path.parents[2]}
            selected = same_build or {n for n, _ in candidates}
            if len(selected) == 1:
                wanted.extend(selected)


# rpmbuild writes versioned BuildRequires as "NAME OP EVR".
SENSE = {'<': ('LESS',), '<=': ('LESS', 'EQUAL'), '=': ('EQUAL',),
         '==': ('EQUAL',), '>=': ('GREATER', 'EQUAL'), '>': ('GREATER',)}


def requirement(rpm, text):
    """Return an rpm.ds for one capability, or None for a rich dependency."""
    match = re.fullmatch(r'([^\s()]+)(?:\s+(<|<=|==?|>=|>)\s+(\S+))?', text.strip())
    if not match:
        return None
    name, operator, evr = match.groups()
    if operator is None:
        return rpm.ds((name,), rpm.RPMTAG_REQUIRENAME)
    flags = 0
    for sense in SENSE[operator]:
        flags |= getattr(rpm, f'RPMSENSE_{sense}')
    return rpm.ds((name, flags, evr), rpm.RPMTAG_REQUIRENAME)


def satisfies(rpm, header, wanted):
    """True when the package provides wanted, or ships it as a file."""
    if wanted.N().startswith('/') and wanted.N() in header[rpm.RPMTAG_FILENAMES]:
        return True
    return any(wanted.Compare(capability)
               for capability in header.dsFromHeader(rpm.RPMTAG_PROVIDENAME))


def build_requires(root, arch, exclude, capabilities):
    """Print one tab-separated Resolution line per unmet BuildRequires.

    local CAP PATH         one local last successful build satisfies CAP; it is
                           preferred over the repositories (BR2.1). Packages of
                           the same build that PATH requires follow as further
                           local lines, as for ornn install.
    repository CAP         no local build satisfies CAP or its version (BR2.3).
    conflict CAP PATH...   several local builds satisfy CAP; exit 4 (BR2.2).
    """
    import rpm
    database = rpm.TransactionSet()
    builds = list(local_builds(rpm, database, root, arch, Path(exclude).resolve()))
    chosen = set()
    conflict = False

    def choose(capability, path, header, found):
        # Every requested capability gets its line; ornn installs a file once.
        print(f'local\t{capability}\t{path}')
        queue = [(path, header)]
        while queue:
            path, header = queue.pop(0)
            if path in chosen:
                continue
            chosen.add(path)
            # A version match alone can leave headers with an older local library.
            for needed in header.dsFromHeader(rpm.RPMTAG_REQUIRENAME):
                same_build = [(p, h) for p, h in found
                              if p != path and satisfies(rpm, h, needed)]
                if len(same_build) != 1:
                    continue
                p, h = same_build[0]
                if p in chosen or any(
                        i['arch'] == h['arch'] and i['sigmd5'] == h['sigmd5']
                        for i in database.dbMatch('name', h['name'])):
                    continue
                print(f'local\t{needed.N()}\t{p}')
                queue.append((p, h))

    for capability in capabilities:
        wanted = requirement(rpm, capability)
        matches = [] if wanted is None else [
            (path, header, found) for _, found in builds
            for path, header in found if satisfies(rpm, header, wanted)]
        if not matches:
            print(f'repository\t{capability}')
        elif len(matches) == 1:
            choose(capability, *matches[0])
        else:
            conflict = True
            paths = '\t'.join(str(path) for path, _, _ in matches)
            print(f'conflict\t{capability}\t{paths}')
    if conflict:
        # Exit code 4 is the ornn dependency failure.
        sys.exit(4)


if __name__ == '__main__':
    if sys.argv[1] == 'repositories':
        repositories(Path(sys.argv[2]), Path(sys.argv[3]))
    elif sys.argv[1] == 'packages':
        packages(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5:])
    elif sys.argv[1] == 'buildrequires':
        build_requires(sys.argv[2], sys.argv[3], sys.argv[4], sys.argv[5:])
    else:
        sys.exit('Unknown Ornn helper command')
