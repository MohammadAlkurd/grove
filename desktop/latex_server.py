"""Grove's built-in LaTeX PDF server — one FastMCP stdio server, run by the
.venv-mcp interpreter, completely local: no network, no shell escape, no
external files. Compilation happens only inside a bubblewrap sandbox.
"""
import shutil
import subprocess

from latex_sandbox import CompileFailed, compile_latex

PROBE_PACKAGES = ("amsmath amssymb mathtools geometry booktabs tabularx tabularray multirow "
                  "longtable enumitem graphicx xcolor siunitx physics tikz circuitikz tikz-timing "
                  "karnaugh-map pgfplots tkz-euclide tikz-3dplot tikz-cd forest venndiagram bytefield "
                  "chemfig mhchem algorithm2e algpseudocode listings bussproofs tcolorbox hyperref "
                  "fancyhdr").split()

MAX_SOURCE = 60000
PASS_BUDGET = 12  # seconds for both passes together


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
    "In a single PDF put a separate answer key after \\newpage. "
    "For two PDFs, use distinct titles and put answers only in the key PDF. "
    "source must be the COMPLETE pdflatex document including \\documentclass, "
    "\\begin{document} and \\end{document}. No external files or images: everything must be inside "
    "the source. title is optional (the document's \\title{...} or 'Document' is used). No shell escape. "
    "Compile errors are reported back so you can fix the source and retry. "
    "For advanced features import only the specific packages needed from this optional list: "
    + (", ".join(PACKAGES) or "none") + ". Never copy the package list into the source."
)


def compile_pdf(source):
    """Compile inside the bubblewrap sandbox (see latex_sandbox). Returns
    (pdf_bytes, info) or raises CompileFailed with a sanitized message."""
    outcome = compile_latex(source, passes=2, budget=PASS_BUDGET)
    if outcome["error"] or outcome["pdf"] is None:
        error = outcome["error"] or "The compile failed."
        if "no line here to end" in error.lower():
            # small models emit \\ for visual line breaks, which pdflatex only
            # accepts inside tables and math: name the actual mistake so the
            # next attempt can fix it instead of rewording blindly
            error += (" Hint: this usually means '\\\\' was used to start a new line in normal text. "
                      "LaTeX does not work like markdown: separate paragraphs with a blank line, "
                      "use \\\\ only inside tabular rows or math, and never at the start of a line.")
        raise CompileFailed(error)
    return outcome["pdf"], {"pages": outcome["pages"], "overfull": outcome["overfull"]}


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
            import re as _re
            found = _re.search(r"\\title\{([^{}]{1,80})\}", source)
            title = found.group(1).strip() if found else "Document"
        if not (1 <= len(title.strip()) <= 80):
            raise ValueError("title must be 1-80 characters")
        title = title.strip()
        # small models escape LaTeX as if it were still inside JSON: commands
        # arrive doubled and the compile error ("no line here to end") tells
        # the model nothing. Refuse early with feedback it can act on — these
        # four usually indicate a lost level of JSON unescaping.
        import re as _re
        # A line break followed by a command has an odd number of backslashes.
        doubled = _re.search(r"(?<!\\)(?:\\\\)+(documentclass|usepackage|begin\{|end\{)", source)
        if doubled:
            raise ValueError(
                "Commands in your source start with a double backslash, for example \\\\"
                + doubled.group(1).strip("{") + ". LaTeX commands use ONE backslash. "
                "Rewrite the whole source with single backslashes and try again.")
        pdf, info = compile_pdf(source)
        note = "PDF created: %d pages" % info["pages"]
        if info["overfull"]:
            note += ", %d overfull box(es) over 20pt" % info["overfull"]
        import base64
        import mcp.types as types
        blob = types.BlobResourceContents(
            uri="grove-latex://output/main.pdf", mimeType="application/pdf",
            blob=base64.b64encode(pdf).decode())
        return types.CallToolResult(content=[
            types.TextContent(type="text", text=note),
            types.EmbeddedResource(type="resource", resource=blob),
        ])

    server.run()


if __name__ == "__main__":
    main()
