"""Build hook that packages the format schemas from ``spec/``.

Project metadata lives in ``pyproject.toml``. The JSON Schemas are maintained
once, under ``spec/``; this step copies them into the built package as
``misata/_schemas/``, so an installed wheel carries them as package data.
"""

from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py

SPEC_DIR = Path(__file__).resolve().parent / "spec"


class BuildWithSpec(build_py):
    """``build_py`` that also copies ``spec/*.schema.json`` into the package."""

    def run(self) -> None:
        super().run()
        schemas = sorted(SPEC_DIR.glob("*.schema.json"))
        if not schemas:
            raise FileNotFoundError(f"no *.schema.json under {SPEC_DIR}")
        target = Path(self.build_lib) / "misata" / "_schemas"
        self.mkpath(str(target))
        for schema in schemas:
            self.copy_file(str(schema), str(target / schema.name))

    def get_outputs(self, include_bytecode: bool = True) -> list[str]:
        target = Path(self.build_lib) / "misata" / "_schemas"
        copied = [str(target / s.name) for s in sorted(SPEC_DIR.glob("*.schema.json"))]
        return [*super().get_outputs(include_bytecode), *copied]


setup(cmdclass={"build_py": BuildWithSpec})
