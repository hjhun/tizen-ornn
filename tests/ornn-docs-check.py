#!/usr/bin/env python3
"""Check the ornn guidance documents against the ornn contract.

The checks cover the U4 rules: the tizen account (BR1.1-BR1.4), the gbs/OBS
limit (BR2.1), the Hermes report and exit-code judgement (BR3.1, BR3.2) and
the local-first build help (BR4.1). They read the repository's documents and
the host-runnable "ornn build --help" only; no VM or network is used.
"""
import re
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SKILLS = ROOT / "guest/dev-setup/skills"
ORNN_SKILL = SKILLS / "ornn/SKILL.md"
DEV_SKILL = SKILLS / "tizen-ornn-development/SKILL.md"
GUEST_REF = SKILLS / "tizen-ornn-development/references/guest-development.md"
HOST_REF = SKILLS / "tizen-ornn-development/references/host-deployment.md"
CONTRACT = ROOT / "docs/ornn-contract.md"
DEV_SETUP_README = ROOT / "guest/dev-setup/README.md"
SETUP_SKILLS = ROOT / "guest/dev-setup/bin/setup-skills"

# Every guidance document a person or Hermes reads for ornn work.
TARGETS = [
    ORNN_SKILL, DEV_SKILL, GUEST_REF, HOST_REF,
    ROOT / "docs/development.md", ROOT / "docs/running.md",
    ROOT / "docs/user-guide.md", ROOT / "docs/user-guide_en.md",
    ROOT / "docs/ai-tools.md", ROOT / "README.md", DEV_SETUP_README,
]

LOCAL_FIRST = ("Each missing BuildRequires comes first from the last successful "
               "local build of another project, then from the configured "
               "repositories.")

# The ReportChecklist labels (BR3.1), fixed English in the ornn skill.
REPORT_ITEMS = [
    "Command run",
    "Exit code",
    "%check tests and skips",
    "ornn status --porcelain output",
    "Not verified by gbs/OBS",
]

GBS_LIMIT = {
    ORNN_SKILL: "A successful ornn build does not guarantee that gbs or OBS builds succeed.",
    ROOT / "docs/development.md": "ornn 빌드 성공이 gbs나 OBS 빌드 성공을 보장하지 않습니다.",
}

# Each remaining "owner" line, keyed by file and a fragment of that line, with
# the reason it stays. A new owner mention must be justified here (BR1.3).
OWNER_ALLOWED = [
    ("docs/development.md", "`owner`(UID 5001)의 사용자 세션을 시작합니다",
     "boot services: the platform user session belongs to owner"),
    ("docs/development.md", "# owner(UID 5001)의 사용자 세션 확인",
     "systemctl --user inspects owner's own session"),
    ("docs/development.md", "su - owner",
     "the session check above needs owner; ornn/RPM blocks are checked separately"),
    ("docs/development.md", "`owner`(UID 5001)는 Tizen 플랫폼 사용자 세션의 계정이며",
     "explains why owner is not the development account"),
    ("docs/development.md", "`owner`로 실행해야 할 때는 홈의 SMACK 라벨",
     "app checks that must run as owner keep the home label"),
    ("docs/running.md", "after `su - owner`", "console exit behaviour"),
    ("docs/running.md", "`su - owner` selects the platform owner's",
     "SMACK label description; the line points development to tizen"),
    ("docs/running.md", "Owner uses `~/workspace/.ai-home/.local/bin`",
     "AI shell tool location"),
    ("docs/running.md", "Projects opened in the AI shell live under `/home/owner/workspace`",
     "the AI shell runs as owner"),
    ("docs/ai-tools.md", "cd /home/owner/workspace/my-project",
     "AI shell example; the shell runs as owner"),
    ("docs/ai-tools.md", "guest tizen, owner and root accounts",
     "browser port reaches every guest account"),
    ("docs/ai-tools.md", "in the owner's `~/.tizen-ornn-tools`",
     "AI shell executable location"),
    ("docs/ai-tools.md", "The shell runs as the Tizen `owner` user",
     "AI shell account, with the reason on the same line"),
    ("docs/ai-tools.md", "copies the owner workspace", "image update of the AI home"),
    ("docs/ai-tools.md", "as the SMACK-labeled owner", "verification record of the AI shell"),
    ("README.md", "(`tizen-ai-shell`, which runs as `owner`)",
     "host install target is the owner AI shell"),
    ("README.md", "`su - owner` for platform-user checks", "console exit behaviour"),
    ("README.md", "including owner projects and the AI tool home",
     "image update migrates /home"),
    ("guest/dev-setup/skills/tizen-ornn-development/references/host-deployment.md",
     "other images can use `owner`", "SDB session user varies by image"),
    ("guest/dev-setup/skills/tizen-ornn-development/references/guest-development.md",
     "- `owner` or another user: the session cannot become `tizen`",
     "tells Hermes to use the Ornn console from an owner session"),
    ("guest/dev-setup/skills/ornn/SKILL.md",
     "From `owner` or another account, which cannot become `tizen`",
     "tells Hermes how to leave an owner session"),
]

OWNER = re.compile(r"(?<![A-Za-z])owner(?![A-Za-z])", re.IGNORECASE)
# Code blocks that run ornn or build RPMs must use the tizen account.
RPM_BLOCK = re.compile(r"\bornn\b|tizen-build|rpmbuild|zypper")


def read(path):
    return path.read_text(encoding="utf-8")


def rel(path):
    return path.relative_to(ROOT).as_posix()


def code_blocks(text):
    return re.findall(r"^```[^\n]*\n(.*?)^```", text, re.MULTILINE | re.DOTALL)


def code_table(text):
    """Return {code: name} from "| code | name |" table rows."""
    return {int(code): name for code, name in
            re.findall(r"^\|\s*(\d+)\s*\|\s*([a-z][a-z-]*)\s*\|", text, re.MULTILINE)}


def section(text, heading):
    start = text.index(heading + "\n")
    end = text.find("\n## ", start + len(heading))
    return text[start:] if end < 0 else text[start:end]


def normalized(text):
    return " ".join(text.split())


class AccountTest(unittest.TestCase):
    def test_ornn_skill_opens_with_the_tizen_account(self):
        # BR1.1: the first paragraph after the title names tizen and id -un.
        body = read(ORNN_SKILL).split("\n# ", 1)[1].split("\n", 1)[1]
        first = body.strip().split("\n\n", 1)[0]
        self.assertIn("`tizen`", first)
        self.assertIn("id -un", first)

    def test_no_document_says_guest_developer(self):
        # BR1.1, BR1.3: "guest developer" meant tizen in some files, owner in others.
        for path in TARGETS:
            with self.subTest(path=rel(path)):
                self.assertNotIn("guest developer", read(path).lower())

    def test_every_owner_line_is_allowlisted(self):
        # BR1.3: an owner mention stays only with a recorded reason.
        unexpected = []
        for path in TARGETS:
            fragments = [f for p, f, _ in OWNER_ALLOWED if p == rel(path)]
            for number, line in enumerate(read(path).splitlines(), 1):
                if OWNER.search(line) and not any(f in line for f in fragments):
                    unexpected.append(f"{rel(path)}:{number}: {line.strip()}")
        self.assertEqual([], unexpected)

    def test_every_allowlist_entry_still_matches(self):
        # A stale entry would silently widen the allowlist.
        for path, fragment, _ in OWNER_ALLOWED:
            with self.subTest(path=path, fragment=fragment):
                self.assertIn(fragment, read(ROOT / path))

    def test_ornn_and_rpm_code_blocks_use_tizen(self):
        # BR1.3: no RPM or ornn example switches to owner or its workspace.
        checked = 0
        for path in TARGETS:
            for block in code_blocks(read(path)):
                if not RPM_BLOCK.search(block):
                    continue
                checked += 1
                with self.subTest(path=rel(path), block=block.splitlines()[0]):
                    self.assertNotIn("su - owner", block)
                    self.assertNotIn("/home/owner", block)
        self.assertGreater(checked, 0)

    def test_host_skill_describes_current_behaviour(self):
        # BR1.2: no past behaviour and one SDB session account description.
        for path in (GUEST_REF, HOST_REF):
            text = read(path)
            with self.subTest(path=rel(path)):
                self.assertNotIn("still exits 0", text)
                self.assertNotIn("Released 2.2.1", text)
                self.assertNotIn("normally as `owner`", text)
                self.assertIn("probe", text)
        guest = read(GUEST_REF)
        for user in ("root", "tizen", "owner"):
            with self.subTest(session=user):
                self.assertRegex(guest, rf"(?m)^- `{user}`")

    def test_dev_setup_readme_lists_the_linked_skills(self):
        # BR1.4: the README list equals the names setup-skills links.
        match = re.search(r"for name in ([^;]+); do", read(SETUP_SKILLS))
        self.assertIsNotNone(match)
        linked = set(match.group(1).split())
        listed = set(re.findall(r"(?m)^- `([a-z-]+)`$", read(DEV_SETUP_README)))
        self.assertEqual(linked, listed)


class LimitAndReportTest(unittest.TestCase):
    def test_gbs_limit_is_stated(self):
        # BR2.1: ornn success is not gbs or OBS success.
        for path, sentence in GBS_LIMIT.items():
            with self.subTest(path=rel(path)):
                self.assertIn(sentence, read(path))

    def test_report_names_every_checklist_item(self):
        # BR3.1: the five report labels, written exactly.
        report = section(read(ORNN_SKILL), "## Report")
        for item in REPORT_ITEMS:
            with self.subTest(item=item):
                self.assertIn(f"- **{item}**:", report)

    def test_exit_code_summary_matches_the_contract(self):
        # BR3.2: the skill's codes 0-12 and names equal the contract table.
        contract = code_table(section(read(CONTRACT), "## Exit codes"))
        skill = code_table(section(read(ORNN_SKILL), "## Judge the result by the exit code"))
        self.assertEqual(list(range(13)), sorted(contract))
        self.assertEqual(contract, skill)

    def test_host_skill_points_to_the_contract(self):
        # BR3.2: the host skill judges by exit code and names the contract.
        for path in (DEV_SKILL, GUEST_REF):
            with self.subTest(path=rel(path)):
                text = read(path)
                self.assertIn("docs/ornn-contract.md", text)
                self.assertIn("exit code", text)


class BuildHelpTest(unittest.TestCase):
    def test_build_help_states_local_first(self):
        # BR4.1: help, contract and skill carry the same local-first sentence.
        result = subprocess.run(["bash", str(ROOT / "guest/ornn"), "build", "--help"],
                                capture_output=True, text=True, timeout=30)
        self.assertEqual(0, result.returncode, result.stderr)
        for name, text in (("build --help", result.stdout),
                           ("contract", read(CONTRACT)),
                           ("ornn skill", read(ORNN_SKILL))):
            with self.subTest(source=name):
                self.assertIn(LOCAL_FIRST, normalized(text))


if __name__ == "__main__":
    unittest.main()
