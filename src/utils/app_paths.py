import ctypes
import logging
from logging.handlers import RotatingFileHandler
import os
import sys


_ERROR_ALREADY_EXISTS = 183
logging.getLogger("kvtree").addHandler(logging.NullHandler())


def get_app_dir():
    """Return the stable application root directory, independent of current CWD."""
    if getattr(sys, "frozen", False):
        return os.path.dirname(os.path.abspath(sys.executable))
    return os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))


def get_user_data_dir():
    """Return the user data directory anchored to the application root."""
    return os.path.join(get_app_dir(), "用户数据")


def get_resource_path(relative_path):
    """Resolve bundled resources (PyInstaller _MEIPASS or repo root)."""
    base_path = getattr(sys, "_MEIPASS", None) or get_app_dir()
    return os.path.join(base_path, relative_path)


def get_startup_command():
    """Build the Windows Run registry command line for frozen or source launches."""
    executable = os.path.abspath(sys.executable)
    if getattr(sys, "frozen", False):
        return f'"{executable}"'
    entry_script = os.path.join(get_app_dir(), "kv_tree_app.py")
    return f'"{executable}" "{entry_script}"'


def setup_logging(data_dir):
    """Attach a small rotating file logger so windowed builds retain diagnostics."""
    logger = logging.getLogger("kvtree")
    if any(not isinstance(h, logging.NullHandler) for h in logger.handlers):
        return logger
    logger.setLevel(logging.INFO)
    try:
        os.makedirs(data_dir, exist_ok=True)
        log_path = os.path.join(data_dir, "kvtree.log")
        handler = RotatingFileHandler(
            log_path,
            maxBytes=512 * 1024,
            backupCount=2,
            encoding="utf-8",
        )
        handler.setFormatter(logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s"
        ))
        logger.addHandler(handler)
    except OSError:
        logger.addHandler(logging.NullHandler())
    return logger


def acquire_single_instance_mutex(name="Local\\KVTreeApp_SingleInstance_Mutex"):
    """Create a named Windows mutex to prevent concurrent instances colliding on data."""
    if sys.platform != "win32":
        return None, False
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    handle = kernel32.CreateMutexW(None, False, name)
    if not handle:
        return None, False
    already_running = ctypes.get_last_error() == _ERROR_ALREADY_EXISTS
    if already_running:
        kernel32.CloseHandle(handle)
        return None, True
    return handle, False


def release_single_instance_mutex(handle):
    if handle and sys.platform == "win32":
        try:
            ctypes.WinDLL("kernel32", use_last_error=True).CloseHandle(handle)
        except Exception:
            pass
