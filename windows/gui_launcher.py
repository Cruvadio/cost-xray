"""Windowed bootloader for the dashboard and its background processes."""
import multiprocessing
import sys

from cost_xray import distribution

if __name__ == '__main__':
    multiprocessing.freeze_support()
    args = sys.argv[1:]
    status = distribution.internal(args)
    if status is not None:
        sys.exit(status)
    if len(args) == 2 and args[0] == '--smoke-test':
        sys.exit(distribution.smoke_test(args[1]))

    from cost_xray.gui import main
    sys.exit(main(args))
