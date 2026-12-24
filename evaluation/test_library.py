"""Library: real files, dedupe, sanitization, symlink safety, path validation."""
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def isolated(test):
    def wrapper(self):
        with tempfile.TemporaryDirectory() as directory:
            old = dict(os.environ)
            os.environ["XDG_DATA_HOME"] = str(Path(directory) / "data")
            os.environ["HOME"] = str(Path(directory) / "home")
            os.environ.pop("XDG_DOCUMENTS_DIR", None)
            try:
                test(self, Path(directory))
            finally:
                os.environ.clear()
                os.environ.update(old)
    return wrapper


class LibraryTest(unittest.TestCase):
    @isolated
    def test_import_places_by_kind(self, root):
        from desktop import library
        pdf, _ = library.import_bytes(b"%PDF-1.4 x", "chapter one.pdf")
        img, _ = library.import_bytes(b"\x89png", "sketch.png")
        txt, _ = library.import_bytes(b"notes", "summary.txt")
        self.assertIn("PDFs", str(pdf))
        self.assertIn("Images", str(img))
        self.assertIn("Text", str(txt))

    @isolated
    def test_dedupe_same_content(self, root):
        from desktop import library
        first, dup1 = library.import_bytes(b"identical", "a.txt")
        second, dup2 = library.import_bytes(b"identical", "b.txt")
        self.assertFalse(dup1)
        self.assertTrue(dup2)
        self.assertEqual(first, second)

    @isolated
    def test_name_collision_numbered(self, root):
        from desktop import library
        first, _ = library.import_bytes(b"one", "notes.txt")
        second, dup = library.import_bytes(b"different", "notes.txt")
        self.assertFalse(dup)
        self.assertNotEqual(first, second)
        self.assertIn("-2", second.name)

    @isolated
    def test_unsafe_names_sanitized(self, root):
        from desktop import library
        path, _ = library.import_bytes(b"x", "../../../etc/evil.txt")
        self.assertNotIn("..", path.name)
        self.assertTrue(str(path).startswith(str(library.folder_for("Text"))))

    @isolated
    def test_listing_newest_first_kinds(self, root):
        from desktop import library
        library.import_bytes(b"a", "first.txt")
        library.import_bytes(b"b", "second.pdf")
        items = library.list_items()
        self.assertEqual(items[0]["name"], "second.pdf")
        self.assertEqual(items[0]["kind"], "PDFs")
        self.assertEqual(items[1]["kind"], "Text")

    @isolated
    def test_created_pdfs_listed(self, root):
        from desktop import library
        from desktop.mcp_client import documents_dir
        grove = documents_dir() / "Grove"
        grove.mkdir(parents=True, exist_ok=True)
        (grove / "created-doc.pdf").write_bytes(b"%PDF-1.4")
        # a pdf loose in ~/Documents is NOT Grove's: never listed, never accepted
        (documents_dir() / "loose.pdf").write_bytes(b"%PDF-1.4")
        kinds = {item["name"]: item["kind"] for item in library.list_items()}
        self.assertEqual(kinds.get("created-doc.pdf"), "Created")
        self.assertNotIn("loose.pdf", kinds)
        self.assertIsNone(library.path_inside(str(documents_dir() / "loose.pdf")))

    @isolated
    def test_path_inside_validation(self, root):
        from desktop import library
        path, _ = library.import_bytes(b"x", "real.txt")
        self.assertIsNotNone(library.path_inside(str(path)))
        self.assertIsNone(library.path_inside("/etc/passwd"))
        self.assertIsNone(library.path_inside(str(path.parent)))  # directories rejected
        # symlink inside the folder pointing out is rejected
        link = path.parent / "link.txt"
        try:
            link.symlink_to("/etc/passwd")
            self.assertIsNone(library.path_inside(str(link)))
        except OSError:
            pass

    @isolated
    def test_import_file_copy_not_reference(self, root):
        from desktop import library
        source = root / "original.txt"
        source.write_text("body")
        copy, _ = library.import_file(str(source))
        source.unlink()
        self.assertEqual(copy.read_text(), "body", "the copy is independent")

    @isolated
    def test_symlink_source_not_followed_into_library(self, root):
        """A symlinked SOURCE resolves once for reading, but the library copy
        itself is always a regular file owned by the library."""
        from desktop import library
        target = root / "real.txt"
        target.write_text("real")
        link = root / "link.txt"
        try:
            link.symlink_to(target)
        except OSError:
            self.skipTest("no symlink support")
        copy, _ = library.import_file(str(link), "linked.txt")
        self.assertFalse(copy.is_symlink())
        self.assertEqual(copy.read_text(), "real")


if __name__ == "__main__":
    unittest.main()



class LocalPathsTest(unittest.TestCase):
    def test_accepts_qurl_string_url_and_plain_path(self):
        from PySide6.QtCore import QUrl
        from desktop.grove import local_paths
        self.assertEqual(local_paths([QUrl.fromLocalFile("/tmp/a b.md"), "file:///tmp/c.txt", "/tmp/d.pdf"]),
                         ["/tmp/a b.md", "/tmp/c.txt", "/tmp/d.pdf"])
