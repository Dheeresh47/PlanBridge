"""
Tests for the origin-evidence migration.

Static, by necessity and by rule: the contract forbids test setup from
creating, dropping, truncating or migrating a database, so a test may not
run `alembic upgrade` itself. The upgrade and downgrade were exercised
against planbridge_test by hand, and the conftest prerequisite check fails
any integration run whose database is behind the latest revision, which is
what keeps the applied schema honest.

What is checked here is what static inspection can prove: that the
revision is chained to the right parent, that every upgrade operation has
a matching downgrade, and that the upgrade backfills nothing.
"""

import ast
import inspect
from pathlib import Path

import pytest
from alembic.config import Config
from alembic.script import ScriptDirectory


REVISION = "268e19f0b518"
PARENT = "0e8b1dbb8b0e"
LATER_HEAD = "a7c3e91d4b26"

BACKEND_DIR = Path(__file__).resolve().parents[1]
ALEMBIC_INI = BACKEND_DIR.parent / "alembic.ini"
MIGRATION = (
    BACKEND_DIR
    / "migrations"
    / "versions"
    / f"{REVISION}_add_project_origin_evidence.py"
)


@pytest.fixture(scope="module")
def migration_source() -> str:
    return MIGRATION.read_text(encoding="utf-8")


@pytest.fixture(scope="module")
def functions(migration_source):
    """
    The upgrade and downgrade bodies, as the file's own source text.

    Sliced by line number rather than unparsed from the syntax tree:
    `ast.unparse` rewrites string quoting, and these assertions are about
    the text the migration actually contains.
    """
    lines = migration_source.splitlines()
    bodies = {}

    for node in ast.parse(migration_source).body:
        if isinstance(node, ast.FunctionDef):
            bodies[node.name] = "\n".join(
                lines[node.lineno - 1 : node.end_lineno]
            )

    return bodies


class TestRevisionChain:
    def test_the_migration_exists(self):
        assert MIGRATION.is_file()

    def test_it_is_chained_to_the_previous_head(self, migration_source):
        assert f"revision: str = '{REVISION}'" in migration_source
        assert f"= '{PARENT}'" in migration_source

    def test_it_is_in_the_history_and_nothing_branches_from_it(self):
        script_directory = ScriptDirectory.from_config(
            Config(str(ALEMBIC_INI))
        )

        # A later revision (a7c3e91d4b26) now sits on top. This revision
        # must still be in the single linear history, with exactly one
        # child, and the history must still have exactly one head.
        children = [
            revision.revision
            for revision in script_directory.walk_revisions()
            if revision.down_revision == REVISION
        ]

        assert children == [LATER_HEAD]
        assert script_directory.get_heads() == [LATER_HEAD]

    def test_the_history_is_linear(self):
        script_directory = ScriptDirectory.from_config(
            Config(str(ALEMBIC_INI))
        )
        revisions = [
            revision.revision
            for revision in script_directory.walk_revisions()
        ]

        assert revisions == [LATER_HEAD, REVISION, PARENT, "47f8534a1543"]


class TestUpgradeContents:
    @pytest.mark.parametrize(
        "fragment",
        [
            '"projects"',
            '"external_id"',
            '"external_id_normalized"',
            "uq_project_external_id_normalized",
            '"progress_reports"',
            '"reported_project_id"',
            '"origin_assertions"',
            "uq_origin_assertion_report_sequence",
            "uq_origin_assertion_supersedes",
            "ck_origin_assertion_basis",
            "ck_origin_assertion_chain",
            "ck_origin_assertion_sequence_positive",
            "ix_origin_assertion_report",
        ],
    )
    def test_upgrade_names_every_specified_object(
        self, functions, fragment
    ):
        assert fragment in functions["upgrade"]

    def test_every_added_column_is_nullable(self, functions):
        upgrade = functions["upgrade"]

        # The three additions to existing tables must be nullable, so
        # existing rows stay valid without a default.
        for column in (
            "external_id",
            "external_id_normalized",
            "reported_project_id",
        ):
            index = upgrade.index(f'"{column}"')
            following = upgrade[index : index + 200]

            assert "nullable=True" in following, column

    def test_the_upgrade_backfills_nothing(self, functions):
        """
        No fabricated identifiers and no fabricated assertions.

        This is what leaves every already-imported report effectively
        unverified, so it is asserted rather than assumed: an upgrade that
        wrote rows could silently verify reports nobody has confirmed.
        """
        upgrade = functions["upgrade"]

        for forbidden in (
            "op.execute",
            "bulk_insert",
            "op.bulk_insert",
            "UPDATE",
            "INSERT",
        ):
            assert forbidden not in upgrade, forbidden


class TestReversibility:
    def test_downgrade_reverses_every_upgrade_operation(self, functions):
        downgrade = functions["downgrade"]

        for fragment in (
            'op.drop_table("origin_assertions")',
            'op.drop_column("progress_reports", "reported_project_id")',
            'op.drop_column("projects", "external_id_normalized")',
            'op.drop_column("projects", "external_id")',
            "uq_project_external_id_normalized",
            "ix_origin_assertion_report",
        ):
            assert fragment in downgrade, fragment

    def test_neither_direction_is_a_stub(self, functions):
        for name in ("upgrade", "downgrade"):
            assert "pass" not in functions[name].split("\n")[-1].strip()
            assert "op." in functions[name]

    def test_the_operation_counts_balance(self, functions):
        upgrade = functions["upgrade"]
        downgrade = functions["downgrade"]

        assert upgrade.count("op.add_column") == downgrade.count(
            "op.drop_column"
        )
        assert upgrade.count("op.create_table") == downgrade.count(
            "op.drop_table"
        )
        assert upgrade.count("op.create_index") == downgrade.count(
            "op.drop_index"
        )
        assert upgrade.count("op.create_unique_constraint") == (
            downgrade.count("op.drop_constraint")
        )


class TestModelAgreement:
    """The models and the migration must describe the same schema."""

    def test_model_tables_include_the_new_one(self):
        from app.models import OriginAssertion

        assert OriginAssertion.__tablename__ == "origin_assertions"

    def test_model_constraint_names_match_the_migration(self, functions):
        from app.models import OriginAssertion, Project

        names = {
            constraint.name
            for constraint in (
                *OriginAssertion.__table__.constraints,
                *Project.__table__.constraints,
            )
            if constraint.name
        }
        upgrade = functions["upgrade"]

        for name in names:
            if name.startswith(("uq_", "ck_")):
                assert name in upgrade, name

    def test_no_origin_state_column_exists_anywhere(self):
        from app.models import OriginAssertion, ProgressReport, Project

        for model in (Project, ProgressReport, OriginAssertion):
            assert "origin_state" not in model.__table__.columns

    def test_the_migration_adds_no_origin_state_column(
        self, migration_source
    ):
        assert "origin_state" not in migration_source

    def test_models_module_defines_the_guard(self):
        from app import models

        assert inspect.isclass(models.ImmutableProjectIdentifier)
        assert issubclass(models.ImmutableProjectIdentifier, ValueError)
