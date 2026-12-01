# Copyright 2026 Google LLC
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Fail if any file in the sample matches a marker that must not be published.

Markers come from tools/leak-markers.txt and, if it exists, from
.secrets/leak-markers.txt (gitignored), for markers you'd rather not publish.
The PROJECT_ID from .env, if set, is added as one more marker so a real project
ID never lands in a commit.

Usage: python3 tools/leak_check.py [ROOT]
"""
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SKIP_DIRS = {".git", "__pycache__", ".venv", "node_modules", ".pytest_cache", "out", "results", "state", ".secrets"}
LOCAL_MARKERS = os.path.join(".secrets", "leak-markers.txt")
SKIP_FILES = {os.path.join(HERE, "leak-markers.txt"), os.path.abspath(__file__)}
SKIP_NAMES = {".env"}


def load_markers(path):
    markers = []
    with open(path, encoding="utf-8") as f:
        for line in f:
            line = line.rstrip("\n")
            if not line.strip() or line.lstrip().startswith("#"):
                continue
            markers.append(re.compile(line))
    return markers


def project_marker(root):
    """The PROJECT_ID from .env as a marker, unless it is the sample's own folder name.

    The folder name (mcp-v2-gke) is public, so a project named after it can't leak.
    """
    env = os.path.join(root, ".env")
    if not os.path.exists(env):
        return None
    with open(env, encoding="utf-8") as f:
        for line in f:
            key, _, value = line.strip().partition("=")
            value = value.strip().strip("'\"")
            if key == "PROJECT_ID" and value and value != os.path.basename(os.path.abspath(root)):
                return re.compile(re.escape(value))
    return None


def is_text(path):
    try:
        with open(path, "rb") as f:
            return b"\0" not in f.read(4096)
    except OSError:
        return False


def scan(root, markers):
    hits = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]
        for name in filenames:
            path = os.path.abspath(os.path.join(dirpath, name))
            if name in SKIP_NAMES or path in SKIP_FILES or not is_text(path):
                continue
            with open(path, encoding="utf-8", errors="replace") as f:
                for lineno, line in enumerate(f, 1):
                    for m in markers:
                        if m.search(line):
                            hits.append((os.path.relpath(path, root), lineno, m.pattern, line.strip()[:120]))
    return hits


def main(argv):
    root = os.path.abspath(argv[1] if len(argv) > 1 else os.path.join(HERE, ".."))
    markers = load_markers(os.path.join(HERE, "leak-markers.txt"))
    local = os.path.join(root, LOCAL_MARKERS)
    if os.path.exists(local):
        markers += load_markers(local)
    extra = project_marker(root)
    if extra:
        markers.append(extra)
    hits = scan(root, markers)
    for rel, lineno, pattern, text in hits:
        print(f"{rel}:{lineno}: matches {pattern!r}: {text}")
    if hits:
        print(f"leak check: {len(hits)} match(es)")
        return 1
    print("leak check: clean")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
