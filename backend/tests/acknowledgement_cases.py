"""
Acknowledgement shapes shared by the pure rules tests and the database tests.

One list, two consumers: `test_approval_rules.py` runs the service
validator over it and `test_matching_run_migration.py` runs the real CHECK
constraint over it, so the two layers are proved to agree on the same
cases. A change here changes both.

`SERVICE_STRICTER_REASONS` is deliberately not shared with the database
tests. The service refuses a reason made only of whitespace or invisible
format characters; the database CHECK uses PostgreSQL's non-space class and is
unchanged in this milestone, so it may accept some of them. The service is
the stricter layer, and the CHECK stays a backstop.
"""

import pytest


PROGRESS = {
    "type": "progress_decrease",
    "field": "current_progress",
    "previous_value": "100.00",
    "proposed_value": "40.00",
    "reason": "Re-inspection found the second bay not poured.",
}
STATUS = {
    "type": "completion_withdrawn",
    "field": "status",
    "previous_value": "completed",
    "proposed_value": "in_progress",
    "reason": "Activity reopened following the same re-inspection.",
}


def with_entry(base, **changes):
    entry = dict(base)

    for key, value in changes.items():
        if value is ...:
            entry.pop(key)
        else:
            entry[key] = value

    return entry


#: Accepted by the service validator and by the database CHECK.
VALID_ACKNOWLEDGEMENTS = [
    {"current_progress": PROGRESS},
    {"status": STATUS},
    {"current_progress": PROGRESS, "status": STATUS},
    {
        "current_progress": with_entry(
            PROGRESS, previous_value="0.01", proposed_value="0.00"
        )
    },
    {
        "current_progress": with_entry(
            PROGRESS, previous_value="99.99", proposed_value="5.50"
        )
    },
    {"status": with_entry(STATUS, proposed_value="not_started")},
    {"status": with_entry(STATUS, proposed_value="blocked")},
    {"status": with_entry(STATUS, proposed_value="on_hold")},
]

#: Refused by the service validator and by the database CHECK.
MALFORMED_ACKNOWLEDGEMENTS = [
    pytest.param({}, id="empty object"),
    pytest.param([], id="empty array"),
    pytest.param([PROGRESS], id="array of entries"),
    pytest.param("current_progress", id="top-level string"),
    pytest.param(5, id="top-level number"),
    pytest.param(True, id="top-level boolean"),
    pytest.param(
        {"current_progress": PROGRESS, "other": PROGRESS},
        id="extra top-level key",
    ),
    pytest.param({"other": PROGRESS}, id="unknown top-level key"),
    pytest.param({"progress": PROGRESS}, id="misspelled key"),
    pytest.param({"current_progress": None}, id="null entry"),
    pytest.param({"current_progress": []}, id="array entry"),
    pytest.param({"current_progress": "x"}, id="string entry"),
    pytest.param({"current_progress": {}}, id="empty entry"),
    pytest.param({"status": None}, id="null status entry"),
    pytest.param(
        {"current_progress": {**PROGRESS, "extra": "x"}},
        id="extra entry key",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, reason=...)},
        id="missing reason",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, type=...)},
        id="missing type",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, field=...)},
        id="missing field",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, previous_value=...)},
        id="missing previous_value",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, proposed_value=...)},
        id="missing proposed_value",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, previous_value=100)},
        id="previous_value a JSON number",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, proposed_value=40.0)},
        id="proposed_value a JSON number",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, reason=None)},
        id="reason null",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, reason=7)},
        id="reason a number",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, type=None)},
        id="type null",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, type="completion_withdrawn")},
        id="type for the other field",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, type="made_up")},
        id="unknown type",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, field="status")},
        id="field disagrees with key",
    ),
    pytest.param(
        {"status": with_entry(STATUS, type="progress_decrease")},
        id="status entry with progress type",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, reason="")},
        id="empty reason",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, reason="   ")},
        id="blank reason",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, reason="\n\t")},
        id="whitespace-only reason",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, previous_value="100")},
        id="no decimals",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, previous_value="100.0")},
        id="one decimal",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, previous_value="100.000")},
        id="three decimals",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, previous_value="100.01")},
        id="above 100",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, proposed_value="-1.00")},
        id="negative",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, proposed_value="05.00")},
        id="leading zero",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, proposed_value="abc")},
        id="not a number",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, proposed_value="40.00 ")},
        id="trailing space",
    ),
    pytest.param(
        {"current_progress": with_entry(PROGRESS, proposed_value="1e1.00")},
        id="exponent",
    ),
    pytest.param(
        {
            "current_progress": with_entry(
                PROGRESS, previous_value="40.00", proposed_value="40.00"
            )
        },
        id="equal values are not a decrease",
    ),
    pytest.param(
        {
            "current_progress": with_entry(
                PROGRESS, previous_value="40.00", proposed_value="100.00"
            )
        },
        id="an increase is not a regression",
    ),
    pytest.param(
        {"status": with_entry(STATUS, previous_value="in_progress")},
        id="status previous value not completed",
    ),
    pytest.param(
        {"status": with_entry(STATUS, proposed_value="completed")},
        id="status unchanged",
    ),
    pytest.param(
        {"status": with_entry(STATUS, proposed_value="unknown")},
        id="unknown is never written",
    ),
    pytest.param(
        {"status": with_entry(STATUS, proposed_value="made_up")},
        id="status outside the vocabulary",
    ),
    pytest.param(
        {"status": with_entry(STATUS, previous_value="Completed")},
        id="status wrong case",
    ),
    pytest.param(
        {"current_progress": PROGRESS, "status": {**STATUS, "extra": 1}},
        id="valid progress, malformed status",
    ),
    pytest.param(
        {"current_progress": {**PROGRESS, "reason": " "}, "status": STATUS},
        id="malformed progress, valid status",
    ),
]

#: Reasons the service refuses and the database CHECK may not.
SERVICE_STRICTER_REASONS = [
    pytest.param("\u200b", id="zero-width space"),
    pytest.param("\u200b\u200c\u200d", id="zero-width joiners"),
    pytest.param("\ufeff", id="byte order mark"),
    pytest.param("\u2060", id="word joiner"),
    pytest.param("\u00a0", id="no-break space"),
    pytest.param("\u3000", id="ideographic space"),
    pytest.param("\u2028", id="line separator"),
    pytest.param(" \u200b \t\n\u00a0", id="mixed invisible and space"),
    pytest.param("\x00", id="control character"),
]
