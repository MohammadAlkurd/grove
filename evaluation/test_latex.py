import sys
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "desktop"))
import latex_server  # noqa: E402


class EditTest(unittest.TestCase):
    SOURCE = "\\documentclass{article}\n\\begin{document}\nok \\foo{} there\n\\end{document}\n"

    def test_replaces_exact_text(self):
        self.assertIn("ok  there", latex_server.edited(self.SOURCE, "\\foo{}", ""))

    def test_tolerates_different_whitespace(self):
        self.assertIn("ok bar there", latex_server.edited(self.SOURCE, "  \\foo{ }\n", "bar"))
        self.assertIn("ok \nbar", latex_server.edited(self.SOURCE, "\\foo{}  there", "\nbar"))

    def test_missing_text_names_the_closest_line(self):
        with self.assertRaisesRegex(ValueError, r"closest line is 3 \| ok \\foo\{\} there"):
            latex_server.edited(self.SOURCE, "ok \\fo{} ther", "x")

    def test_ambiguous_find_names_its_lines(self):
        with self.assertRaisesRegex(ValueError, r"matches 2 places \(lines 1, 2\)"):
            latex_server.edited("a^2\na^3\n", "a^", "b")

    def test_long_line_shows_where_it_stopped(self):
        line = "x" * 300 + " then a^{p-1} " + "y" * 300
        shown = latex_server.source_lines(line, "main.tex:1: Missing $ inserted.\nl.1 ...xxxxxx then a^")
        self.assertIn("then a^{p-1}", shown)
        self.assertLess(len(shown), 600)

    def test_overlapping_matches_are_ambiguous(self):
        with self.assertRaisesRegex(ValueError, "matches 2 places"):
            latex_server.edited("\\documentclass{article}\naaa\n", "aa", "b")

    def test_empty_find_is_refused(self):
        with self.assertRaises(ValueError):
            latex_server.edited(self.SOURCE, " ", "x")

    def test_error_shows_numbered_source_lines(self):
        shown = latex_server.source_lines(self.SOURCE, "main.tex:3: Undefined control sequence.")
        self.assertIn("3 | ok \\foo{} there", shown)
        self.assertIn("2 | \\begin{document}", shown)
        self.assertEqual(latex_server.source_lines(self.SOURCE, "no line"), "")

    def test_undefined_command_is_named(self):
        error = "main.tex:3: Undefined control sequence.\nl.3 ok \\foo\n            {} there"
        with unittest.mock.patch.object(latex_server, "compile_latex", return_value={"error": error, "pdf": None}):
            with self.assertRaisesRegex(latex_server.CompileFailed, r"does not know \\foo\."):
                latex_server.compile_pdf(self.SOURCE)


if __name__ == "__main__":
    unittest.main()
