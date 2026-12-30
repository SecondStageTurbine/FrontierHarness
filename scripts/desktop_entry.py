"""PyInstaller entrypoint; no repository or installed Python is needed at runtime."""
from multiprocessing import freeze_support
from traceback import print_exc

if __name__=='__main__':
    freeze_support()
    from backend.desktop import main
    try:
        main()
    except Exception:
        # PyInstaller's Windows GUI bootloader shows a dialog for uncaught exceptions.
        print_exc()
        raise SystemExit(1) from None
