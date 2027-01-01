#!/usr/bin/env python3
# Author: David M. Anderson
# Built with AI assistance (Claude, Anthropic)
"""cleave - Bake an Axe-rendered document into one self-contained HTML file.

Usage:
  cleave <input.{csv,tsv,md,markdown,ics,ical,toml,dclg,diff,patch}> [output.html]
         [--slides | --view doc|slides] [--brand brand.css] [--name LABEL]
  cleave <page.{html,htm}> [output.html] [--root DIR] [--strict]

Produces a single portable .html with the document and only the assets that
format needs inlined, so the recipient can open it straight from disk
(file://) with no server and no internet -- the Axe viewer renders it in
place. This is the ship-it counterpart to the live viewer, which needs an
HTTP server because it fetch()es the document (browsers block fetch() of
local files).

cleave inlines the Axe viewer, so it needs the Axe assets at run time. See
axe_root() for where it looks for them.

An .html page is its own template instead: cleave inlines the stylesheets,
scripts, images and fonts it references from disk and needs no Axe assets.
It never fetches anything; remote references stay and are reported.
"""
import argparse
import base64
import html as htmllib
import mimetypes
import os
import re
import sys
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urlsplit

PACKAGED_ROOT = Path("/usr/share/cleave")

# Every Axe file cleave reads, relative to the Axe root. This is the list the
# Debian packaging installs into /usr/share/cleave — packaging/build-deb.sh
# reads it from here rather than keeping its own copy, so a newly inlined asset
# cannot ship in the tool and go missing from the package. Teach cleave to
# inline something new, and add it here in the same edit. HTML mode is the
# exception: it inlines only what the page itself references, never Axe files.
ASSETS = (
    "view/index.html",
    "axe.css",
    "default.css",
    "calendar.css",
    "calendar.js",
    "toml.js",
    "theme.js",
    "dependencies/marked.min.js",
    "dependencies/purify.min.js",
)


def axe_root():
    """Locate the Axe assets cleave inlines.

    Three candidates, each proved by the same probe rather than assumed, so a
    candidate that exists but is not an Axe tree falls through instead of
    half-working:

      1. $AXE_ROOT, when set. An explicit override always wins.
      2. cleave's own grandparent -- cli/ -> repo root. This is a checkout,
         and it is checked BEFORE the packaged copy on purpose: running
         cleave from a working tree should bake that tree's viewer, not
         whatever version happens to be installed system-wide.
      3. /usr/share/cleave, the assets the Debian package ships as its own
         private data. Reached when cleave is /usr/bin/cleave, whose
         grandparent is /usr and holds no viewer.
    """
    env = os.environ.get("AXE_ROOT")
    if env:
        return Path(env).expanduser()
    for candidate in (Path(__file__).resolve().parent.parent, PACKAGED_ROOT):
        if (candidate / "view" / "index.html").is_file():
            return candidate
    return PACKAGED_ROOT   # nothing found; the template check below reports it


AXE_ROOT = axe_root()
TEMPLATE = AXE_ROOT / "view" / "index.html"

# Exact asset references in the template, with their 4-space indentation.
I = "    "
LINK_DEFAULT = I + '<link rel="stylesheet" href="../default.css">'
LINK_BRAND = I + '<link rel="stylesheet" href="../../brand.css"><!-- site brand (sibling of axe/); overrides default, 404s harmlessly when absent -->'
LINK_AXE = I + '<link rel="stylesheet" href="../axe.css">'
LINK_CALCSS = I + '<link rel="stylesheet" href="../calendar.css">'
SRC_MARKED = I + '<script src="../dependencies/marked.min.js"></script>'
SRC_PURIFY = I + '<script src="../dependencies/purify.min.js"></script>'
SRC_CALJS = I + '<script src="../calendar.js"></script>'
SRC_TOMLJS = I + '<script src="../toml.js"></script>'
SRC_THEME = I + '<script src="../theme.js"></script>'

# Which assets each format actually uses (mirrors the viewer's renderers).
NEEDS = {
    "csv":      {"marked": False, "purify": False, "calendar": False, "toml": False},
    "tsv":      {"marked": False, "purify": False, "calendar": False, "toml": False},
    "md":       {"marked": True,  "purify": True,  "calendar": False, "toml": False},
    "markdown": {"marked": True,  "purify": True,  "calendar": False, "toml": False},
    "ics":      {"marked": False, "purify": False, "calendar": True,  "toml": False},
    "ical":     {"marked": False, "purify": False, "calendar": True,  "toml": False},
    # TOML needs no sanitizer: the parser yields data, and the renderer
    # builds nodes with textContent rather than markup, so a document
    # never contributes HTML to inline away.
    "toml":     {"marked": False, "purify": False, "calendar": False, "toml": True},
    # DocLang needs nothing extra either: the browser's own XML parser reads
    # it and the renderer builds nodes, never markup. Pictures referenced by
    # relative path resolve beside the baked file, so bake next to assets/.
    "dclg":     {"marked": False, "purify": False, "calendar": False, "toml": False},
    "diff":     {"marked": False, "purify": False, "calendar": False, "toml": False},
    "patch":    {"marked": False, "purify": False, "calendar": False, "toml": False},
}


def read(path):
    return path.read_text(encoding="utf-8")


def style_block(css):
    return I + "<style>\n" + css + "\n" + I + "</style>"


def script_block(js, label):
    if "</script" in js.lower():
        sys.exit(f"Error: {label} contains a literal </script and can't be inlined safely.")
    return I + "<script>\n" + js + "\n" + I + "</script>"


def rcdata_escape(text):
    # Inside a <textarea> (RCDATA) only & and < are significant.
    return text.replace("&", "&amp;").replace("<", "&lt;")


def attr_escape(text):
    return (text.replace("&", "&amp;").replace('"', "&quot;")
                .replace("<", "&lt;").replace(">", "&gt;"))


# --- HTML mode ---------------------------------------------------------------

HTML_EXTS = ("html", "htm")

# Python builds disagree on these, or lack them.
MIME_TYPES = {".woff2": "font/woff2", ".svg": "image/svg+xml", ".js": "text/javascript"}

NAVIGATION = {"a", "area", "form", "iframe"}
LEFTOVER_ATTRS = ("src", "poster", "data", "href")

CSS_COMMENT = re.compile(r"/\*.*?\*/", re.S)
CSS_REF = re.compile(
    r"""@import\s+(?:url\(\s*(?:"(?P<iq>[^"]*)"|'(?P<is>[^']*)'|(?P<iu>[^)\s]*))\s*\)"""
    r"""|"(?P<sq>[^"]*)"|'(?P<ss>[^']*)')\s*(?P<cond>[^;]*);"""
    r"""|url\(\s*(?:"(?P<uq>[^"]*)"|'(?P<us>[^']*)'|(?P<uu>[^)\s]*))\s*\)"""
    r"""|@charset\s+"[^"]*"\s*;""",
    re.I)


def attr_pattern(name):
    return re.compile(r"""\s%s\s*=\s*("[^"]*"|'[^']*'|[^\s>]+)""" % name, re.I)


def set_attr(tag, name, value):
    return attr_pattern(name).sub(lambda m: f' {name}="{value}"', tag, count=1)


def drop_attr(tag, name):
    return attr_pattern(name).sub("", tag, count=1)


def is_remote(ref):
    return ref.startswith("//") or urlsplit(ref).scheme in ("http", "https")


def is_local(ref):
    """Whether a reference names a file on disk (whether or not it exists)."""
    ref = (ref or "").strip()
    scheme = urlsplit(ref).scheme
    return bool(ref) and not ref.startswith(("#", "//")) and scheme in ("", "file")


def with_hoisted(css, hoisted):
    return "\n".join(hoisted + [css]) if hoisted else css


def human_size(n):
    return f"{n} B" if n < 1024 else f"{n / 1024:.0f} KB"


class Baker:
    """Resolves and inlines the local references of one page."""

    def __init__(self, page, root):
        self.page = page.resolve()
        self.root = root.resolve() if root else None
        self.warnings = []
        self.notes = []
        self.inlined = {}

    def warn(self, message):
        if message not in self.warnings:
            self.warnings.append(message)

    def record(self, path):
        self.inlined.setdefault(path, path.stat().st_size)

    def local(self, ref, base_dir):
        """The file a reference names, or None, with a warning, when it can't be inlined."""
        ref = (ref or "").strip()
        if is_remote(ref):
            self.warn(f"remote, left in place: {ref}")
            return None
        if not is_local(ref):
            return None
        parts = urlsplit(ref)
        path = unquote(parts.path)
        if parts.scheme == "file":
            target = Path(path)
        elif path.startswith("/"):
            if not self.root:
                self.warn(f"root-relative, pass --root to inline: {ref}")
                return None
            target = self.root / path.lstrip("/")
        else:
            target = base_dir / path
        target = target.resolve()
        if not target.is_file():
            self.warn(f"missing file, left in place: {ref}")
            return None
        return target

    def data_uri(self, path):
        mime = MIME_TYPES.get(path.suffix.lower()) or mimetypes.guess_type(path.name)[0]
        if not mime:
            mime = "application/octet-stream"
            self.warn(f"unknown file type, inlined as {mime}: {path}")
        self.record(path)
        return f"data:{mime};base64," + base64.b64encode(path.read_bytes()).decode("ascii")

    def stylesheet(self, path, chain=()):
        """A stylesheet flattened, and the remote @imports it carries for hoisting."""
        if path in chain:
            cycle = " -> ".join(p.name for p in (*chain, path))
            sys.exit(f"Error: @import cycle: {cycle}")
        text = path.read_text(encoding="utf-8-sig")
        if "</style" in text.lower():
            sys.exit(f"Error: {path} contains a literal </style and can't be inlined safely.")
        self.record(path)
        return self.css(text, path.parent, (*chain, path))

    def css(self, text, base_dir, chain=()):
        hoisted = []

        def rewrite(m):
            if m.group(0)[:8].lower() == "@charset":
                return ""
            imported = m.group("iq", "is", "iu", "sq", "ss")
            if any(g is not None for g in imported):
                ref = next(g for g in imported if g is not None)
                cond = m.group("cond").strip()
                if is_remote(ref):
                    self.warn(f"remote, left in place: {ref}")
                    hoisted.append(m.group(0))
                    return ""
                path = self.local(ref, base_dir)
                if path is None:
                    return m.group(0)
                if re.search(r"\b(layer|supports)\s*\(", cond, re.I):
                    self.warn(f"@import with layer() or supports() not inlined: {ref}")
                    return m.group(0)
                inner, inner_hoisted = self.stylesheet(path, chain)
                hoisted.extend(inner_hoisted)
                return f"@media {cond} {{\n{inner}\n}}" if cond else inner
            ref = next(g for g in m.group("uq", "us", "uu") if g is not None)
            path = self.local(ref, base_dir)
            return f"url({self.data_uri(path)})" if path else m.group(0)

        parts, pos = [], 0
        for comment in CSS_COMMENT.finditer(text):
            parts.append(CSS_REF.sub(rewrite, text[pos:comment.start()]))
            parts.append(comment.group(0))
            pos = comment.end()
        parts.append(CSS_REF.sub(rewrite, text[pos:]))
        return "".join(parts), hoisted

    def style_block(self, text, base_dir):
        css = with_hoisted(*self.css(text, base_dir))
        if "</style" in css.lower():
            sys.exit("Error: a <style> block contains a literal </style and can't be inlined safely.")
        return css


class PageScanner(HTMLParser):
    """Collects (start, end, replacement) edits for one page's references."""

    def __init__(self, baker, text):
        super().__init__(convert_charrefs=False)
        self.baker = baker
        self.base_dir = baker.page.parent
        self.text = text
        self.line_starts = [0] + [m.end() for m in re.finditer("\n", text)]
        self.edits = []
        self.picture_depth = 0
        self.style_open = None

    def position(self):
        line, col = self.getpos()
        return self.line_starts[line - 1] + col

    def handle_starttag(self, tag, attrs):
        self.tag(tag, dict(attrs), self.get_starttag_text())

    def handle_startendtag(self, tag, attrs):
        self.tag(tag, dict(attrs), self.get_starttag_text())

    def handle_endtag(self, tag):
        if tag == "picture":
            self.picture_depth -= 1
        elif tag == "style" and self.style_open is not None:
            start, end = self.style_open, self.position()
            css = self.baker.style_block(self.text[start:end], self.base_dir)
            self.edits.append((start, end, css))
            self.style_open = None

    def tag(self, tag, attrs, raw):
        b, start = self.baker, self.position()
        new, attempted = raw, set()
        if tag == "base" and "href" in attrs:
            sys.exit("Error: the page has a <base href>, which cleave does not resolve. Remove it before baking.")
        if tag == "picture":
            self.picture_depth += 1
        if tag == "style":
            self.style_open = start + len(raw)
        if "style" in attrs:
            new = attr_pattern("style").sub(
                lambda m: m.group(0)[:m.start(1) - m.start(0)] + self.restyle(m.group(1)), new, count=1)

        rel = (attrs.get("rel") or "").lower().split()
        sheet = "stylesheet" in rel and "alternate" not in rel
        icon = any(r.endswith("icon") for r in rel)
        if tag == "link" and attrs.get("href") and (sheet or icon):
            attempted.add("href")
            path = b.local(attrs["href"], self.base_dir)
            if path and sheet:
                media = attrs.get("media")
                media_attr = f' media="{htmllib.escape(media)}"' if media else ""
                css = with_hoisted(*b.stylesheet(path))
                self.edits.append((start, start + len(raw), f"<style{media_attr}>\n{css}\n</style>"))
                return
            if path:
                new = set_attr(new, "href", b.data_uri(path))
        elif tag == "script" and attrs.get("src"):
            attempted.add("src")
            path = b.local(attrs["src"], self.base_dir)
            if path:
                module = (attrs.get("type") or "").lower() == "module"
                if module and re.search(r"\bimport\b", path.read_text(encoding="utf-8", errors="replace")):
                    b.warn(f"module script with its own imports, which won't resolve once inlined: {attrs['src']}")
                new = set_attr(new, "src", b.data_uri(path))
        elif tag == "img" and attrs.get("src"):
            attempted.add("src")
            path = b.local(attrs["src"], self.base_dir)
            if path:
                new = set_attr(new, "src", b.data_uri(path))
                if self.has_local_candidate(attrs.get("srcset")):
                    new = drop_attr(drop_attr(new, "srcset"), "sizes")
                    b.notes.append(f"dropped local srcset on <img src=\"{attrs['src']}\">")
        elif tag == "source" and self.picture_depth and self.has_local_candidate(attrs.get("srcset")):
            b.notes.append(f"removed <source srcset=\"{attrs['srcset']}\"> so the inlined <img> shows")
            self.edits.append((start, start + len(raw), ""))
            return

        for candidate in (attrs.get("srcset") or "").split(","):
            if candidate.strip() and is_remote(candidate.split()[0]):
                b.warn(f"remote, left in place: {candidate.split()[0]}")
        if tag not in NAVIGATION:
            for name in LEFTOVER_ATTRS:
                if name not in attempted and is_local(attrs.get(name)):
                    b.warn(f"local reference not inlined: <{tag} {name}=\"{attrs[name]}\">")
        if new != raw:
            self.edits.append((start, start + len(raw), new))

    def restyle(self, quoted):
        quote = quoted[0] if quoted[0] in "\"'" else ""
        value = quoted[1:-1] if quote else quoted
        return f"{quote}{self.baker.css(value, self.base_dir)[0]}{quote}"

    def has_local_candidate(self, srcset):
        return any(is_local(c.split()[0]) for c in (srcset or "").split(",") if c.strip())


def apply_edits(text, edits):
    for start, end, replacement in sorted(edits, reverse=True):
        if not replacement:
            line_start = text.rfind("\n", 0, start) + 1
            line_end = text.find("\n", end)
            line_end = len(text) if line_end < 0 else line_end + 1
            if not text[line_start:start].strip() and not text[end:line_end].strip():
                start, end = line_start, line_end
        text = text[:start] + replacement + text[end:]
    return text


def html_mode(src, args):
    for flag, given in (("--brand", args.brand), ("--name", args.name),
                        ("--view/--slides", args.slides or args.view != "auto")):
        if given:
            print(f"Note: {flag} only applies to the viewer formats; ignoring for .html.", file=sys.stderr)
    out = Path(args.output) if args.output else src.with_name(src.stem + ".standalone.html")
    if out.resolve() == src.resolve():
        sys.exit(f"Error: the output would overwrite the input: {src}")

    baker = Baker(src, Path(args.root) if args.root else None)
    text = src.read_text(encoding="utf-8-sig")
    print(f"Baking {src}  ({human_size(src.stat().st_size)})", file=sys.stderr)
    scanner = PageScanner(baker, text)
    scanner.feed(text)
    scanner.close()
    html = apply_edits(text, scanner.edits)

    for path, size in baker.inlined.items():
        print(f"  inlined  {os.path.relpath(path, baker.page.parent)}  ({human_size(size)})", file=sys.stderr)
    for message in baker.notes:
        print(f"Note: {message}", file=sys.stderr)
    for message in baker.warnings:
        print(f"Warning: {message}", file=sys.stderr)
    if args.strict and baker.warnings:
        sys.exit(f"Error: {len(baker.warnings)} reference(s) could not be inlined (--strict); nothing written.")

    out.write_text(html, encoding="utf-8")
    kb = len(html.encode("utf-8")) / 1024
    state = (f"not fully self-contained, {len(baker.warnings)} warning(s)"
             if baker.warnings else "self-contained")
    print(f"Wrote: {out}  ({kb:.0f} KB, {state})")


def version():
    """The version of the Axe cleave inlines, which is cleave's own."""
    try:
        stamp = re.search(r'--axe-version: "([^"]*)"', (AXE_ROOT / "axe.css").read_text("utf-8"))
    except OSError:
        stamp = None
    return stamp.group(1) if stamp else "unknown"


def main():
    ap = argparse.ArgumentParser(prog="cleave",
                                 description="Bake an Axe document into a self-contained HTML file.")
    ap.add_argument("-V", "--version", action="version", version=f"cleave {version()}")
    ap.add_argument("input", help="input .csv/.tsv/.md/.markdown/.ics/.ical/.toml/.dclg/.diff/.patch, or an .html/.htm page")
    ap.add_argument("output", nargs="?",
                    help="output .html (default: input name with .html; <name>.standalone.html for a page)")
    ap.add_argument("--view", choices=["auto", "doc", "slides"], default="auto",
                    help="Markdown render mode (default: auto -- frontmatter/default decides)")
    ap.add_argument("--slides", action="store_true", help="shorthand for --view slides")
    ap.add_argument("--brand", help="a brand.css to inline (overrides the default palette)")
    ap.add_argument("--name", help="filename label shown in the viewer (default: input basename)")
    ap.add_argument("--root", help="for a page: the directory /root-relative references resolve against")
    ap.add_argument("--strict", action="store_true",
                    help="for a page: fail, writing nothing, if any reference can't be inlined")
    args = ap.parse_args()

    src = Path(args.input)
    if not src.is_file():
        sys.exit(f"Error: file not found: {src}")
    ext = src.suffix.lstrip(".").lower()
    if ext in HTML_EXTS:
        return html_mode(src, args)
    if ext not in NEEDS:
        sys.exit(f"Error: unsupported type '.{ext}'. Use csv, tsv, md, markdown, ics, ical, toml, dclg, diff, patch, html, or htm.")
    for flag, given in (("--root", args.root), ("--strict", args.strict)):
        if given:
            print(f"Note: {flag} only applies to .html pages; ignoring for .{ext}.", file=sys.stderr)
    if not TEMPLATE.is_file():
        sys.exit(f"Error: viewer template not found at {TEMPLATE}\n"
                 f"cleave needs the Axe assets to inline. Install the cleave "
                 f"package, run it from an Axe checkout, or set AXE_ROOT to one.")

    view = "slides" if args.slides else args.view
    if view != "auto" and ext not in ("md", "markdown"):
        print(f"Note: --view/--slides only applies to Markdown; ignoring for .{ext}.", file=sys.stderr)
        view = "auto"

    needs = NEEDS[ext]
    html = read(TEMPLATE)

    # 1. Inject the document right after <body>, before any script runs, on the
    #    pristine template (so we never match inlined library code by accident).
    name = args.name or src.name
    view_attr = f' data-view="{view}"' if view in ("doc", "slides") else ""
    embed = (f'<textarea id="axe-embed" hidden data-ext="{ext}" '
             f'data-name="{attr_escape(name)}"{view_attr}>\n'
             f'{rcdata_escape(read(src))}</textarea>')
    if "<body>\n" not in html:
        sys.exit("Error: couldn't find <body> in the template (template drift).")
    html = html.replace("<body>\n", "<body>\n" + embed + "\n", 1)

    # 2. Inline the assets this format uses; drop the rest (including the
    #    harmless brand.css 404 link when no --brand is given).
    repl = {
        LINK_DEFAULT: style_block(read(AXE_ROOT / "default.css")),
        LINK_AXE:     style_block(read(AXE_ROOT / "axe.css")),
        LINK_BRAND:   style_block(read(Path(args.brand))) if args.brand else "",
        LINK_CALCSS:  style_block(read(AXE_ROOT / "calendar.css")) if needs["calendar"] else "",
        SRC_MARKED:   script_block(read(AXE_ROOT / "dependencies" / "marked.min.js"), "marked.min.js") if needs["marked"] else "",
        SRC_PURIFY:   script_block(read(AXE_ROOT / "dependencies" / "purify.min.js"), "purify.min.js") if needs["purify"] else "",
        SRC_CALJS:    script_block(read(AXE_ROOT / "calendar.js"), "calendar.js") if needs["calendar"] else "",
        SRC_TOMLJS:   script_block(read(AXE_ROOT / "toml.js"), "toml.js") if needs["toml"] else "",
        SRC_THEME:    script_block(read(AXE_ROOT / "theme.js"), "theme.js"),
    }
    for tag, replacement in repl.items():
        if tag not in html:
            sys.exit(f"Error: template drift -- expected to find:\n  {tag}")
        target = tag + "\n"
        html = html.replace(target, (replacement + "\n") if replacement else "", 1)

    out = Path(args.output) if args.output else src.with_suffix(".html")
    out.write_text(html, encoding="utf-8")
    kb = len(html.encode("utf-8")) / 1024
    print(f"Wrote: {out}  ({kb:.0f} KB, self-contained)")


if __name__ == "__main__":
    main()
