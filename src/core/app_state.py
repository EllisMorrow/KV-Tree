import os
import threading
import copy
from src.logic.path_filter import DEFAULT_EXCLUDED_PATHS, normalize

# 程序预置的 Logseq 系统属性排除键（精确匹配 + 前缀匹配用 * 结尾标记）
DEFAULT_LOGSEQ_EXCLUDE_KEYS = [
    # —— 精确匹配 ——
    # Logseq 核心系统属性
    "file", "file-path", "file-name", "id", "ls-type", "title",
    "alias", "aliases", "type", "Registry",
    # UI/渲染控制属性
    "collapsed", "background-color", "heading", "icon", "public", "direction",
    # 模板系统
    "template", "template-including-parent", "filters",
    # 时间戳
    "created-at", "updated-at", "logseq.order-list-type",
    # 任务状态关键词
    "todo", "doing", "done", "later", "now", "wait",
    # 闪卡系统
    "deck",
    # —— 前缀匹配（以 * 结尾表示匹配所有以此开头的键）——
    "card-*", "hl-*", "query-*", "col-*",
    "excalidraw-*", ".lsp-*", ".v-*"
]

class AppState:
    """
    Centralized, thread-safe state store for the application (SSOT).
    Prevents Race Conditions and dict-changed-during-iteration crashes.
    """
    def __init__(self, config=None):
        self._lock = threading.Lock()
        
        config = config or {}
        self._source_files = {
            path: self._canonical_source(data)
            for path, data in config.get("source_files", {}).items()
        }
        self._folder_scans = {}
        self._output_path = config.get("output_path", "")
        self._rules = self._migrate_rules(config.get("rules", ""))
        self._advanced_options = config.get("advanced_options", {})
        self._output_selection = self._merge_case_selection(config.get("output_selection", {}))
        self._blacklist = self._merge_case_blacklist(config.get("blacklist", []))
        self._excluded_paths = list(config.get('excluded_paths', DEFAULT_EXCLUDED_PATHS))
        # 加载用户已有的排除键，并自动补全默认值（用户删除或主动清空的不会被强制恢复）
        loaded_keys = config.get("logseq_exclude_keys", None)
        seen_defaults = config.get("_logseq_seen_defaults", None)
        if loaded_keys is None or (len(loaded_keys) == 0 and not seen_defaults):
            self._logseq_exclude_keys = list(DEFAULT_LOGSEQ_EXCLUDE_KEYS)
        else:
            # 将用户未曾见过的新默认值自动合并进去
            user_deleted = set(seen_defaults or [])
            merged = list(loaded_keys)
            for default_key in DEFAULT_LOGSEQ_EXCLUDE_KEYS:
                if default_key not in merged and default_key not in user_deleted:
                    merged.append(default_key)
            self._logseq_exclude_keys = merged
        self._window_geometry = config.get("window_geometry", "")
        
        self._active_outputs = {}

    @staticmethod
    def _merge_case_selection(selection):
        """Fold case-colliding library selection keys on Windows; keep True if any variant is checked."""
        merged = {}
        by_key = {}
        for name, checked in selection.items():
            key = os.path.normcase(name)
            if key in by_key:
                canonical = by_key[key]
                merged[canonical] = bool(merged[canonical] or checked)
            else:
                by_key[key] = name
                merged[name] = bool(checked)
        return merged

    @staticmethod
    def _merge_case_blacklist(blacklist):
        merged = {}
        for name in blacklist:
            key = os.path.normcase(name)
            merged.setdefault(key, name)
        return set(merged.values())

    @staticmethod
    def _clean_legacy_rule_rows(rule_list):
        cleaned = []
        for r in rule_list:
            if not isinstance(r, dict):
                continue
            m = r.get("match", "").strip()
            repl = r.get("replace", "")
            if repl == "__KVT_DROP__":
                repl = ""
            if not m or m.startswith(";") or (m.startswith("[") and m.endswith("]")):
                continue
            if " = " in m:
                prefix, value = m.split(" = ", 1)
                if "排除" in prefix or "替换" in prefix:
                    m = value.strip()
            if m:
                cleaned.append({"match": m, "replace": repl})
        return cleaned

    @staticmethod
    def _clean_dict_rule_rows(rule_list):
        """Normalize structured rule entries without stripping valid regexes like [0-9] or ;.*."""
        cleaned = []
        for r in rule_list:
            if not isinstance(r, dict):
                continue
            m = r.get("match", "").strip()
            repl = r.get("replace", "")
            if repl == "__KVT_DROP__":
                repl = ""
            if not m:
                continue
            cleaned.append({"match": m, "replace": repl})
        return cleaned

    @classmethod
    def _migrate_rules(cls, rules_data):
        if isinstance(rules_data, str):
            m_lines = []
            m_content = []
            for line in rules_data.split("\n"):
                line = line.strip()
                if line:
                    if r"\(\(" in line or "^" not in line:
                        m_content.append({"match": line, "replace": ""})
                    else:
                        m_lines.append({"match": line, "replace": ""})
            return {
                "line_rules": cls._clean_legacy_rule_rows(m_lines),
                "content_rules": cls._clean_legacy_rule_rows(m_content),
            }
        if isinstance(rules_data, list):
            return {
                "line_rules": cls._clean_legacy_rule_rows(rules_data),
                "content_rules": [],
            }
        if isinstance(rules_data, dict):
            return {
                "line_rules": cls._clean_dict_rule_rows(rules_data.get("line_rules", [])),
                "content_rules": cls._clean_dict_rule_rows(rules_data.get("content_rules", [])),
            }
        return {"line_rules": [], "content_rules": []}
        
    def get_source_files(self):
        with self._lock:
            return copy.deepcopy(self._source_files)

    @staticmethod
    def _canonical_source(data):
        data = dict(data)
        if data.get("type") == "folder":
            data["files"] = {normalize(path): mtime for path, mtime in data.get("files", {}).items()}
        return data

    def get_source_roots(self):
        with self._lock:
            return [(path, data.get("type"), data.get("enabled"))
                    for path, data in self._source_files.items()]

    def get_source_owners(self, canonical_paths, enabled_roots):
        with self._lock:
            owners = set()
            for path, canonical_root, kind in enabled_roots:
                source = self._source_files.get(path)
                if not source or not source.get("enabled"):
                    continue
                if kind == "folder":
                    files = source.get("files", {})
                    if any(member in files for member in canonical_paths):
                        owners.add(path)
                elif canonical_root in canonical_paths:
                    owners.add(path)
            return owners

    def begin_folder_scan(self, root):
        with self._lock:
            source = self._source_files.get(root)
            if not source or not source.get("enabled") or source.get("type") != "folder":
                return None
            # Record watcher updates until the scan snapshot can be merged.
            changes = {}
            self._folder_scans[root] = changes
            return changes

    def finish_folder_scan(self, root, changes, discovered, *, partial=False):
        canonical = None if discovered is None else {
            normalize(path): mtime for path, mtime in discovered.items()
        }
        with self._lock:
            if self._folder_scans.get(root) is not changes:
                current = self._source_files.get(root, {})
                return tuple(current.get("files", ())) if current.get("enabled") else ()
            del self._folder_scans[root]
            if canonical is None:
                return ()
            source = self._source_files[root]
            if partial:
                canonical = {**source["files"], **canonical}
            for path, mtime in changes.items():
                if mtime is None:
                    canonical.pop(path, None)
                else:
                    canonical[path] = mtime
            source["files"] = canonical
            return tuple(canonical)

    def update_folder_members(self, roots, path, mtime):
        with self._lock:
            for root in roots:
                source = self._source_files.get(root)
                if not source or not source.get("enabled") or source.get("type") != "folder":
                    continue
                files = source["files"]
                changes = self._folder_scans.get(root)
                if changes is not None:
                    changes[path] = mtime
                if mtime is None:
                    files.pop(path, None)
                else:
                    files[path] = mtime

    def get_enabled_source_roots(self):
        with self._lock:
            return [(path, data.get("type")) for path, data in self._source_files.items()
                    if data.get("enabled")]

    def get_excluded_paths(self):
        with self._lock:
            return list(self._excluded_paths)

    def set_excluded_paths(self, paths):
        with self._lock:
            self._excluded_paths = list(dict.fromkeys(p.strip() for p in paths if p.strip()))
            
    def update_source_file(self, path, data):
        canonical = self._canonical_source(data)
        with self._lock:
            self._folder_scans.pop(path, None)
            self._source_files[path] = canonical
            
    def remove_source_file(self, path):
        with self._lock:
            self._folder_scans.pop(path, None)
            self._source_files.pop(path, None)
                
    def get_output_path(self):
        with self._lock:
            return self._output_path
            
    def set_output_path(self, path):
        with self._lock:
            self._output_path = path
            
    def get_rules(self):
        with self._lock:
            if not isinstance(self._rules, dict):
                self._rules = self._migrate_rules(self._rules)
            return copy.deepcopy(self._rules)
            
    def set_rules(self, rules_dict):
        with self._lock:
            self._rules = self._migrate_rules(rules_dict)
            
    def get_advanced_options(self):
        with self._lock:
            return copy.deepcopy(self._advanced_options)
            
    def update_advanced_options(self, options):
        with self._lock:
            self._advanced_options.update(options)

    def get_logseq_exclude_keys(self):
        with self._lock:
            return copy.deepcopy(self._logseq_exclude_keys)
            
    def set_logseq_exclude_keys(self, keys_list):
        with self._lock:
            self._logseq_exclude_keys = keys_list

    def get_output_selection(self):
        with self._lock:
            return copy.deepcopy(self._output_selection)

    def is_output_selected(self, basename):
        target = os.path.normcase(basename)
        with self._lock:
            for name, checked in self._output_selection.items():
                if os.path.normcase(name) == target:
                    return bool(checked)
            return False

    def set_output_selection(self, basename, is_checked):
        target = os.path.normcase(basename)
        with self._lock:
            for existing in [name for name in self._output_selection if os.path.normcase(name) == target]:
                del self._output_selection[existing]
            self._output_selection[basename] = bool(is_checked)

    def get_blacklist(self):
        with self._lock:
            return copy.deepcopy(self._blacklist)

    def is_blacklisted(self, basename):
        target = os.path.normcase(basename)
        with self._lock:
            return any(os.path.normcase(name) == target for name in self._blacklist)
            
    def add_to_blacklist(self, basename):
        target = os.path.normcase(basename)
        with self._lock:
            self._blacklist = {name for name in self._blacklist if os.path.normcase(name) != target}
            self._blacklist.add(basename)
            
    def remove_from_blacklist(self, basename):
        target = os.path.normcase(basename)
        with self._lock:
            self._blacklist = {name for name in self._blacklist if os.path.normcase(name) != target}

    def get_window_geometry(self):
        with self._lock:
            return self._window_geometry
            
    def set_window_geometry(self, geometry_str):
        with self._lock:
            self._window_geometry = geometry_str

    def get_active_outputs(self):
        with self._lock:
            return copy.deepcopy(self._active_outputs)
            
    def set_active_outputs(self, outputs):
        merged = {}
        seen = {}
        for path, source in outputs.items():
            key = os.path.normcase(os.path.normpath(path))
            if key in seen:
                continue
            seen[key] = path
            merged[path] = source
        with self._lock:
            self._active_outputs = merged
            
    def add_active_output(self, path, source):
        target = os.path.normcase(os.path.normpath(path))
        with self._lock:
            for existing in [p for p in self._active_outputs if os.path.normcase(os.path.normpath(p)) == target and p != path]:
                del self._active_outputs[existing]
            self._active_outputs[path] = source
            
    def remove_active_output(self, path):
        target = os.path.normcase(os.path.normpath(path))
        with self._lock:
            for existing in [p for p in self._active_outputs if os.path.normcase(os.path.normpath(p)) == target]:
                del self._active_outputs[existing]

    def clear_active_outputs(self):
        with self._lock:
            self._active_outputs.clear()
            
    def get_all_data(self):
        with self._lock:
            return {
                "source_files": copy.deepcopy(self._source_files),
                "excluded_paths": list(self._excluded_paths),
                "output_path": self._output_path,
                "rules": copy.deepcopy(self._rules),
                "advanced_options": copy.deepcopy(self._advanced_options),
                "logseq_exclude_keys": list(self._logseq_exclude_keys),
                "_logseq_seen_defaults": list(DEFAULT_LOGSEQ_EXCLUDE_KEYS),
                "output_selection": copy.deepcopy(self._output_selection),
                "blacklist": list(self._blacklist),
                "window_geometry": self._window_geometry
            }
