"""Read-only access to sample data files with line-level citations."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from pydantic import Field

from amber.tools.common import default_data_dir
from amber.tools.registry import Risk, StrictToolModel, ToolRegistry, ToolSpec


class FilesReadInput(StrictToolModel):
    path: str
    start_line: int = Field(default=1, ge=1)
    end_line: int | None = Field(default=None, ge=1)


class FileLine(StrictToolModel):
    source_ref: str
    text: str


class FilesReadOutput(StrictToolModel):
    path: str
    lines: list[FileLine]


class FilesTools:
    def __init__(self, data_dir: str | Path | None = None):
        self.data_dir = Path(data_dir) if data_dir is not None else default_data_dir()

    def read(self, args: FilesReadInput) -> dict[str, Any]:
        root = self.data_dir.resolve()
        path = (root / args.path).resolve()
        if not path.is_relative_to(root):
            raise ValueError("Requested file must be inside the sample data directory")
        if not path.is_file():
            raise FileNotFoundError(args.path)
        if args.end_line is not None and args.end_line < args.start_line:
            raise ValueError("end_line must be greater than or equal to start_line")
        relative_path = path.relative_to(root).as_posix()
        source_lines = path.read_text(encoding="utf-8").splitlines()
        end_line = args.end_line if args.end_line is not None else len(source_lines)
        lines = [
            {"source_ref": f"{relative_path}:{line_number}", "text": text}
            for line_number, text in enumerate(source_lines, start=1)
            if args.start_line <= line_number <= end_line
        ]
        return {"path": relative_path, "lines": lines}

    def register(self, registry: ToolRegistry) -> None:
        registry.register(ToolSpec("files.read", "Read sample data lines with source references.", FilesReadInput, FilesReadOutput, Risk.READ, self.read))
