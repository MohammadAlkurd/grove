"""Grove's built-in LaTeX PDF server — one FastMCP stdio server, run by the
.venv-mcp interpreter, completely local: no network, no shell escape, no
external files. Compilation happens only inside a bubblewrap sandbox.
"""
import shutil
import subprocess

from latex_sandbox import compile_latex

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
    "The engine is pdflatex. Verified packages on this machine: " + (", ".join(PACKAGES) or "none") + ". "
    "Do not use other packages. source must be the COMPLETE document including \\documentclass, "
    "\\begin{document} and \\end{document}. No external files or images: everything must be inside "
    "the source. No shell escape. Compile errors are reported back so you can fix the source and retry."
)


def compile_pdf(source):
    """Compile inside the bubblewrap sandbox (see latex_sandbox). Returns
    (pdf_bytes, info) or raises CompileFailed with a sanitized message."""
    outcome = compile_latex(source, passes=2, budget=PASS_BUDGET)
    if outcome["error"] or outcome["pdf"] is None:
        raise CompileFailed(outcome["error"] or "The compile failed.")
    return outcome["pdf"], {"pages": outcome["pages"], "overfull": outcome["overfull"]}


class CompileFailed(Exception):
    pass


def main():
    from mcp.server.fastmcp import FastMCP
    server = FastMCP("latex")

    @server.tool(name="create_pdf", description=DESCRIPTION)
    def create_pdf(title: str, source: str):
        """Create a PDF from complete LaTeX source."""
        if not (isinstance(title, str) and 1 <= len(title.strip()) <= 80):
            raise ValueError("title must be 1-80 characters")
        if not (isinstance(source, str) and 1 <= len(source) <= MAX_SOURCE):
            raise ValueError("source must be 1-60000 characters")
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
