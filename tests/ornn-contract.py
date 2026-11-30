#!/usr/bin/env python3
"""Structure checks for the ornn public contract (docs/ornn-contract.md).

Runs with the Python 3 standard library only:

    python3 -I tests/ornn-contract.py -v

Covers BR2.1 (exit-code table), BR3.1 (failure-message stage table) and
BR4.1 (the contract document is the single source of truth).
"""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
CONTRACT = ROOT / "docs" / "ornn-contract.md"

EXIT_HEADER = ("code", "name", "meaning", "commands")
STAGE_HEADER = ("stage", "codes", "when")
COMMANDS = {
    "build", "clean", "status", "install", "uninstall", "restore", "all",
}
EXPECTED_CODES = list(range(0, 13))
STABLE_NAMES = {0: "ok", 1: "internal", 2: "usage"}


def split_row(line):
    """Return the stripped cells of a Markdown table row."""
    cells = line.strip().strip("|").split("|")
    return tuple(cell.strip() for cell in cells)


def read_table(lines, header):
    """Return the body rows of the table whose header row equals header.

    Raises AssertionError when the table is missing, appears more than
    once, or has a row with the wrong number of cells.
    """
    starts = [i for i, line in enumerate(lines)
              if line.lstrip().startswith("|")
              and split_row(line) == header]
    if len(starts) != 1:
        raise AssertionError(
            "expected one table with header %r, found %d"
            % (header, len(starts)))
    rows = []
    for line in lines[starts[0] + 2:]:
        if not line.lstrip().startswith("|"):
            break
        row = split_row(line)
        if len(row) != len(header):
            raise AssertionError("malformed row: %r" % line)
        rows.append(row)
    return rows


def read_section(text, title):
    """Return the body of the H2 section named title."""
    match = re.search(r"^## " + re.escape(title) + r"\s*$(.*?)(?=^## |\Z)",
                      text, re.M | re.S)
    if match is None:
        raise AssertionError("missing section: ## " + title)
    return match.group(1)


class OrnnContractTest(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        # A missing contract is a failure, never a skip.
        cls.text = CONTRACT.read_text(encoding="utf-8")
        lines = cls.text.splitlines()
        cls.exit_rows = read_table(lines, EXIT_HEADER)
        cls.stage_rows = read_table(lines, STAGE_HEADER)

    def exit_codes(self):
        codes = []
        for row in self.exit_rows:
            self.assertRegex(row[0], r"^\d+$", "non-numeric code: %r" % (row,))
            codes.append(int(row[0]))
        return codes

    def test_every_code_appears_exactly_once(self):
        codes = self.exit_codes()
        self.assertEqual(sorted(codes), EXPECTED_CODES)
        self.assertEqual(len(codes), len(set(codes)))

    def test_existing_codes_keep_their_names(self):
        names = {int(row[0]): row[1] for row in self.exit_rows}
        for code, name in STABLE_NAMES.items():
            self.assertEqual(names.get(code), name, "code %d" % code)

    def test_names_are_unique(self):
        names = [row[1] for row in self.exit_rows]
        self.assertTrue(all(names), "empty name in exit-code table")
        self.assertEqual(len(names), len(set(names)))

    def test_commands_are_known(self):
        for row in self.exit_rows:
            commands = [c.strip() for c in row[3].split(",")]
            self.assertTrue(commands and all(commands),
                            "empty commands for code %s" % row[0])
            unknown = set(commands) - COMMANDS
            self.assertFalse(unknown,
                             "code %s: unknown commands %r"
                             % (row[0], sorted(unknown)))

    def test_every_stage_maps_to_a_defined_code(self):
        defined = set(self.exit_codes())
        self.assertTrue(self.stage_rows, "stage table is empty")
        stages = [row[0] for row in self.stage_rows]
        self.assertEqual(len(stages), len(set(stages)))
        for stage, codes, _ in self.stage_rows:
            values = [c.strip() for c in codes.split(",")]
            for value in values:
                self.assertRegex(value, r"^\d+$",
                                 "stage %s: bad code %r" % (stage, value))
                self.assertIn(int(value), defined,
                              "stage %s: undefined code %s" % (stage, value))
            self.assertNotIn(0, [int(v) for v in values],
                             "stage %s maps to success" % stage)

    def test_account_rule_names_the_required_identity(self):
        section = read_section(self.text, "Account rule")
        for needle in ("tizen", "id -un", "su - tizen"):
            self.assertIn(needle, section)


if __name__ == "__main__":
    unittest.main()
