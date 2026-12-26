from pathlib import Path
from tempfile import gettempdir
from uuid import uuid4


def test_folder(case):
    # Inherit the parent ACL on Windows, including the current sandbox identity.
    base = Path(gettempdir()).resolve() / ("paper-case-" + uuid4().hex)
    base.mkdir()
    def cleanup():
        for f in base.iterdir():
            if f.is_file():
                f.unlink()
        base.rmdir()
    case.addCleanup(cleanup)
    return base
