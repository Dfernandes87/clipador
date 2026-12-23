import sys

from .config import DATA


class _Tee:
    def __init__(self, *streams):
        self.streams = [s for s in streams if s]

    def write(self, s):
        for st in self.streams:
            try:
                st.write(s)
                st.flush()
            except Exception:
                pass

    def flush(self):
        pass

    def isatty(self):
        return False

    def __getattr__(self, name):  # encoding, fileno etc. vêm do console original
        return getattr(self.streams[0], name)


_log = open(DATA / "clipador-log.txt", "a", encoding="utf-8", buffering=1)
sys.stdout = _Tee(sys.__stdout__, _log)
sys.stderr = _Tee(sys.__stderr__, _log)

from .server import main  # noqa: E402

main()
