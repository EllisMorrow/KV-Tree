import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from src.core.app_state import AppState
from src.core.task_dispatcher import TaskDispatcher
from src.logic.ast_parser import AstParser
from src.logic.cache_manager import CacheManager
from src.logic.config_manager import ConfigManager
from src.logic.file_monitor import FileMonitor
from src.logic.logseq_parser import LogseqParser
from src.logic.path_filter import _is_link, normalize
from src.utils.app_paths import (
    acquire_single_instance_mutex,
    get_app_dir,
    get_resource_path,
    get_startup_command,
    get_user_data_dir,
    release_single_instance_mutex,
)


def _noop_callbacks():
    return {
        "set_status": Mock(),
        "update_progress": Mock(),
        "update_lists": Mock(),
        "show_error": Mock(),
    }


class AuditFixTests(unittest.TestCase):
    def test_windows_case_colliding_libraries_merge_without_deleting_each_other(self):
        if os.name != "nt":
            self.skipTest("Windows case-insensitive filesystem semantics")
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            first, second = root / "first.md", root / "second.md"
            exports = root / "exports"
            exports.mkdir()
            first.write_text("- Alpha #KV树-Python\n", encoding="utf-8")
            second.write_text("- Beta #KV树-python\n", encoding="utf-8")

            state = AppState({
                "source_files": {
                    str(first): {"enabled": True, "type": "file"},
                    str(second): {"enabled": True, "type": "file"},
                },
                "output_path": str(exports),
                "output_selection": {"#KV树-Python.md": True},
            })
            cache = CacheManager(root / "cache.json")
            dispatcher = TaskDispatcher(state, cache, _noop_callbacks())

            dispatcher._execute_initialize()

            # Merged into one active library entry and one disk file with both terms.
            self.assertEqual(1, len(state.get_active_outputs()))
            exported_path = next(iter(state.get_active_outputs()))
            self.assertTrue(os.path.exists(exported_path))
            self.assertEqual(
                ["- Alpha", "- Beta"],
                Path(exported_path).read_text(encoding="utf-8").splitlines(),
            )

            # Unchecking either case variant removes the single disk file cleanly.
            state.set_output_selection("#KV树-python.md", False)
            dispatcher._execute_regenerate_output(exported_path)
            self.assertFalse(os.path.exists(exported_path))

    def test_selection_change_saved_before_exit_reconciles_on_restart_without_reparsing(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            note = root / "note.md"
            exports = root / "exports"
            exports.mkdir()
            note.write_text("- 词条 #KV树-Test\n", encoding="utf-8")
            output = exports / "#KV树-Test.md"
            cache_path = root / "cache.json"

            # Initial export writes file to disk.
            state = AppState({
                "source_files": {str(note): {"enabled": True, "type": "file"}},
                "output_path": str(exports),
                "output_selection": {output.name: True},
            })
            dispatcher = TaskDispatcher(state, CacheManager(cache_path), _noop_callbacks())
            dispatcher._execute_initialize()
            self.assertTrue(output.exists())

            # Simulate user unchecking and app exiting before worker deletes the file.
            restarted_state = AppState({
                "source_files": {str(note): {"enabled": True, "type": "file"}},
                "output_path": str(exports),
                "output_selection": {output.name: False},
            })
            restarted = TaskDispatcher(restarted_state, CacheManager(cache_path), _noop_callbacks())
            with patch.object(restarted, "_parse_single_file_stateless") as parse:
                restarted._execute_initialize()
            parse.assert_not_called()
            self.assertFalse(output.exists())

            # Simulate user re-checking and app exiting before worker writes the file.
            rechecked_state = AppState({
                "source_files": {str(note): {"enabled": True, "type": "file"}},
                "output_path": str(exports),
                "output_selection": {output.name: True},
            })
            rechecked = TaskDispatcher(rechecked_state, CacheManager(cache_path), _noop_callbacks())
            with patch.object(rechecked, "_parse_single_file_stateless") as parse:
                rechecked._execute_initialize()
            parse.assert_not_called()
            self.assertTrue(output.exists())
            self.assertEqual("- 词条", output.read_text(encoding="utf-8"))

    def test_toggling_selection_without_output_path_keeps_preview_row(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            note = root / "note.md"
            note.write_text("- 词条 #KV树-测试\n", encoding="utf-8")
            state = AppState({
                "output_path": "",
                "source_files": {str(note): {"enabled": True, "type": "file"}},
            })
            dispatcher = TaskDispatcher(state, CacheManager(root / "cache.json"), _noop_callbacks())

            dispatcher._execute_initialize()
            preview_paths = list(state.get_active_outputs().keys())
            self.assertEqual(1, len(preview_paths))

            state.set_output_selection("#KV树-测试.md", True)
            dispatcher._execute_regenerate_output(preview_paths[0])
            self.assertEqual(preview_paths, list(state.get_active_outputs().keys()))

    def test_fenced_code_blocks_do_not_export_or_break_parent_subtree(self):
        md = (
            "- 父节点 #KV树-测试-父与子\n"
            "    - 正常子项1\n"
            "    ```python\n"
            "def f():\n"
            "    return 1\n"
            "    ```\n"
            "    - 正常子项2\n"
        )
        res, _ = AstParser().parse(md)
        self.assertEqual(
            {"#KV树-测试.md": ["- 父节点", "- 正常子项1", "- 正常子项2"]},
            res,
        )

    def test_hyphenated_library_names_and_single_line_child_tags_work(self):
        md = (
            "- 词条 #KV树-my-lib\n"
            "- 父节点 #KV树-my-block-父与子\n"
            "    - 子节点 #KV树-单行库\n"
            "        - 孙节点\n"
        )
        res, _ = AstParser().parse(md)
        self.assertEqual(["- 词条"], res["#KV树-my-lib.md"])
        self.assertEqual(["- 父节点", "- 子节点", "- 孙节点"], res["#KV树-my-block.md"])
        self.assertEqual(["- 子节点"], res["#KV树-单行库.md"])

    def test_get_rules_preserves_bracket_and_semicolon_regexes_and_returns_copy(self):
        rules = {
            "line_rules": [{"match": ";.*", "replace": ""}],
            "content_rules": [
                {"match": "[0-9]", "replace": ""},
                {"match": r"[\u4e00-\u9fa5]", "replace": ""},
            ],
        }
        state = AppState({"rules": rules})
        loaded = state.get_rules()
        self.assertEqual(rules, loaded)

        # Mutating caller copy must not mutate AppState internals.
        loaded["line_rules"].clear()
        self.assertEqual(1, len(state.get_rules()["line_rules"]))

    def test_utf8_bom_source_and_logseq_code_fence_and_self_export_safety(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            note = root / "bom.md"
            note.write_bytes("\ufeff- 首行词条 #KV树-BOM\n".encode("utf-8"))
            outputs = TaskDispatcher._parse_single_file_stateless(
                str(note), {}, {}, str(root), set()
            )
            self.assertEqual("- 首行词条", outputs[str(root / "#KV树-BOM.md")])

            logseq_md = (
                "Registry:: should_exclude_case_insensitively\n"
                "topic:: [[知识库]]\n"
                "```cpp\n"
                "std::vector<int> v;\n"
                "```\n"
            )
            parsed = LogseqParser(
                scan_keys=True,
                scan_values=True,
                exclude_keys={"registry"},
            ).parse_file_content(logseq_md)
            self.assertEqual(["- [[知识库]]", "- topic::"], parsed)

            # Logseq export file placed inside source folder must not re-feed itself.
            self_export = root / "Logseq属性键值.md"
            self_export.write_text("- old_key::\n", encoding="utf-8")
            self_outputs = TaskDispatcher._parse_single_file_stateless(
                str(self_export),
                {},
                {"logseq_scan_keys": True},
                str(root),
                set(),
            )
            self.assertEqual({}, self_outputs)

    def test_cleared_logseq_exclude_keys_stay_empty_after_reload(self):
        with tempfile.TemporaryDirectory() as folder:
            config_path = Path(folder) / "config.json"
            manager = ConfigManager(str(config_path))
            state = AppState(manager.load_config())
            state.set_logseq_exclude_keys([])
            manager.save_config(state.get_all_data())

            reloaded = AppState(ConfigManager(str(config_path)).load_config())
            self.assertEqual([], reloaded.get_logseq_exclude_keys())

    def test_cloud_reparse_point_not_treated_as_link_while_junction_is(self):
        cloud_stat = SimpleNamespace(st_file_attributes=0x400, st_reparse_tag=0x9000001A)
        with patch("src.logic.path_filter.os.path.islink", return_value=False), \
             patch("src.logic.path_filter.os.lstat", return_value=cloud_stat):
            self.assertFalse(_is_link("C:\\OneDrive\\Notes"))

        junction_tag = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", None)
        if junction_tag is not None:
            junction_stat = SimpleNamespace(st_file_attributes=0x400, st_reparse_tag=junction_tag)
            with patch("src.logic.path_filter.os.path.islink", return_value=False), \
                 patch("src.logic.path_filter.os.lstat", return_value=junction_stat):
                self.assertTrue(_is_link("C:\\Junction"))

    def test_file_monitor_survives_permission_error_and_partial_schedule_failure(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            ok_dir = root / "ok"
            bad_dir = root / "bad"
            ok_dir.mkdir()
            bad_dir.mkdir()
            state = AppState({
                "source_files": {
                    str(ok_dir): {"enabled": True, "type": "folder", "files": {}},
                    str(bad_dir): {"enabled": True, "type": "folder", "files": {}},
                }
            })
            callbacks = _noop_callbacks()
            monitor = FileMonitor(Mock(), state, callbacks)

            # PermissionError in _directory_signatures must not raise.
            with patch("src.logic.file_monitor.os.stat", side_effect=PermissionError("denied")):
                sigs = monitor._directory_signatures([(str(bad_dir), True)])
            self.assertEqual({str(bad_dir): None}, sigs)

            # Partial schedule failure must still watch the healthy directory.
            fake_observer = Mock()
            bad_norm = normalize(bad_dir)

            def schedule_side_effect(handler, watch_path, recursive):
                if normalize(watch_path) == bad_norm:
                    raise PermissionError("access denied")

            fake_observer.schedule.side_effect = schedule_side_effect
            with patch("src.logic.file_monitor.Observer", return_value=fake_observer):
                monitor.start()

            fake_observer.start.assert_called_once()
            self.assertIn("正在监视 1 个位置", callbacks["set_status"].call_args.args[0])

    def test_batch_processing_repairs_missing_folder_member_record(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            notes = root / "notes"
            notes.mkdir()
            note = notes / "fresh.md"
            note.write_text("- 词条 #KV树-新库\n", encoding="utf-8")
            state = AppState({
                "source_files": {str(notes): {"enabled": True, "type": "folder", "files": {}}},
                "output_path": str(root / "out"),
            })
            (root / "out").mkdir()
            cache = CacheManager(root / "cache.json")
            dispatcher = TaskDispatcher(state, cache, _noop_callbacks())

            dispatcher.dirty_files.add(("created", normalize(note)))
            dispatcher._process_dirty_batch()

            owners = state.get_source_owners(
                {normalize(note)}, [(str(notes), normalize(notes), "folder")]
            )
            self.assertEqual({str(notes)}, owners)

    def test_app_paths_and_startup_command_ignore_cwd_and_check_frozen(self):
        repo_root = get_app_dir()
        with tempfile.TemporaryDirectory() as other_cwd:
            prev = os.getcwd()
            try:
                os.chdir(other_cwd)
                self.assertEqual(os.path.join(repo_root, "用户数据"), get_user_data_dir())
                self.assertEqual(os.path.join(repo_root, "icon.ico"), get_resource_path("icon.ico"))
                cmd = get_startup_command()
                self.assertIn("kv_tree_app.py", cmd)
                self.assertNotIn("main_window.py", cmd)
            finally:
                os.chdir(prev)

        with patch.object(sys, "frozen", True, create=True), \
             patch.object(sys, "executable", r"D:\python_tools\KVTree\KVTree.exe"):
            self.assertEqual(r'"D:\python_tools\KVTree\KVTree.exe"', get_startup_command())

    def test_windows_single_instance_mutex_detects_second_instance(self):
        if sys.platform != "win32":
            self.skipTest("Windows named mutex only")
        mutex_name = f"Local\\KVTreeTestMutex_{os.getpid()}"
        handle1, running1 = acquire_single_instance_mutex(mutex_name)
        try:
            self.assertIsNotNone(handle1)
            self.assertFalse(running1)
            handle2, running2 = acquire_single_instance_mutex(mutex_name)
            self.assertIsNone(handle2)
            self.assertTrue(running2)
        finally:
            release_single_instance_mutex(handle1)

        handle3, running3 = acquire_single_instance_mutex(mutex_name)
        try:
            self.assertIsNotNone(handle3)
            self.assertFalse(running3)
        finally:
            release_single_instance_mutex(handle3)


if __name__ == "__main__":
    unittest.main()
