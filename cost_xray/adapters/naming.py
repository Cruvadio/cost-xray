from __future__ import annotations

import re

NAME_MAX = 40
ABSOLUTE_PATH = r'((?:[A-Za-z]:[\\/]|\\\\|/)[^\r\n<"]*)'


def project_path(value, pattern):
    """Match original strings so JSON escaping cannot split Windows paths."""
    if isinstance(value, str):
        match = pattern.search(value)
        if match:
            path = match.group(1).strip()
            if re.fullmatch(r'[A-Za-z]:[\\/]|/', path):
                return path
            return path.rstrip('/\\') or None
    elif isinstance(value, (dict, list)):
        for item in value.values() if isinstance(value, dict) else value:
            path = project_path(item, pattern)
            if path:
                return path
    return None


def human_label(texts):
    for raw in texts:
        t = " ".join((raw or "").split())
        if t and not t.startswith("<"):
            return t[:NAME_MAX] + ("…" if len(t) > NAME_MAX else "")
    return None
