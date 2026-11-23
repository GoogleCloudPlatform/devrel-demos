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

"""Check every gcloud command in the shell scripts against `gcloud help`.

For each gcloud invocation it finds the leaf command (the longest word prefix
that `gcloud help` accepts), then checks that every --flag appears in that
leaf's help text. It also enforces two habits: commands that change state pass
--quiet, and commands that touch a project pass --project.

`gcloud help` needs no credentials, so this runs with an empty, temporary
gcloud configuration directory.

Usage: python3 tools/gcloud_lint.py [DIR ...]   (default: infra)
"""
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile

MUTATING_VERBS = {
    "create", "delete", "update", "enable", "disable", "link", "resize", "add-iam-policy-binding",
    "remove-iam-policy-binding", "configure-docker", "rm",
}
# Leaves that take the project as a positional argument, or don't touch a project at all.
NO_PROJECT_OK = ("auth ", "config ", "help", "components ", "version", "projects ", "billing ")
# Words that can come right before a command: shell keywords and this sample's helpers.
COMMAND_PREFIXES = {"", "run", "exists", "present", "if", "then", "do", "else", "elif", "!", "&&", "||", "|", ";", "time"}
CACHE_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".venv", "gcloud-help-cache")


def at_command_position(code, start):
    """True if the 'gcloud' at code[start:] is a command, not a word in a string or a for-list."""
    before = code[:start].rstrip()
    if before.endswith(("$(", "(", "`")):
        return True
    prev = before.split()[-1] if before.split() else ""
    if prev in COMMAND_PREFIXES:
        return True
    # run_masked "$secret" gcloud ...
    words_before = before.split()
    return len(words_before) >= 2 and words_before[-2] == "run_masked"


def gcloud_invocations(path):
    """Yield (line number, tokens after 'gcloud') for each gcloud call in a script."""
    with open(path, encoding="utf-8") as f:
        lines = f.readlines()
    i = 0
    while i < len(lines):
        start = i
        text = lines[i].rstrip("\n")
        while text.endswith("\\") and i + 1 < len(lines):
            i += 1
            text = text[:-1] + " " + lines[i].strip()
        i += 1
        code = text.split(" #", 1)[0] if not text.lstrip().startswith("#") else ""
        for m in re.finditer(r"(?<![\w.-])gcloud\s", code):
            if not at_command_position(code, m.start()):
                continue
            rest = code[m.end():]
            # Stop at the end of the command: a pipe, a subshell close, a redirect or a separator.
            rest = re.split(r"\s(?:\||&&|\|\||;)\s|\)\s*$|\s[12]?>", rest, maxsplit=1)[0]
            try:
                tokens = shlex.split(rest, posix=True)
            except ValueError:
                tokens = rest.split()
            yield start + 1, tokens


def words(tokens):
    out = []
    for t in tokens:
        if t.startswith("-") or "$" in t or "/" in t or "=" in t or "." in t or "@" in t or "[" in t:
            break
        out.append(t)
    return out


class Help:
    """`gcloud help` output per leaf, cached in .venv by gcloud version (help text only, no credentials)."""

    def __init__(self):
        self.cache = {}
        self.cfg = tempfile.mkdtemp(prefix="gcloud-lint-")
        self.env = dict(os.environ, CLOUDSDK_CONFIG=self.cfg, PAGER="cat", CLOUDSDK_CORE_DISABLE_PROMPTS="1")
        self.env.pop("CLOUDSDK_ACTIVE_CONFIG_NAME", None)
        self.disk = None
        if os.path.isdir(os.path.dirname(CACHE_DIR)):
            r = subprocess.run(["gcloud", "version", "--format=value(\"Google Cloud SDK\")"], env=self.env,
                               capture_output=True, text=True, timeout=120)
            version = r.stdout.strip()
            if r.returncode == 0 and version:
                self.disk = os.path.join(CACHE_DIR, version)
                os.makedirs(self.disk, exist_ok=True)

    def text(self, leaf):
        if leaf in self.cache:
            return self.cache[leaf]
        path = os.path.join(self.disk, leaf.replace(" ", "_") + ".txt") if self.disk else None
        if path and os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                body = f.read()
            self.cache[leaf] = body or None
            return self.cache[leaf]
        r = subprocess.run(["gcloud", "help", *leaf.split()], env=self.env, capture_output=True,
                           text=True, timeout=120)
        body = r.stdout if r.returncode == 0 and "NAME" in r.stdout else ""
        if path:
            with open(path, "w", encoding="utf-8") as f:
                f.write(body)
        self.cache[leaf] = body or None
        return self.cache[leaf]

    def leaf(self, ws):
        """The real leaf command for these words, read back from the help page's NAME line.

        `gcloud help` also accepts trailing positional words (a resource name), so the
        canonical command path comes from the help text, not from the words we passed.
        """
        for n in range(len(ws), 0, -1):
            candidate = " ".join(ws[:n])
            text = self.text(candidate)
            if not text or "COMMAND is one of the following" in text or "GROUP is one of" in text:
                continue
            m = re.search(r"^NAME\s*\n\s+gcloud (.+?) - ", text, re.MULTILINE)
            return (m.group(1).strip() if m else candidate), text
        return None, None

    def close(self):
        shutil.rmtree(self.cfg, ignore_errors=True)


def flag_names(tokens):
    for t in tokens:
        if t.startswith("--"):
            yield t.split("=", 1)[0]


def has_flag(text, flag):
    name = flag[2:]
    if name.startswith("no-") and re.search(r"--\[no-\]" + re.escape(name[3:]) + r"\b", text):
        return True
    return re.search(r"(?<![\w-])(--" + re.escape(name) + r"|--\[no-\]" + re.escape(name) + r")(?![\w-])", text) is not None


def main(argv):
    dirs = argv[1:] or ["infra"]
    scripts = []
    for d in dirs:
        for root, _, files in os.walk(d):
            scripts += [os.path.join(root, f) for f in files if f.endswith(".sh")]
    helper = Help()
    problems, checked, leaves = [], 0, set()
    try:
        for path in sorted(scripts):
            for lineno, tokens in gcloud_invocations(path):
                ws = words(tokens)
                if not ws:
                    continue
                checked += 1
                where = f"{path}:{lineno}"
                leaf, text = helper.leaf(ws)
                if not leaf:
                    problems.append(f"{where}: no gcloud command matches '{' '.join(ws)}'")
                    continue
                leaves.add(leaf)
                flags = list(flag_names(tokens))
                for flag in flags:
                    if not has_flag(text, flag):
                        problems.append(f"{where}: {flag} is not a flag of 'gcloud {leaf}'")
                verb = leaf.split()[-1]
                if verb in MUTATING_VERBS and "--quiet" not in flags and "-q" not in tokens:
                    problems.append(f"{where}: 'gcloud {leaf}' changes state but has no --quiet")
                if not leaf.startswith(NO_PROJECT_OK) and "--project" not in flags:
                    problems.append(f"{where}: 'gcloud {leaf}' has no explicit --project")
    finally:
        helper.close()
    for p in problems:
        print(p)
    print(f"gcloud lint: {checked} invocations, {len(leaves)} leaf commands checked with gcloud help, "
          f"{len(problems)} problem(s)")
    return 1 if problems else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
