"""The checking commands read every schema form and exit by the documented codes.

``validate-data``, ``quality`` and ``recipe`` take the schema file ``misata
init`` writes, exit 2 without a data source, 1 when the check finds an error
and 0 otherwise.
"""

import shlex
from pathlib import Path

import pandas as pd
import pytest
import yaml
from click.testing import CliRunner

from misata.cli import main
from misata.cli.generation import EXAMPLE_COMMANDS


@pytest.fixture
def runner():
    return CliRunner()


@pytest.fixture
def scaffold(runner, tmp_path):
    """A ``misata init`` schema and the folder it generates."""
    schema = tmp_path / "misata.yaml"
    assert runner.invoke(main, ["init", "--output", str(schema)]).exit_code == 0
    data = tmp_path / "data"
    result = runner.invoke(main, ["generate", "-c", str(schema), "-o", str(data),
                                  "--seed", "42"])
    assert result.exit_code == 0, result.output
    return schema, data


def _orphaned_copy(schema: Path, data: Path, tmp_path: Path) -> Path:
    """A copy of ``data`` whose first child table points every row at no parent."""
    from misata.yaml_schema import load_schema_file

    rel = load_schema_file(schema).relationships[0]
    parent, child = rel.parent_table, (rel.child_table, rel.child_key)
    broken = tmp_path / "broken"
    broken.mkdir()
    for csv in data.glob("*.csv"):
        frame = pd.read_csv(csv)
        if csv.stem == child[0]:
            frame[child[1]] = -1 if pd.api.types.is_numeric_dtype(frame[child[1]]) else "nobody"
        frame.to_csv(broken / csv.name, index=False)
    assert (broken / f"{parent}.csv").exists()
    return broken


class TestValidateData:
    def test_reads_the_schema_init_writes(self, runner, scaffold):
        schema, data = scaffold
        result = runner.invoke(main, ["validate-data", "-d", str(data), "-c", str(schema)])
        assert result.exit_code == 0, result.output

    def test_a_folder_with_an_orphaned_key_exits_1(self, runner, scaffold, tmp_path):
        schema, data = scaffold
        broken = _orphaned_copy(schema, data, tmp_path)
        result = runner.invoke(main, ["validate-data", "-d", str(broken), "-c", str(schema)])
        assert result.exit_code == 1, result.output

    def test_no_data_source_exits_2(self, runner):
        assert runner.invoke(main, ["validate-data"]).exit_code == 2

    def test_a_folder_without_csv_files_exits_2(self, runner, tmp_path):
        assert runner.invoke(main, ["validate-data", "-d", str(tmp_path)]).exit_code == 2

    def test_help_describes_the_command(self, runner):
        text = runner.invoke(main, ["validate-data", "--help"]).output
        assert "unreachable" not in text
        assert "misata.yaml" in text


class TestQuality:
    def test_reads_the_schema_init_writes(self, runner, scaffold):
        schema, data = scaffold
        result = runner.invoke(main, ["quality", "-d", str(data), "-c", str(schema)])
        assert result.exit_code == 0, result.output

    def test_a_folder_with_an_orphaned_key_exits_1(self, runner, scaffold, tmp_path):
        schema, data = scaffold
        broken = _orphaned_copy(schema, data, tmp_path)
        result = runner.invoke(main, ["quality", "-d", str(broken), "-c", str(schema)])
        assert result.exit_code == 1, result.output

    def test_no_data_source_exits_2(self, runner):
        assert runner.invoke(main, ["quality"]).exit_code == 2


class TestRecipe:
    def test_init_embeds_the_schema_init_writes_and_run_generates_it(
            self, runner, scaffold, tmp_path):
        schema, _ = scaffold
        recipe = tmp_path / "recipe.yaml"
        out = tmp_path / "recipe_out"
        result = runner.invoke(main, ["recipe", "init", "--schema-config", str(schema),
                                      "--seed", "7", "--output-dir", str(out),
                                      "--output", str(recipe)])
        assert result.exit_code == 0, result.output
        result = runner.invoke(main, ["recipe", "run", "--config", str(recipe)])
        assert result.exit_code == 0, result.output
        declared = yaml.safe_load(schema.read_text())["tables"]
        assert {p.stem for p in out.glob("*.csv")} == set(declared)

    def test_init_refuses_a_file_that_is_not_a_schema(self, runner, tmp_path):
        bogus = tmp_path / "bogus.yaml"
        bogus.write_text("- just\n- a list\n")
        result = runner.invoke(main, ["recipe", "init", "--schema-config", str(bogus),
                                      "--output", str(tmp_path / "r.yaml")])
        assert result.exit_code == 2, result.output


class TestExamples:
    def test_every_printed_command_is_listed(self, runner):
        printed = runner.invoke(main, ["examples"]).output
        for example in EXAMPLE_COMMANDS:
            assert example.command in printed

    @pytest.mark.parametrize("example", EXAMPLE_COMMANDS, ids=lambda e: e.scenario)
    def test_every_printed_command_runs(self, runner, example, tmp_path, monkeypatch):
        """Commands that need an LLM key or serve forever are parsed, not run."""
        monkeypatch.chdir(tmp_path)
        args = shlex.split(example.command)
        assert args[0] == "misata"
        args = args[1:]
        if example.caveat:
            args.append("--help")
        result = runner.invoke(main, args)
        assert result.exit_code == 0, result.output
