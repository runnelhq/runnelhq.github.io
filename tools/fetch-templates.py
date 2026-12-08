#!/usr/bin/env python3
"""Holt den Katalog der Vorlagen (runnelhq/templates, ADR 0030) für das Kochbuch der Website.

Jede Vorlage des Katalogs ist ein Rezept im Kochbuch: tools/kochbuch.py erzeugt die Seiten aus
_src/templates/ (index.json, je Vorlage template.yaml, recipe.md und files/).

Das Skript lädt index.json, dann jede genannte Datei, prüft Größe und SHA-256 gegen index.json
sowie die Grenzen und Pfadregeln des Katalogs und ersetzt _src/templates/ erst danach als Ganzes.
Schlägt eine Prüfung fehl, bleibt alles, wie es war. Ein Tag oder Zweig wird vorher über die
GitHub-API auf einen Commit festgelegt, damit nicht zwei Stände gemischt werden; der Commit steht
in _src/templates/SOURCE.json.

Aufruf (ohne Abhängigkeiten, Python 3.9+):

  python3 tools/fetch-templates.py                     # Zweig main (später Tag v1, ADR 0030)
  python3 tools/fetch-templates.py v1                  # anderer Tag, Zweig oder Commit
  python3 tools/fetch-templates.py --local ../templates  # aus einem ausgecheckten Katalog
  python3 tools/kochbuch.py && python3 tools/build.py  # danach die Seiten erzeugen

--base-url ersetzt https://raw.githubusercontent.com/<repo>/<commit> (Spiegel, Tests).
"""
import argparse
import hashlib
import json
import re
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "_src"
TARGET = SRC / "templates"
REPO = "runnelhq/templates"
REF = "main"  # vorerst main; mit 1.0 der Tag v1 (ADR 0030)
TIMEOUT = 30

# Grenzen wie in ADR 0030 und der README des Katalogs
MAX_INDEX = 256 * 1024
MAX_FILE = 1024 * 1024
MAX_TEMPLATES = 200
MAX_FILES = 50
MAX_TEMPLATE_BYTES = 4 * 1024 * 1024
ID_RE = re.compile(r"^[a-z](?:[a-z0-9]|-(?=[a-z0-9])){0,39}$")
SEGMENT_RE = re.compile(r"^(?:[A-Za-z0-9._-]|\{name\})+$")
EXTENSIONS = (".yaml", ".yml", ".md", ".js")


class Fail(Exception):
    pass


def get(url, limit, accept="*/*"):
    req = urllib.request.Request(url, headers={"User-Agent": "runnel-website-fetch-templates", "Accept": accept})
    try:
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = r.read(limit + 1)
    except urllib.error.HTTPError as e:
        raise Fail(f"{url}: HTTP {e.code}") from None
    except urllib.error.URLError as e:
        raise Fail(f"{url}: {e.reason}") from None
    if len(data) > limit:
        raise Fail(f"{url}: larger than {limit} bytes")
    return data


def resolve(repo, ref):
    """Tag oder Zweig → vollständiger Commit (git ls-remote, ohne Anmeldung und ohne API-Limit)."""
    if re.fullmatch(r"[0-9a-f]{40}", ref):
        return ref
    try:
        out = subprocess.run(["git", "ls-remote", f"https://github.com/{repo}", ref, f"{ref}^{{}}"],
                             check=True, capture_output=True, text=True, timeout=TIMEOUT).stdout
    except (OSError, subprocess.SubprocessError) as e:
        raise Fail(f"git ls-remote {repo} {ref}: {e}") from None
    refs = dict(reversed(line.split("\t", 1)) for line in out.splitlines() if "\t" in line)
    for name in (f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}"):
        if re.fullmatch(r"[0-9a-f]{40}", refs.get(name, "")):
            return refs[name]
    raise Fail(f"{repo}: no tag or branch {ref!r}")


def check_path(tid, path):
    parts = path.split("/")
    if path.startswith("/") or any(p in ("", ".", "..") or p.startswith(".") or not SEGMENT_RE.match(p) for p in parts):
        raise Fail(f"{tid}: path {path!r} is not allowed")
    if path in ("template.yaml", "recipe.md"):
        return
    if parts[0] != "files" or len(parts) < 2 or not path.endswith(EXTENSIONS):
        raise Fail(f"{tid}: path {path!r} is not allowed")
    if path.endswith(".js") and parts[1] != "scripts":
        raise Fail(f"{tid}: {path!r}: .js only under scripts/")


def check_index(data):
    try:
        doc = json.loads(data)
    except ValueError as e:
        raise Fail(f"index.json: not valid JSON ({e})") from None
    if not isinstance(doc, dict) or doc.get("format") != 1 or not isinstance(doc.get("templates"), list):
        raise Fail("index.json: expected format 1 with a list of templates")
    temps = doc["templates"]
    if len(temps) > MAX_TEMPLATES:
        raise Fail(f"index.json: more than {MAX_TEMPLATES} templates")
    seen = set()
    for t in temps:
        tid = t.get("id")
        if not isinstance(tid, str) or not ID_RE.match(tid) or tid in seen:
            raise Fail(f"index.json: invalid or duplicate id {tid!r}")
        seen.add(tid)
        for key in ("name", "description", "kind", "minVersion"):
            if not isinstance(t.get(key), str) or not t[key]:
                raise Fail(f"{tid}: missing {key}")
        files = t.get("files")
        if not isinstance(files, list) or not files or len(files) > MAX_FILES:
            raise Fail(f"{tid}: needs 1 to {MAX_FILES} files")
        paths = [f.get("path") for f in files]
        if paths[:2] != ["template.yaml", "recipe.md"]:
            raise Fail(f"{tid}: files must start with template.yaml and recipe.md")
        if len({p.lower() for p in paths}) != len(paths):
            raise Fail(f"{tid}: duplicate paths")
        total = 0
        for f in files:
            check_path(tid, f["path"])
            size, sha = f.get("size"), f.get("sha256")
            if not isinstance(size, int) or not 0 <= size <= MAX_FILE or not re.fullmatch(r"[0-9a-f]{64}", str(sha)):
                raise Fail(f"{tid}: {f['path']}: invalid size or sha256")
            total += size
        if total > MAX_TEMPLATE_BYTES:
            raise Fail(f"{tid}: larger than {MAX_TEMPLATE_BYTES} bytes")
    return doc


def fetch(read_index, read_file):
    """Alle Dateien holen und prüfen; Ergebnis: index.json und {(id, path): bytes}."""
    raw = read_index()
    if len(raw) > MAX_INDEX:
        raise Fail(f"index.json: larger than {MAX_INDEX} bytes")
    doc = check_index(raw)
    out = {}
    for t in doc["templates"]:
        for f in t["files"]:
            data = read_file(t["id"], f["path"], f["size"])
            digest = hashlib.sha256(data).hexdigest()
            if len(data) != f["size"] or digest != f["sha256"]:
                raise Fail(f"{t['id']}/{f['path']}: size or SHA-256 does not match index.json")
            try:
                data.decode("utf-8")
            except UnicodeDecodeError:
                raise Fail(f"{t['id']}/{f['path']}: not UTF-8") from None
            out[(t["id"], f["path"])] = data
        print(f"  {t['id']}: {len(t['files'])} files ok")
    return raw, doc, out


def write(raw, files, source):
    """In einen temporären Ordner schreiben und dann _src/templates/ als Ganzes ersetzen."""
    tmp = Path(tempfile.mkdtemp(dir=SRC, prefix=".templates-"))
    try:
        (tmp / "index.json").write_bytes(raw)
        (tmp / "SOURCE.json").write_text(json.dumps(source, indent=2) + "\n", encoding="utf-8")
        for (tid, path), data in files.items():
            p = tmp / tid / path
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(data)
        old = None
        if TARGET.exists():
            old = SRC / f".templates-old-{tmp.name}"
            TARGET.rename(old)
        tmp.rename(TARGET)
        if old:
            shutil.rmtree(old)
    except BaseException:
        shutil.rmtree(tmp, ignore_errors=True)
        raise
    print(f"  wrote {TARGET.relative_to(ROOT)}/ ({len(files)} files)")


def main():
    p = argparse.ArgumentParser(description="Fetch the template catalog (runnelhq/templates) for the cookbook.")
    p.add_argument("ref", nargs="?", default=REF, help=f"tag, branch or commit (default {REF})")
    p.add_argument("--local", metavar="DIR", help="take the catalog from this checkout instead")
    p.add_argument("--repo", default=REPO, help=f"GitHub repository (default {REPO})")
    p.add_argument("--base-url", help="instead of https://raw.githubusercontent.com/<repo>/<commit>")
    a = p.parse_args()
    try:
        if a.local:
            base = Path(a.local)
            print(f"Local {base}")
            raw, doc, files = fetch(lambda: (base / "index.json").read_bytes()[:MAX_INDEX + 1],
                                    lambda tid, path, size: (base / tid / path).read_bytes()[:MAX_FILE + 1])
            source = {"repo": a.repo, "local": True}
        else:
            if a.base_url:
                url, commit = a.base_url.rstrip("/"), None
            else:
                commit = resolve(a.repo, a.ref)
                url = f"https://raw.githubusercontent.com/{a.repo}/{commit}"
            print(f"{a.repo}@{a.ref}" + (f" ({commit[:12]})" if commit else f" from {url}"))
            raw, doc, files = fetch(
                lambda: get(f"{url}/index.json", MAX_INDEX),
                lambda tid, path, size: get(f"{url}/{tid}/{urllib.parse.quote(path)}", min(size, MAX_FILE)))
            source = {"repo": a.repo, "ref": a.ref, "commit": commit}
        write(raw, files, source)
    except Fail as e:
        print(f"fetch-templates: {e}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
