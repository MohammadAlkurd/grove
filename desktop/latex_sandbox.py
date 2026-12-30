"""Import-safe bubblewrap LaTeX compile — no mcp imports, no FastMCP: the app
itself reuses this to draw figures, the latex MCP server builds on it.

compile(source) runs pdflatex in a fresh temp dir ONLY inside bubblewrap with
no network, no shell escape, no access to host files; the process group is
killed on timeout and hostile documents fail safely in time.
"""
import os
import re
import resource
import shutil
import signal
import subprocess
import tempfile
import time

PASS_BUDGET = 12  # seconds total budget for the passes


class CompileFailed(Exception):
    pass


def _limits():
    resource.setrlimit(resource.RLIMIT_AS, (2 * 1024**3, 2 * 1024**3))
    resource.setrlimit(resource.RLIMIT_FSIZE, (50 * 1024**2, 50 * 1024**2))
    resource.setrlimit(resource.RLIMIT_CPU, (PASS_BUDGET, PASS_BUDGET + 4))
    # inside a fresh pid namespace, but the rlimit must still clear the
    # user-wide process count or bwrap cannot even fork
    resource.setrlimit(resource.RLIMIT_NPROC, (6144, 6144))


def latex_errors(log):
    """First few file:line: error entries plus following context lines,
    sanitized of host paths, at most 1200 chars."""
    lines = log.splitlines()
    out = []
    index = 0
    while index < len(lines) and len(out) < 12:
        line = lines[index]
        if re.match(r"^[^\s()]+\.tex:\d+: ", line) or re.match(r"^main\.tex:\d+:", line):
            line = re.sub(r"^[^\s()]+\.tex", "main.tex", line)
            out.append(line)
            for follow in lines[index + 1:index + 5]:
                if follow.strip() and not follow.startswith("/"):
                    out.append(follow[:200])
                if len(out) >= 4:
                    break
        index += 1
    if not out:
        tail = [l for l in lines if l.strip() and not l.startswith("/")][-8:]
        out = tail or ["compile failed without a diagnostic"]
    text = "LaTeX compile error:\n" + "\n".join(out)
    text = text.replace(os.path.expanduser("~"), "~")
    return text[:1200]


def compile_latex(source, passes=2, budget=PASS_BUDGET):
    """Compile complete LaTeX source inside the sandbox. Returns a dict:
    {"pdf": bytes|None, "pages": int, "error": str, "overfull": int}.
    Never raises for compile problems — error carries the sanitized message."""
    result = {"pdf": None, "pages": 0, "error": "", "overfull": 0}
    if not shutil.which("bwrap"):
        result["error"] = "bubblewrap (bwrap) is not installed on this computer."
        return result
    if not shutil.which("pdflatex"):
        result["error"] = "pdflatex is not installed on this computer."
        return result
    work = tempfile.mkdtemp(prefix="grove-latex-")
    try:
        with open(os.path.join(work, "main.tex"), "w") as handle:
            handle.write(source)
        command = [
            "bwrap", "--unshare-all", "--die-with-parent", "--new-session", "--clearenv",
            "--setenv", "PATH", "/usr/bin", "--setenv", "HOME", "/work",
            "--setenv", "TEXMFVAR", "/work/.tv",
            "--setenv", "openin_any", "p", "--setenv", "openout_any", "p",
            "--ro-bind", "/usr", "/usr"]
        # mirror the host's root layout: merged-usr distros symlink /bin etc.
        # into usr/, others keep real directories — bind whichever is true
        for root_dir in ("/bin", "/sbin", "/lib", "/lib64"):
            if os.path.islink(root_dir):
                command += ["--symlink", os.readlink(root_dir), root_dir]
            elif os.path.isdir(root_dir):
                command += ["--ro-bind", root_dir, root_dir]
        command += [
            "--ro-bind-try", "/etc/texmf", "/etc/texmf",
            "--ro-bind-try", "/var/lib/texmf", "/var/lib/texmf",
            "--ro-bind-try", "/etc/fonts", "/etc/fonts",
            "--proc", "/proc", "--dev", "/dev", "--tmpfs", "/tmp",
            "--bind", work, "/work", "--chdir", "/work",
            "pdflatex", "-no-shell-escape", "-interaction=nonstopmode",
            "-halt-on-error", "-file-line-error", "main.tex"]
        log = ""
        deadline = time.monotonic() + max(4, budget)  # one budget across all passes
        for _pass in range(max(1, passes)):
            proc = subprocess.Popen(
                command, cwd=work, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                preexec_fn=_limits, start_new_session=True)
            try:
                out, _ = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except (ProcessLookupError, PermissionError):
                    pass
                proc.wait()
                result["error"] = "The LaTeX compile did not finish in time."
                return result
            log = out.decode("utf-8", errors="replace")
            if proc.returncode != 0:
                result["error"] = latex_errors(log)
                return result
        try:
            with open(os.path.join(work, "main.pdf"), "rb") as handle:
                pdf = handle.read()
        except OSError:
            result["error"] = "The compile produced no PDF."
            return result
        if not pdf.startswith(b"%PDF-"):
            result["error"] = "The compile produced no valid PDF."
            return result
        result["pdf"] = pdf
        pages = re.search(r"Output written on main\.pdf \((\d+) pages?", log)  # page objects may be compressed
        result["pages"] = int(pages[1]) if pages else 1
        result["overfull"] = sum(1 for m in re.finditer(r"Overfull \\hbox \((\d+(?:\.\d+)?)pt", log)
                                 if float(m.group(1)) > 20)
        return result
    finally:
        shutil.rmtree(work, ignore_errors=True)
