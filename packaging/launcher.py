import multiprocessing
import sys


def command_line() -> int:
    """The packaged app doubles as a command line tool. Never opens a window."""
    try:
        from pdfshrink.cli import main

        return main(sys.argv[2:])
    except Exception:
        import traceback

        traceback.print_exc()
        return 3


if __name__ == "__main__":
    multiprocessing.freeze_support()
    if sys.argv[1:2] == ["--cli"]:
        sys.exit(command_line())
    from pdfshrink.app import main

    sys.exit(main())
