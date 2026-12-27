"""Installed command-line entrypoint. Preserve the calling terminal and working directory."""
import multiprocessing
import sys

from cost_xray import cli, distribution

if __name__ == '__main__':
    multiprocessing.freeze_support()
    args = sys.argv[1:]
    status = distribution.internal(args)
    if status is not None:
        sys.exit(status)
    if args == ['--cx-uninstall']:
        sys.exit(distribution.prepare_uninstall())
    sys.exit(cli.main(args))
