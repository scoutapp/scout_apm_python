# coding=utf-8

import sysconfig

# Try to use the C extension unless running on a free-threaded build where
# _objtrace does not support GIL-free execution; otherwise provide a dummy
# implementation.

try:
    if sysconfig.get_config_var("Py_GIL_DISABLED"):  # pragma: no cover
        raise ImportError("objtrace extension is disabled on free-threaded builds")
    from scout_apm.core._objtrace import disable, enable, get_counts, reset_counts
except ImportError:  # pragma: no cover

    def enable():
        pass

    def disable():
        pass

    def get_counts():
        return (0, 0, 0, 0)

    def reset_counts():
        pass

    is_extension = False
else:  # pragma: no cover
    is_extension = True
