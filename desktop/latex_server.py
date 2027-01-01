"""Grove's built-in LaTeX PDF server — one FastMCP stdio server, run by the
.venv-mcp interpreter, completely local: no network, no shell escape, no
external files. Compilation happens only inside a bubblewrap sandbox.
"""
import base64
import difflib
import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from urllib.parse import quote

from latex_sandbox import CompileFailed, compile_latex

PROBE_PACKAGES = ("amsmath amssymb mathtools geometry booktabs tabularx tabularray multirow "
                  "longtable enumitem graphicx xcolor siunitx physics tikz circuitikz tikz-timing "
                  "karnaugh-map pgfplots tkz-euclide tikz-3dplot tikz-cd forest venndiagram bytefield "
                  "chemfig mhchem algorithm2e algpseudocode listings bussproofs tcolorbox hyperref "
                  "fancyhdr").split()

MAX_SOURCE = 60000
PASS_BUDGET = 12  # seconds for both passes together
DRAFT = Path.home() / ".cache" / "grove" / "latex-draft.json"  # the source edit_pdf changes


def present_packages():
    out = []
    probe = shutil.which("kpsewhich")
    if not probe:
        return out
    for name in PROBE_PACKAGES:
        try:
            result = subprocess.run([probe, name + ".sty"], capture_output=True, text=True, timeout=5)
            if result.stdout.strip():
                out.append(name)
        except Exception:
            continue
    return out


PACKAGES = present_packages()

DESCRIPTION = (
    "Create a PDF document with LaTeX on this computer. No internet access. "
    "For text, questions and answers use a plain article with no packages. "
    "Follow the requested layout. For a separate answer-key page use \\newpage. "
    "Use distinct titles for separate PDFs. "
    "source must be the COMPLETE pdflatex document including \\documentclass, "
    "\\begin{document} and \\end{document}. No external files or images: everything must be inside "
    "the source. title is optional (the document's \\title{...} or 'Document' is used). No shell escape. "
    "If the compile fails, fix the source with edit_pdf instead of sending it again. "
    "For advanced features import only the specific packages needed from this optional list: "
    + (", ".join(PACKAGES) or "none") + ". Never copy the package list into the source."
)
EDIT_DESCRIPTION = (
    "Change the document from the last create_pdf call without sending it again, then compile it and "
    "make the PDF. find is replaced with replace. find must be copied exactly from the source and match "
    "only one place; a compile error shows the lines it is about. Use it to fix compile errors and "
    "to make small changes the learner asks for.")


def near(line, stop, width=200):
    """line, or for a long one the width characters that end a little after column stop."""
    if len(line) <= width:
        return line
    start = max(0, min(stop - width + 60, len(line) - width))
    return ("..." if start else "") + line[start:start + width] + ("..." if start + width < len(line) else "")


def stop_column(line, error):
    """Where pdflatex stopped in line, from its "l.N ...text before the error" context."""
    return next((line.find(t) + len(t) for t in re.findall(r"^l\.\d+ (?:\.\.\.)?(.{8,})$", error, re.M)
                 if t in line), 0)


def source_lines(source, error):
    """The source lines the error names, numbered, so the model can copy find from them."""
    lines = source.splitlines()
    shown = []
    for number in sorted({int(n) for n in re.findall(r"main\.tex:(\d+):", error)})[:3]:
        shown += [i for i in range(max(1, number - 1), min(len(lines), number + 1) + 1) if i not in shown]
    if not shown:
        return ""
    return ("\nSource lines (number | text):\n" + "\n".join(f"{i} | {near(lines[i - 1], stop_column(lines[i - 1], error))}" for i in shown)
            + "\nCall edit_pdf now to fix it: find = the wrong text copied from a line above (without the "
              "number), replace = the corrected text. Do not write the fix in your reply.")


def compile_pdf(source):
    """Compile inside the bubblewrap sandbox (see latex_sandbox). Returns
    (pdf_bytes, info) or raises CompileFailed with a sanitized message."""
    outcome = compile_latex(source, passes=2, budget=PASS_BUDGET)
    if outcome["error"] or outcome["pdf"] is None:
        error = outcome["error"] or "The compile failed."
        hint = ""
        if "no line here to end" in error.lower():
            # small models emit \\ for visual line breaks, which pdflatex only
            # accepts inside tables and math: name the actual mistake so the
            # next attempt can fix it instead of rewording blindly
            hint = (" Hint: this usually means '\\\\' was used to start a new line in normal text. "
                    "LaTeX does not work like markdown: separate paragraphs with a blank line, "
                    "use \\\\ only inside tabular rows or math, and never at the start of a line.")
        unknown = re.search(r"Undefined control sequence\.\s+l\.\d+ .*?(\\[A-Za-z@]+)\s*$", error, re.M)
        if unknown:
            hint = (f" Hint: LaTeX does not know {unknown[1]}. Add the \\usepackage that defines it, "
                    "or write it another way.")
        raise CompileFailed(error + hint + source_lines(source, error))
    return outcome["pdf"], {"pages": outcome["pages"], "overfull": outcome["overfull"]}


def edited(source, find, replace):
    """source with its one find replaced, or ValueError saying how find failed to match."""
    if not find.strip():
        raise ValueError("find must be text copied from the document.")
    if find not in source:  # small models misremember spacing: match ignoring whitespace runs
        loose = list(re.finditer(r"\s*".join(map(re.escape, find.split())), source))
        if len(loose) == 1:
            find = loose[0][0]
    lines = source.splitlines()
    starts = [m.start() for m in re.finditer("(?=" + re.escape(find) + ")", source)]  # overlapping ones too
    count = len(starts)
    if count > 1:
        where = sorted({source.count("\n", 0, start) + 1 for start in starts})
        raise ValueError(f"find matches {count} places (lines {', '.join(map(str, where[:8]))}). "
                         "Copy a longer piece of text so it matches only the place to change.")
    if not count:
        match = difflib.SequenceMatcher(None, source, find, autojunk=False).find_longest_match()
        line = source.count("\n", 0, match.a) + 1
        column = match.a - (source.rfind("\n", 0, match.a) + 1) + match.size
        hint = f" The closest line is {line} | {near(lines[line - 1], column)}" if match.size >= 4 else ""
        raise ValueError("find does not appear in the current document (your earlier edits are already in it). "
                         "Copy find exactly from the current source." + hint)
    return source.replace(find, replace, 1)


def build(source, title):
    """Keep source as the draft edit_pdf changes, then compile it into the tool result."""
    import mcp.types as types
    # small models escape LaTeX as if it were still inside JSON: commands
    # arrive doubled and the compile error ("no line here to end") tells
    # the model nothing. Refuse early with feedback it can act on — these
    # four usually indicate a lost level of JSON unescaping.
    # A line break followed by a command has an odd number of backslashes.
    doubled = re.search(r"(?<!\\)(?:\\\\)+(documentclass|usepackage|begin\{|end\{)", source)
    if doubled:
        raise ValueError(
            "Commands in your source start with a double backslash, for example \\\\"
            + doubled.group(1).strip("{") + ". LaTeX commands use ONE backslash. "
            "Rewrite the whole source with single backslashes and try again.")
    if len(source) > MAX_SOURCE:
        raise ValueError("The document must be at most %d characters." % MAX_SOURCE)
    DRAFT.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(DRAFT, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o600), "w",
                   encoding="utf-8") as draft:
        draft.write(json.dumps({"title": title, "source": source}))
    pdf, info = compile_pdf(source)
    note = "PDF created: %d pages" % info["pages"]
    if info["overfull"]:
        note += ", %d overfull box(es) over 20pt" % info["overfull"]
    blob = types.BlobResourceContents(
        uri="grove-latex://output/" + quote(title, safe="") + ".pdf", mimeType="application/pdf",
        blob=base64.b64encode(pdf).decode())
    return types.CallToolResult(content=[
        types.TextContent(type="text", text=note),
        types.EmbeddedResource(type="resource", resource=blob),
    ])


def main():
    from mcp.server.fastmcp import FastMCP
    server = FastMCP("latex")

    @server.tool(name="create_pdf", description=DESCRIPTION)
    def create_pdf(source: str, title: str = ""):
        """Create a PDF from complete LaTeX source."""
        if not (isinstance(source, str) and 1 <= len(source) <= MAX_SOURCE):
            raise ValueError("source must be 1-60000 characters")
        if not isinstance(title, str):
            title = ""
        if not title.strip():
            # title is optional: the document's own \\title{...} wins, then a
            # neutral fallback — a missing title must never cost a round trip
            found = re.search(r"\\title\{([^{}]{1,80})\}", source)
            title = found.group(1).strip() if found else "Document"
        if not (1 <= len(title.strip()) <= 80):
            raise ValueError("title must be 1-80 characters")
        return build(source, title.strip())

    @server.tool(name="edit_pdf", description=EDIT_DESCRIPTION)
    def edit_pdf(find: str, replace: str):
        """Replace text in the last document and make its PDF again."""
        try:
            draft = json.loads(DRAFT.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise ValueError("There is no document to edit. Call create_pdf with the complete source first.")
        source = edited(draft["source"], find, replace)
        try:
            return build(source, draft["title"])
        except CompileFailed as error:
            raise CompileFailed("Your edit was applied and kept. The document still does not compile. "
                                + str(error)) from None

    server.run()


if __name__ == "__main__":
    main()
