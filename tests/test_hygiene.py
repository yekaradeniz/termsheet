"""The suite leaves nothing behind, however it is started.

These tests guard tests/helpers.py itself: every test file must go through it,
and its stale sweep must remove what a killed run left without touching
anything that is not this suite's.
"""
import glob
import os
import re
import tempfile
import time
import unittest

import helpers
from helpers import TermsheetTest

TESTS = os.path.dirname(os.path.abspath(__file__))
OWN_TEMP = re.compile(r"\b(mkdtemp|mkstemp|NamedTemporaryFile|TemporaryDirectory|TemporaryFile)\s*\(")
IMPORTS_HELPERS = re.compile(r"^\s*(from helpers import|import helpers)\b", re.M)


def violations(name, source):
    """Why this test file could leak a temp folder, as a list of reasons."""
    found = []
    if not IMPORTS_HELPERS.search(source):
        found.append("{} does not import helpers, so its temp folders are not cleaned".format(name))
    if OWN_TEMP.search(source):
        found.append("{} opens its own temp folder instead of using TermsheetTest.tmp".format(name))
    return found


class EveryTestFileGoesThroughHelpers(unittest.TestCase):
    def test_no_test_file_skips_helpers_or_opens_its_own_temp(self):
        problems = []
        for path in sorted(glob.glob(os.path.join(TESTS, "test_*.py"))):
            if os.path.basename(path) == "test_hygiene.py":
                continue  # this file names the forbidden calls in order to forbid them
            with open(path, encoding="utf-8") as handle:
                problems += violations(os.path.basename(path), handle.read())
        self.assertEqual(problems, [])

    def test_the_check_goes_red_on_a_file_that_breaks_the_rule(self):
        bad = "import unittest, tempfile\nd = tempfile.mkdtemp()\n"
        self.assertEqual(len(violations("test_bad.py", bad)), 2)
        self.assertEqual(violations("test_ok.py", "from helpers import TermsheetTest\n"), [])


class Cleanup(TermsheetTest):
    def test_each_test_folder_sits_under_the_one_root(self):
        self.assertTrue(os.path.basename(helpers.root()).startswith(helpers.PREFIX))
        self.assertEqual(os.path.dirname(self.tmp), helpers.root())

    def test_the_sweep_removes_a_stale_root_and_nothing_else(self):
        area = os.path.join(self.tmp, "fake-tmp")
        stale = os.path.join(area, helpers.PREFIX + "killed-run")
        fresh = os.path.join(area, helpers.PREFIX + "running-now")
        other = os.path.join(area, "someone-elses-folder")
        stale_file = os.path.join(area, helpers.PREFIX + "a-file")
        for folder in (stale, fresh, other):
            os.makedirs(folder)
        with open(stale_file, "w") as handle:
            handle.write("x")
        long_ago = time.time() - helpers.STALE_SECONDS - 60
        for path in (stale, other, stale_file):
            os.utime(path, (long_ago, long_ago))
        self.assertEqual(helpers.sweep_stale(folder=area), 1)
        self.assertEqual(sorted(os.listdir(area)),
                         sorted([os.path.basename(p) for p in (fresh, other, stale_file)]))

    def test_the_root_lives_in_the_system_temp_folder(self):
        self.assertEqual(os.path.realpath(os.path.dirname(helpers.root())),
                         os.path.realpath(tempfile.gettempdir()))


if __name__ == "__main__":
    unittest.main()
