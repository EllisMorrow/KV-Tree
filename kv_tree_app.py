import sys
import os
import shutil
import ctypes

# Ensure we can import from src
sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))

from src.core.app_state import AppState
from src.core.task_dispatcher import TaskDispatcher
from src.logic.file_monitor import FileMonitor
from src.logic.cache_manager import CacheManager
from src.logic.config_manager import ConfigManager
from src.ui.main_window import KvTreeAppUI
from src.utils.app_paths import (
    acquire_single_instance_mutex,
    get_app_dir,
    get_user_data_dir,
    release_single_instance_mutex,
    setup_logging,
)

def main():
    if sys.platform == "win32":
        try:
            myappid = f"ellismorrow.kvtreeapp.kvt.{KvTreeAppUI.VERSION}"
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(myappid)
        except Exception:
            pass

    mutex_handle, already_running = acquire_single_instance_mutex()
    if already_running:
        if sys.platform == "win32":
            try:
                ctypes.windll.user32.MessageBoxW(
                    0,
                    "KVTree 已在运行中，请检查任务栏或右下角系统托盘。",
                    "KVTree",
                    0x40,
                )
            except Exception:
                pass
        return

    try:
        # [Data Centralization] Anchor user data to the app directory rather than
        # process CWD so Windows startup (CWD=System32) and shortcuts work reliably.
        app_dir = get_app_dir()
        data_dir = get_user_data_dir()
        os.makedirs(data_dir, exist_ok=True)
        logger = setup_logging(data_dir)

        # Migrate old files if they exist in app root
        old_config = os.path.join(app_dir, "kv_tree_config.json")
        old_cache = os.path.join(app_dir, "parsing_cache.json")

        config_path = os.path.join(data_dir, "kv_tree_config.json")
        cache_path = os.path.join(data_dir, "parsing_cache.json")

        if os.path.exists(old_config) and not os.path.exists(config_path):
            try:
                shutil.move(old_config, config_path)
            except Exception as e:
                logger.warning("Failed to move config: %s", e)

        if os.path.exists(old_cache) and not os.path.exists(cache_path):
            try:
                shutil.move(old_cache, cache_path)
            except Exception as e:
                logger.warning("Failed to move cache: %s", e)

        # Initialize Managers
        config_manager = ConfigManager(config_path)
        cache_manager = CacheManager(cache_path)

        # Load Config into memory
        config_data = config_manager.load_config()

        # Setup App State (SSOT)
        app_state = AppState(config_data)

        # Setup Dispatcher (Logic Thread)
        task_dispatcher = TaskDispatcher(app_state, cache_manager, ui_callbacks={})

        # Setup File Monitor
        file_monitor = FileMonitor(task_dispatcher, app_state, ui_callbacks={})

        # Setup UI (Main Thread)
        app_ui = KvTreeAppUI(app_state, task_dispatcher, file_monitor)

        # Inject save logic to allow immediate persistence of states
        app_ui.trigger_save_cb = lambda: config_manager.save_config(app_state.get_all_data()) if not getattr(app_state, "skip_save", False) else None

        # Run UI
        try:
            app_ui.mainloop()
        finally:
            # Save final configs upon exiting the mainloop.
            # This guarantees data safety and decoupling
            if not getattr(app_state, "skip_save", False):
                final_config = app_state.get_all_data()
                config_manager.save_config(final_config)
                cache_manager.save_cache()
    finally:
        release_single_instance_mutex(mutex_handle)

if __name__ == "__main__":
    main()
