"""Безопасное извлечение файлов из Markdown-ответа модели.

Модель — недоверенный источник. Любой путь проходит санитайз;
блок с небезопасным путём пропускается, а не роняет весь проект.
"""
from __future__ import annotations

import os
import re
import stat
import unicodedata
import zipfile
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import Iterable

# --- жёсткие лимиты ---
MAX_FILES = 200
MAX_FILE_BYTES = 2 * 1024 * 1024
MAX_TOTAL_BYTES = 20 * 1024 * 1024
MAX_DEPTH = 8
MAX_PATH_LEN = 240
MAX_COMPONENT_LEN = 120


class MarkdownParseError(ValueError):
    """В ответе модели нет пригодных файлов."""


class UnsafePathError(MarkdownParseError):
    """Попытка выйти за пределы каталога проекта."""


class ProjectTooLarge(MarkdownParseError):
    """Превышены лимиты количества или размера файлов."""


@dataclass(frozen=True)
class GeneratedFile:
    path: PurePosixPath
    content: str
    language: str | None = None


@dataclass
class ParseResult:
    files: list[GeneratedFile] = field(default_factory=list)
    skipped: list[tuple[str, str]] = field(default_factory=list)

    @property
    def total_bytes(self) -> int:
        return sum(len(f.content.encode("utf-8")) for f in self.files)


# ---------------------------------------------------------------- regexes
_FENCE = re.compile(r"^(?P<indent>[ \t]{0,3})(?P<fence>`{3,}|~{3,})(?P<info>[^\n]*)$")
_NAME_ATTR = re.compile(
    r"""(?ix)
    \b(?:filename|file|path|title)\s*=\s*
    (?: "([^"\n]{1,200})" | '([^'\n]{1,200})' | ([^\s"'`]{1,200}) )
    """
)
_NAME_COMMENT = re.compile(
    r"""(?ix)^[\s/*#;<-]*(?:filename|file|path)\s*[:=]\s*([^\s*<>]{1,200})"""
)
_CTRL = re.compile(r"[\x00-\x1f\x7f]")
_WIN_DRIVE = re.compile(r"^[A-Za-z]:")

_RESERVED_NAMES = {
    "con", "prn", "aux", "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}
_DENY_NAMES = {
    ".ssh", ".bashrc", ".bash_profile", ".profile", ".zshrc",
    ".gitconfig", ".npmrc", ".pypirc", ".netrc",
    "authorized_keys", "id_rsa", "id_ed25519", "id_ecdsa",
}

_LANG_EXT = {
    "python": ".py", "py": ".py", "javascript": ".js", "js": ".js",
    "typescript": ".ts", "ts": ".ts", "tsx": ".tsx", "jsx": ".jsx",
    "html": ".html", "css": ".css", "scss": ".scss", "json": ".json",
    "yaml": ".yml", "yml": ".yml", "bash": ".sh", "sh": ".sh",
    "shell": ".sh", "sql": ".sql", "markdown": ".md", "md": ".md",
    "dockerfile": "Dockerfile", "makefile": "Makefile",
    "go": ".go", "rust": ".rs", "java": ".java", "php": ".php",
    "c": ".c", "cpp": ".cpp", "csharp": ".cs", "cs": ".cs",
    "text": ".txt", "txt": ".txt", "ini": ".ini", "toml": ".toml",
    "env": ".env", "xml": ".xml", "svg": ".svg",
}


# ---------------------------------------------------------------- sanitize
def _slug_component(part: str) -> str:
    """Приводит один компонент пути к безопасному виду."""
    part = unicodedata.normalize("NFKC", part).strip().rstrip(" .")
    chars: list[str] = []
    for ch in part:
        if unicodedata.category(ch) == "Cf":  # bidi-override, zero-width
            continue
        if ch.isalnum() or ch in "._-":
            chars.append(ch)
        elif ch.isspace():
            chars.append("_")
        else:
            chars.append("_")

    value = re.sub(r"_{2,}", "_", "".join(chars)).rstrip(" .")
    if not value or not value.strip("."):
        raise UnsafePathError(part)

    stem, dot, ext = value.partition(".")
    if stem.lower() in _RESERVED_NAMES:
        value = "_" + value

    if len(value) > MAX_COMPONENT_LEN:
        if dot:
            keep = MAX_COMPONENT_LEN - len(ext) - 1
            value = value[: max(1, keep)] + "." + ext
        else:
            value = value[:MAX_COMPONENT_LEN]
    return value


def safe_relpath(raw: str) -> PurePosixPath:
    """Превращает имя от модели в относительный безопасный путь."""
    value = unicodedata.normalize("NFKC", raw).strip().strip("\"'`")
    value = _CTRL.sub("", value).replace("\\", "/")

    if not value or value.startswith("/") or _WIN_DRIVE.match(value) or value.startswith("~"):
        raise UnsafePathError(raw)

    parts: list[str] = []
    for part in value.split("/"):
        if part in ("", "."):
            continue
        if part == "..":
            raise UnsafePathError(raw)
        clean = _slug_component(part)
        if clean.lower() in _DENY_NAMES:
            raise UnsafePathError(raw)
        parts.append(clean)

    if not parts or len(parts) > MAX_DEPTH:
        raise UnsafePathError(raw)

    rel = PurePosixPath(*parts)
    if len(rel.as_posix()) > MAX_PATH_LEN:
        raise UnsafePathError(raw)
    return rel


def _dedupe(rel: PurePosixPath, used: set[str]) -> PurePosixPath:
    """Разрешает коллизии без учёта регистра (для переносимости zip)."""
    key = rel.as_posix().lower()
    if key not in used:
        used.add(key)
        return rel

    stem, suffix, parent = rel.stem, rel.suffix, rel.parent
    n = 2
    while True:
        name = f"{stem}_{n}{suffix}" if suffix else f"{rel.name}_{n}"
        candidate = parent / name
        if candidate.as_posix().lower() not in used:
            used.add(candidate.as_posix().lower())
            return candidate
        n += 1


def _clean_name(name: str) -> str:
    name = unicodedata.normalize("NFKC", name).strip().strip("\"'`")
    return re.sub(r"-{2,}$", "", name)


# ---------------------------------------------------------------- parsing
def extract_files(markdown: str) -> ParseResult:
    """Парсит fenced-блоки и возвращает безопасные файлы.

    Поддерживаются:
        ```python filename="bot.py"
        ```python title='src/app.py'
        ```python
        # filename: bot.py
        ~~~yaml filename=docker-compose.yml
    Если имени нет — синтезируется file_NN.<ext> по языку.
    """
    lines = markdown.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    blocks: list[tuple[str, list[str]]] = []

    i = 0
    while i < len(lines):
        match = _FENCE.match(lines[i])
        if not match:
            i += 1
            continue

        char = match.group("fence")[0]
        length = len(match.group("fence"))
        info = match.group("info").strip()

        body: list[str] = []
        nested: list[tuple[str, int]] = []
        i += 1
        while i < len(lines):
            inner = _FENCE.match(lines[i])
            if inner:
                inner_char = inner.group("fence")[0]
                inner_len = len(inner.group("fence"))
                inner_info = inner.group("info").strip()

                if inner_char == char and inner_len >= length:
                    if inner_info:
                        # ```bash внутри README — это вложенный блок, не закрытие.
                        nested.append((inner_char, inner_len))
                        body.append(lines[i])
                        i += 1
                        continue
                    if nested:
                        if inner_len >= nested[-1][1]:
                            nested.pop()
                            body.append(lines[i])
                            i += 1
                            continue
                    elif inner_len >= length:
                        i += 1
                        break

            body.append(lines[i])
            i += 1

        blocks.append((info, body))
        if len(blocks) >= MAX_FILES * 4:
            break

    result = ParseResult()
    used: set[str] = set()
    fallback = 0
    total = 0

    for info, body in blocks:
        content = ("\n".join(body).rstrip("\n") + "\n") if body else ""
        if not content.strip():
            continue

        language: str | None = None
        tokens = info.split()
        if tokens and re.fullmatch(r"[A-Za-z0-9_+.#-]{1,20}", tokens[0]):
            language = tokens[0].lower()

        name: str | None = None
        match = _NAME_ATTR.search(info)
        if match:
            name = next(group for group in match.groups() if group)
        if not name:
            for line in body[:3]:
                match = _NAME_COMMENT.match(line)
                if match:
                    name = match.group(1)
                    break
        if name:
            name = _clean_name(name)

        if not name:
            fallback += 1
            ext = _LANG_EXT.get(language or "", ".txt")
            name = ext if ext in ("Dockerfile", "Makefile") else f"file_{fallback:02d}{ext}"

        try:
            rel = _dedupe(safe_relpath(name), used)
        except UnsafePathError as exc:
            result.skipped.append((str(name), str(exc)))
            continue

        data = content.encode("utf-8")
        if len(data) > MAX_FILE_BYTES:
            raise ProjectTooLarge(f"{rel}: файл больше {MAX_FILE_BYTES} байт")
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise ProjectTooLarge("суммарный размер проекта превышен")
        if len(result.files) >= MAX_FILES:
            raise ProjectTooLarge(f"больше {MAX_FILES} файлов")

        result.files.append(GeneratedFile(rel, content, language))

    return result


# ---------------------------------------------------------------- writing
def _mkdirs_no_symlink(root: Path, rel_parent: PurePosixPath) -> Path:
    """Создаёт каталоги, падая при любом симлинке или файле на пути."""
    current = root
    for part in rel_parent.parts:
        current = current / part
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            os.mkdir(current, 0o750)
            continue
        if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
            raise UnsafePathError(f"не-каталог на пути: {current}")
    return current


def materialize(root: Path, files: Iterable[GeneratedFile]) -> list[str]:
    """Пишет файлы в root. root обязан быть новым (exist_ok=False)."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=False, mode=0o750)
    root_resolved = root.resolve()
    written: list[str] = []

    for generated in files:
        dest = root_resolved.joinpath(*generated.path.parts)
        if not dest.resolve(strict=False).is_relative_to(root_resolved):
            raise UnsafePathError(str(generated.path))

        _mkdirs_no_symlink(root_resolved, generated.path.parent)

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
        fd = os.open(dest, flags, 0o640)
        with os.fdopen(fd, "wb") as handle:
            handle.write(generated.content.encode("utf-8"))
        written.append(generated.path.as_posix())

    return written


# ---------------------------------------------------------------- zipping
@dataclass(frozen=True)
class ZipStats:
    file_count: int
    raw_bytes: int
    zip_bytes: int


def build_zip(project_dir: Path, zip_path: Path, *, root_name: str) -> ZipStats:
    """Упаковывает каталог в zip атомарно (через .part)."""
    project_dir = Path(project_dir).resolve()
    zip_path = Path(zip_path)
    tmp = zip_path.with_name(zip_path.name + ".part")
    count = 0
    raw = 0

    try:
        with zipfile.ZipFile(
            tmp, "w", zipfile.ZIP_DEFLATED,
            compresslevel=6, strict_timestamps=False,
        ) as archive:
            for dirpath, dirnames, filenames in os.walk(project_dir, followlinks=False):
                dirnames[:] = sorted(
                    d for d in dirnames
                    if not os.path.islink(os.path.join(dirpath, d))
                )
                for filename in sorted(filenames):
                    full = Path(dirpath) / filename
                    if full.is_symlink() or not full.is_file():
                        continue
                    rel = full.relative_to(project_dir)
                    if ".." in rel.parts:
                        continue
                    arcname = PurePosixPath(root_name, *rel.parts).as_posix()
                    archive.write(full, arcname=arcname)
                    count += 1
                    raw += full.stat().st_size
        os.replace(tmp, zip_path)
    finally:
        tmp.unlink(missing_ok=True)

    return ZipStats(count, raw, zip_path.stat().st_size)
