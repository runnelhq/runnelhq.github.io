#!/usr/bin/env python3
"""Erzeugt die Rezeptseiten des Kochbuchs aus dem Katalog der Vorlagen (ADR 0030).

Jede Vorlage in _src/templates/ (geholt mit tools/fetch-templates.py) wird eine Seite
_src/guide-kochbuch-<id>.html: der Rahmen auf Deutsch und Englisch, das Rezept (recipe.md) auf
Englisch – Rezepte gibt es nur auf Englisch. {name} ist durch einen Beispielnamen ersetzt (die id
der Vorlage). Navigation und Übersicht liest tools/build.py aus _src/templates/index.json.

Neue oder geänderte Rezepte entstehen im Katalog (runnelhq/templates), nicht hier:

  python3 tools/fetch-templates.py && python3 tools/kochbuch.py && python3 tools/build.py

recipe.md nutzt nur den Teil von Markdown, den die Regeln des Katalogs vorsehen: Überschriften,
Absätze, Listen (ohne Verschachtelung), Tabellen, Codeblöcke und im Text `code`, **fett**,
*kursiv* und [Links](https://…). HTML im Rezept wird nicht übernommen, sondern als Text gezeigt.
"""
import html
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SRC = ROOT / "_src"
TEMPLATES = SRC / "templates"
CATALOG_URL = "https://github.com/runnelhq/templates"
# Seit Runnel 1.1 bietet der Editor die Vorlagen an (E32).
EDITOR = True
REF = "v1"  # aus _src/templates/SOURCE.json

PLACEHOLDER = re.compile(r"(?<!\{)\{name\}(?!\})")
KIND = {"solution": ("Lösung aus mehreren Dateien", "Solution of several files"),
        "workflow": ("Workflow", "Workflow"), "pipeline": ("Pipeline", "Pipeline")}
T = {
    "de": dict(eyebrow="Handbuch · Kochbuch", kind="Art", files="Dateien", source="Quelle",
               lang="Rezepte gibt es nur auf Englisch.",
               example="Die Dateien sind mit dem Beispielnamen <code>{n}</code> gezeigt; beim Übernehmen einen eigenen Namen wählen und überall ersetzen.",
               editor="Im Editor legt <em>New → From template…</em> im Explorer die Dateien mit einem eigenen Namen an und ergänzt fehlende Variablen in <code>project.yaml</code>; Trigger sind danach ausgeschaltet.",
               requires="Braucht", newer="Runnel {v} oder neuer",
               copy="Zum Übernehmen die Dateien unten in ein bestehendes Projekt kopieren – Pfade relativ zum Projektordner."),
    "en": dict(eyebrow="User guide · Cookbook", kind="Kind", files="Files", source="Source",
               lang="",
               example="The files are shown with the example name <code>{n}</code>; choose your own name when you take them over and replace it everywhere.",
               editor="In the editor, <em>New → From template…</em> in the explorer creates the files with a name of your choice and adds missing variables to <code>project.yaml</code>; triggers are switched off afterwards.",
               requires="Requires", newer="Runnel {v} or newer",
               copy="To take it over, copy the files below into an existing project – paths are relative to the project folder."),
}


# ---------- Markdown (Teilmenge der Rezepte) ----------
def inline(text):
    out, pos = [], 0
    for m in re.finditer(r"`([^`]+)`|\*\*(.+?)\*\*|(?<![\w*])\*(?!\s)(.+?)(?<!\s)\*(?![\w*])|\[([^\]]+)\]\((https://[^)\s]+)\)", text):
        out.append(html.escape(text[pos:m.start()], quote=False))
        if m.group(1) is not None:
            out.append(f"<code>{html.escape(m.group(1), quote=False)}</code>")
        elif m.group(2) is not None:
            out.append(f"<strong>{inline(m.group(2))}</strong>")
        elif m.group(3) is not None:
            out.append(f"<em>{inline(m.group(3))}</em>")
        else:
            out.append(f'<a href="{html.escape(m.group(5))}">{inline(m.group(4))}</a>')
        pos = m.end()
    out.append(html.escape(text[pos:], quote=False))
    return "".join(out)


def slug(text):
    return re.sub(r"[^a-z0-9]+", "-", re.sub(r"`", "", text.lower())).strip("-")


CODE_LANG = {"yaml": ("yaml", "YAML"), "yml": ("yaml", "YAML"), "js": ("text", "JavaScript"),
             "bash": ("bash", "Bash"), "powershell": ("bash", "PowerShell"), "text": ("text", "")}


def markdown(md, sfx):
    """recipe.md → (Titel, Einleitung, HTML der Abschnitte); h2 erhalten ids mit Suffix je Sprache."""
    lines = md.split("\n")
    title, lead, blocks = "", [], []
    i, para, seen_h2 = 0, [], False

    def flush():
        if para:
            text = inline(" ".join(s.strip() for s in para))
            if seen_h2 or lead:
                blocks.append(f"<p>{text}</p>")
            else:
                lead.append(text)
            para.clear()

    while i < len(lines):
        line = lines[i]
        if line.startswith("```"):
            flush()
            info = line[3:].strip().split()
            lang, label = CODE_LANG.get(info[0] if info else "text", ("text", ""))
            file = next((x[5:] for x in info[1:] if x.startswith("file=")), None)
            body = []
            i += 1
            while i < len(lines) and not lines[i].startswith("```"):
                body.append(lines[i])
                i += 1
            caption = html.escape(file or label)
            blocks.append(f'<pre><code class="lang-{lang}"' + (f' data-caption="{caption}"' if caption else "")
                          + f'>{html.escape(chr(10).join(body), quote=False)}</code></pre>')
        elif m := re.match(r"(#{1,3}) (.*)", line):
            flush()
            level, text = len(m.group(1)), m.group(2).strip()
            if level == 1:
                title = text
            elif level == 2:
                seen_h2 = True
                blocks.append(f'<h2 id="{slug(text)}{sfx}">{inline(text)}</h2>')
            else:
                blocks.append(f"<h3>{inline(text)}</h3>")
        elif re.match(r"(\d+\.|[-*]) ", line):
            flush()
            ordered = line[0].isdigit()
            items = []
            while i < len(lines) and (re.match(r"(\d+\.|[-*]) ", lines[i]) or (lines[i].startswith(" ") and lines[i].strip())):
                if re.match(r"(\d+\.|[-*]) ", lines[i]):
                    items.append(re.sub(r"^(\d+\.|[-*]) ", "", lines[i]).strip())
                else:
                    items[-1] += " " + lines[i].strip()
                i += 1
            tag = "ol" if ordered else "ul"
            blocks.append(f"<{tag}>" + "".join(f"<li>{inline(x)}</li>" for x in items) + f"</{tag}>")
            continue
        elif line.startswith("|"):
            flush()
            rows = []
            while i < len(lines) and lines[i].startswith("|"):
                rows.append([c.strip() for c in lines[i].strip().strip("|").split("|")])
                i += 1
            head, body = rows[0], [r for r in rows[1:] if not all(re.fullmatch(r":?-+:?", c) for c in r)]
            blocks.append('<div class="table-scroll"><table class="doc-table"><thead><tr>'
                          + "".join(f"<th>{inline(c)}</th>" for c in head) + "</tr></thead><tbody>"
                          + "".join("<tr>" + "".join(f"<td>{inline(c)}</td>" for c in r) + "</tr>" for r in body)
                          + "</tbody></table></div>")
            continue
        elif not line.strip():
            flush()
        else:
            para.append(line)
        i += 1
    flush()
    return title, " ".join(lead), blocks


# ---------- Seiten ----------
def min_version(t):
    """Mindestversion ab 1.1 als „1.1“; ältere (Vorabversionen, 1.0) nennt die Seite nicht."""
    m = re.fullmatch(r"v?(\d+)\.(\d+)\.\d+(?:-.*)?", t.get("minVersion", ""))
    if not m or (int(m.group(1)), int(m.group(2))) < (1, 1):
        return ""
    return f"{m.group(1)}.{m.group(2)}"


def article(t, title, lead, blocks, lang):
    s, i = T[lang], 0 if lang == "de" else 1
    n = t["id"]
    hint = [s["example"].format(n=n), s["editor"] if EDITOR else s["copy"]]
    if s["lang"]:
        hint.insert(0, s["lang"])
    o = [f'<article class="prose" data-lang-block="{lang}" lang="{lang}">',
         f'<p class="docs-eyebrow">{s["eyebrow"]}</p>',
         f'<h1 lang="en">{inline(title)}</h1>',
         f'<p class="docs-lead" lang="en">{lead}</p>',
         f'<dl class="recipe-meta"><dt>{s["kind"]}</dt><dd>{KIND.get(t["kind"], (t["kind"], t["kind"]))[i]}</dd>'
         f'<dt>{s["source"]}</dt><dd><a href="{CATALOG_URL}/tree/{REF}/{n}"><code>runnelhq/templates/{n}</code></a></dd>'
         + (f'<dt>{s["requires"]}</dt><dd>{s["newer"].format(v=v)}</dd>' if (v := min_version(t)) else "") + '</dl>',
         f'<div class="callout"><p>{" ".join(hint)}</p></div>',
         '<div lang="en">', *blocks, '</div>', '</article>']
    return "\n          ".join(o)


def page(t, md):
    md = PLACEHOLDER.sub(t["id"], md)
    title, lead, blocks_de = markdown(md, "")
    _, _, blocks_en = markdown(md, "-en")
    plain = html.unescape(re.sub(r"<[^>]+>", "", lead))
    meta = {"out": f"handbuch/kochbuch-{t['id']}.html", "section": "guide",
            "title": {"de": f"Kochbuch: {title}", "en": f"Cookbook: {title}"},
            "description": {"de": plain, "en": plain}, "nav": "handbuch/", "main_class": "docs-page"}
    return (f"<!-- {json.dumps(meta, ensure_ascii=False, indent=2)} -->\n"
            f"<!-- Erzeugt von tools/kochbuch.py aus _src/templates/{t['id']}/recipe.md – nicht von Hand bearbeiten. -->\n"
            '    <div class="wrap docs-layout">\n      {{sidebar}}\n\n      <div class="docs-content">\n'
            f"          {article(t, title, lead, blocks_de, 'de')}\n\n          {article(t, title, lead, blocks_en, 'en')}\n"
            "      </div>\n    </div>\n")


def main():
    index = TEMPLATES / "index.json"
    if not index.exists():
        sys.exit("kochbuch: _src/templates/index.json fehlt – zuerst tools/fetch-templates.py")
    global REF
    source = json.loads((TEMPLATES / "SOURCE.json").read_text(encoding="utf-8"))
    REF = source.get("ref") or "v1"
    temps = json.loads(index.read_text(encoding="utf-8"))["templates"]
    keep = {f"guide-kochbuch-{t['id']}.html" for t in temps}
    for old in SRC.glob("guide-kochbuch-*.html"):
        if old.name not in keep:
            old.unlink()
            out = ROOT / "handbuch" / old.name.replace("guide-", "")
            if out.exists():
                out.unlink()
            print(f"  removed {old.name}")
    for t in temps:
        md = (TEMPLATES / t["id"] / "recipe.md").read_text(encoding="utf-8")
        (SRC / f"guide-kochbuch-{t['id']}.html").write_text(page(t, md), encoding="utf-8")
    print(f"kochbuch: {len(temps)} recipes")


if __name__ == "__main__":
    main()
