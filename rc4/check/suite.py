"""Unittest entry point used only inside the offline bubblewrap sandbox."""
import os
import re
import sys
import unittest


def main(names):
    if sys.platform != 'linux' or os.geteuid() == 0 or len(names) != 23 or len(set(names)) != 23:
        raise SystemExit('Expected 23 distinct modules in an unprivileged Linux sandbox.')
    if any(not re.fullmatch(r'test_[a-zA-Z0-9_]+\.py', name) for name in names):
        raise SystemExit('Invalid test module name.')
    # These are hard prerequisites. Missing Qt must fail rather than skip GUI tests.
    import fcntl  # noqa: F401
    import PySide6.QtCore  # noqa: F401
    import PySide6.QtWidgets  # noqa: F401
    sys.path[:0] = ['/work/tests', '/work/src/opt/herizon']
    loader = unittest.TestLoader()
    suites = []
    for name in names:
        case = loader.loadTestsFromName(name[:-3])
        if loader.errors or case.countTestCases() == 0:
            raise SystemExit('Could not load all tests from ' + name + ': ' + repr(loader.errors))
        suites.append(case)
    result = unittest.TextTestRunner(verbosity=2).run(unittest.TestSuite(suites))
    if result.skipped or result.expectedFailures or result.unexpectedSuccesses:
        print('Unexpected skipped or expected-failure cases:', len(result.skipped), len(result.expectedFailures),
              len(result.unexpectedSuccesses), file=sys.stderr)
        return 1
    return 0 if result.wasSuccessful() and result.testsRun else 1


if __name__ == '__main__':
    raise SystemExit(main(sys.argv[1:]))
