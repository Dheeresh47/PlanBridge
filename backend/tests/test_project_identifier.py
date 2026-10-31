"""
Tests for the project identifier guard on the Project model.

No database: these cover the domain protection, which is what refuses a
change before any SQL is emitted. The database-level constraints and the
concurrent-creation behaviour are covered in
test_origin_persistence_integration.py.

The guard is domain protection, not enforcement: raw SQL could still
change the column. That limitation is deliberate and recorded, because the
contract asks for the rule to be upheld by the application rather than for
a trigger.
"""

import pytest

from app.models import ImmutableProjectIdentifier, Project
from app.origin import normalize_identifier


class TestSettingAtCreation:
    def test_a_project_may_be_created_without_an_identifier(self):
        project = Project(name="No code")

        assert project.external_id is None
        assert project.external_id_normalized is None

    def test_an_identifier_is_preserved_as_supplied(self):
        project = Project(name="Coded", external_id="  P-1  ")

        assert project.external_id == "  P-1  "

    def test_the_normalized_copy_is_derived(self):
        project = Project(name="Coded", external_id="  P-1  ")

        assert project.external_id_normalized == "p-1"
        assert project.external_id_normalized == normalize_identifier(
            project.external_id
        )

    @pytest.mark.parametrize("blank", ["", "   ", "\t\n"])
    def test_a_blank_identifier_is_refused(self, blank):
        # Blank is not an identifier. Storing it as an empty string would
        # later compare equal to nothing meaningful.
        with pytest.raises(ValueError):
            Project(name="Blank", external_id=blank)

    def test_setting_an_identifier_later_is_allowed_while_unset(self):
        # Immutability binds a value that exists. A project with none is
        # not yet constrained by this guard; what prevents a later value
        # reaching an existing project is the absence of any workflow that
        # sets one, which this step deliberately does not add.
        project = Project(name="Later")
        project.external_id = "P-2"

        assert project.external_id == "P-2"
        assert project.external_id_normalized == "p-2"


class TestImmutability:
    def test_changing_a_set_identifier_is_refused(self):
        project = Project(name="Coded", external_id="P-1")

        with pytest.raises(ImmutableProjectIdentifier):
            project.external_id = "P-2"

    def test_the_value_survives_a_refused_change(self):
        project = Project(name="Coded", external_id="P-1")

        with pytest.raises(ImmutableProjectIdentifier):
            project.external_id = "P-2"

        assert project.external_id == "P-1"
        assert project.external_id_normalized == "p-1"

    def test_clearing_a_set_identifier_is_refused(self):
        project = Project(name="Coded", external_id="P-1")

        with pytest.raises(ImmutableProjectIdentifier):
            project.external_id = None

    def test_a_change_that_only_differs_in_case_is_still_a_change(self):
        # The stored value is the source's own spelling, so replacing it
        # changes what is displayed even where the comparison is unmoved.
        project = Project(name="Coded", external_id="P-1")

        with pytest.raises(ImmutableProjectIdentifier):
            project.external_id = "p-1"

    def test_reassigning_the_identical_value_is_not_a_change(self):
        project = Project(name="Coded", external_id="P-1")
        project.external_id = "P-1"

        assert project.external_id == "P-1"

    def test_the_error_names_both_values(self):
        project = Project(name="Coded", external_id="P-1")

        with pytest.raises(ImmutableProjectIdentifier) as raised:
            project.external_id = "P-9"

        message = str(raised.value)

        assert "P-1" in message
        assert "P-9" in message
