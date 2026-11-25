"""Оркестрация: Markdown → каталог → README → zip."""
from __future__ import annotations

import shutil
import time
from dataclasses import dataclass
from pathlib import Path

from .markdown_files import (
    MarkdownParseError,
    build_zip,
    extract_files,
    materialize,
)

README_NAME = "README_GENERATED.md"


@dataclass(frozen=True)
class ProjectArtifact:
    project_dir: Path
    zip_path: Path
    file_count: int
    raw_bytes: int
    zip_bytes: int
    skipped: tuple[str, ...]


def _write_readme(
    project_dir: Path,
    *,
    prompt: str,
    files: list[str],
    skipped: list[tuple[str, str]],
) -> None:
    prompt = prompt[:4000]
    lines = [
        "# Сгенерированный проект",
        "",
        f"Создано: {time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}",
        "",
        "> Код сгенерирован ИИ. Проверьте его перед запуском.",
        "",
        "## Исходный запрос",
        "",
        prompt,
        "",
        "## Файлы",
        "",
        *[f"- `{path}`" for path in files],
    ]
    if skipped:
        lines += ["", "## Пропущено при генерации", ""]
        lines += [f"- `{name}` — {reason}" for name, reason in skipped]

    (project_dir / README_NAME).write_text("\n".join(lines) + "\n", encoding="utf-8")


def build_project_from_markdown(
    *,
    temp_root: Path,
    project_id: str,
    markdown: str,
    prompt: str,
) -> ProjectArtifact:
    """Главная функция модуля.

    Гарантии:
      * ни один файл не окажется вне temp_root/{project_id};
      * при любой ошибке каталог и .part удаляются;
      * zip создаётся атомарно и только после успешной записи.
    """
    parsed = extract_files(markdown)
    if not parsed.files:
        raise MarkdownParseError("В ответе ИИ не найдено ни одного файла с кодом")

    temp_root = Path(temp_root)
    project_dir = temp_root / project_id
    zip_path = temp_root / f"{project_id}.zip"

    try:
        written = materialize(project_dir, parsed.files)
        _write_readme(
            project_dir,
            prompt=prompt,
            files=written,
            skipped=parsed.skipped,
        )
        stats = build_zip(project_dir, zip_path, root_name=project_id)
    except BaseException:
        shutil.rmtree(project_dir, ignore_errors=True)
        zip_path.unlink(missing_ok=True)
        raise

    return ProjectArtifact(
        project_dir=project_dir,
        zip_path=zip_path,
        file_count=stats.file_count,
        raw_bytes=stats.raw_bytes,
        zip_bytes=stats.zip_bytes,
        skipped=tuple(name for name, _ in parsed.skipped),
    )
