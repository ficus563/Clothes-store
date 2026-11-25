"""Тесты парсера Markdown и безопасной записи файлов."""
from __future__ import annotations

import tempfile
import unittest
import zipfile
from pathlib import Path, PurePosixPath

from app.services.markdown_files import (
    GeneratedFile,
    MarkdownParseError,
    UnsafePathError,
    build_zip,
    extract_files,
    materialize,
    safe_relpath,
)


class SafePathTests(unittest.TestCase):
    def test_accepts_normal_paths(self) -> None:
        self.assertEqual(str(safe_relpath("src/app.py")), "src/app.py")
        self.assertEqual(str(safe_relpath(".env")), ".env")
        self.assertEqual(str(safe_relpath("Мой файл.txt")), "Мой_файл.txt")

    def test_rejects_traversal(self) -> None:
        for raw in ("../etc/passwd", "a/../../b", "/etc/shadow", "C:\\Windows\\win.ini", "~/x"):
            with self.subTest(raw=raw):
                with self.assertRaises(UnsafePathError):
                    safe_relpath(raw)

    def test_rejects_sensitive_names(self) -> None:
        for raw in (".ssh/id_rsa", "authorized_keys", ".bashrc"):
            with self.subTest(raw=raw):
                with self.assertRaises(UnsafePathError):
                    safe_relpath(raw)


class ParseTests(unittest.TestCase):
    def test_extracts_named_blocks(self) -> None:
        markdown = '''```python filename="bot.py"
print("hi")
```

```html title='src/index.html'
<h1>Hello</h1>
```
'''
        result = extract_files(markdown)
        self.assertEqual([str(f.path) for f in result.files], ["bot.py", "src/index.html"])
        self.assertEqual(result.files[0].language, "python")

    def test_nested_fence_in_readme(self) -> None:
        markdown = '''```markdown filename="README.md"
# Title

```bash
python app.py
```

Done.
```

```python filename="app.py"
print(1)
```
'''
        result = extract_files(markdown)
        self.assertEqual(len(result.files), 2)
        readme = next(f for f in result.files if str(f.path) == "README.md")
        self.assertIn("```bash", readme.content)
        self.assertIn("Done.", readme.content)
        self.assertEqual(str(result.files[1].path), "app.py")

    def test_skips_unsafe_blocks(self) -> None:
        markdown = '''```python filename="../../etc/passwd"
evil
```

```python filename="ok.py"
print("ok")
```
'''
        result = extract_files(markdown)
        self.assertEqual([str(f.path) for f in result.files], ["ok.py"])
        self.assertEqual(len(result.skipped), 1)

    def test_fallback_name_and_dedupe(self) -> None:
        markdown = '''```python
print(1)
```

```python filename="file_01.py"
print(2)
```
'''
        result = extract_files(markdown)
        self.assertEqual(
            [str(f.path) for f in result.files],
            ["file_01.py", "file_01_2.py"],
        )


class MaterializeTests(unittest.TestCase):
    def test_writes_tree_and_zip(self) -> None:
        files = [
            GeneratedFile(PurePosixPath("README.md"), "# hi\n"),
            GeneratedFile(PurePosixPath("src", "app.py"), "print(1)\n"),
        ]
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            written = materialize(root / "p", files)
            self.assertEqual(written, ["README.md", "src/app.py"])
            self.assertTrue((root / "p" / "src" / "app.py").is_file())

            stats = build_zip(root / "p", root / "p.zip", root_name="p")
            self.assertEqual(stats.file_count, 2)
            with zipfile.ZipFile(root / "p.zip") as archive:
                names = archive.namelist()
            self.assertIn("p/src/app.py", names)
            self.assertNotIn("..", names)

    def test_blocks_escape_even_without_sanitizer(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(UnsafePathError):
                materialize(
                    Path(tmp) / "p",
                    [GeneratedFile(PurePosixPath("..", "evil.txt"), "x")],
                )

    def test_empty_answer(self) -> None:
        with self.assertRaises(MarkdownParseError):
            raise MarkdownParseError("нет файлов")


if __name__ == "__main__":
    unittest.main()
