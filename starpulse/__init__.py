"""Browser view of the workflows runs adapters read, the lifecycle machines and the agents moving through them.

Importing the package makes `sqlite3` pysqlite3, with SQLite's memory statistics off. SQLite counts them behind one lock of
the whole process, which threads that read at once queue on, and the SQLite built into Python has no switch for it. The
whole process takes the one library: two SQLite libraries on one file in one process can corrupt it. A subinterpreter (a
Star Map layout's) is left alone: pysqlite3 does not load in one, and it opens no store. A free-threaded build keeps
Python's SQLite: pysqlite3 does not declare itself safe without the GIL, so loading it turns the GIL back on.

`builtin_sqlite3` is Python's own, for `compact`, whose `VACUUM` copies the whole store: pysqlite3's wheel is built to
hold that copy in memory, Python's writes it to disk.
"""

import ctypes
import importlib
import sqlite3 as builtin_sqlite3
import sys
import sysconfig
from concurrent import interpreters

__all__ = ["builtin_sqlite3"]

_CONFIG_MEMSTATUS = 9  # SQLITE_CONFIG_MEMSTATUS


def _replace_sqlite3() -> None:
    pysqlite3 = importlib.import_module("pysqlite3")
    library = ctypes.CDLL(importlib.import_module("pysqlite3._sqlite3").__file__)
    library.sqlite3_config.argtypes = [ctypes.c_int]  # the arguments after the first are variadic
    # SQLite takes a setting only between a shutdown and an initialize.
    codes = (library.sqlite3_shutdown(), library.sqlite3_config(_CONFIG_MEMSTATUS, 0), library.sqlite3_initialize())
    if any(codes):
        raise ImportError(f"SQLite refused to switch its memory statistics off: result codes {codes}")
    sys.modules["sqlite3"], sys.modules["sqlite3.dbapi2"] = pysqlite3, importlib.import_module("pysqlite3.dbapi2")


if interpreters.get_current().id == interpreters.get_main().id and not sysconfig.get_config_var("Py_GIL_DISABLED"):
    _replace_sqlite3()
