"""Command line: send a test alert."""

import sys


def main(argv=None):
    """Parse the severity from argv and print a fake dispatch."""
    argv = sys.argv[1:] if argv is None else argv
    severity = int(argv[0]) if argv else 1
    print("dispatching severity", severity)
    return severity
