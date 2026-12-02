import os
import stat


DEFAULT_EXCLUDED_PATHS = ['.stversions', '.tine-trash', '.trash', '.recycle', 'bak', '.stfolder', '.obsidian']

_LINK_REPARSE_TAGS = tuple(
    tag for tag in (
        getattr(stat, 'IO_REPARSE_TAG_SYMLINK', None),
        getattr(stat, 'IO_REPARSE_TAG_MOUNT_POINT', None),
    ) if tag is not None
)


def _is_link(path):
    # Only skip actual symlinks and NTFS junctions/mount points. Checking the
    # generic FILE_ATTRIBUTE_REPARSE_POINT (0x400) bit falsely excludes Windows
    # cloud-sync folders (e.g. OneDrive Files On-Demand, iCloud Drive).
    try:
        if os.path.islink(path):
            return True
        info = os.lstat(path)
        reparse_tag = getattr(info, 'st_reparse_tag', 0)
        if reparse_tag:
            return reparse_tag in _LINK_REPARSE_TAGS
        return False
    except OSError:
        return True


def normalize(path):
    return os.path.normcase(os.path.realpath(os.path.abspath(path)))


def is_excluded(path, rules):
    candidate = normalize(path)
    parts = candidate.replace('\\', '/').split('/')
    for rule in rules:
        rule = rule.strip().replace('\\', '/').rstrip('/')
        if not rule:
            continue
        if '/' not in rule and not os.path.isabs(rule):
            if os.path.normcase(rule) in parts:
                return True
        elif os.path.isabs(rule):
            target = normalize(rule)
            try:
                if os.path.commonpath((candidate, target)) == target:
                    return True
            except ValueError:
                pass
        elif ('/' + os.path.normcase(rule) + '/') in ('/' + candidate.replace('\\', '/') + '/'):
            return True
    return False


def scan_markdown(root, rules):
    files, errors = {}, []
    if is_excluded(root, rules):
        return files, errors
    try:
        root_stat = os.stat(root)
    except OSError as error:
        errors.append(error)
        return files, errors
    if not stat.S_ISDIR(root_stat.st_mode):
        errors.append(NotADirectoryError(root))
        return files, errors
    for directory, children, names in os.walk(root, onerror=errors.append, followlinks=False):
        children[:] = [name for name in children
                       if not is_excluded(os.path.join(directory, name), rules)
                       and not _is_link(os.path.join(directory, name))]
        for name in names:
            path = os.path.join(directory, name)
            if name.lower().endswith('.md') and not is_excluded(path, rules):
                try:
                    files[path] = os.path.getmtime(path)
                except OSError as error:
                    errors.append(error)
    return files, errors
