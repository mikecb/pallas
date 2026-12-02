"""A small OSCAL catalog with the shapes the real ones have: families,
enhancements, parameters to assign and to select, and a withdrawn control."""

from __future__ import annotations

import copy
import json

CATALOG = {
    "catalog": {
        "uuid": "8f2c1b9e-52a1-4a67-9d0e-3b1f6c7a9e10",
        "metadata": {
            "title": "Example Control Catalog",
            "last-modified": "2026-11-01T00:00:00Z",
            "version": "1.0",
            "oscal-version": "1.2.3",
        },
        "groups": [
            {
                "id": "ac",
                "class": "family",
                "title": "Access Control",
                "controls": [
                    {
                        "id": "ac-1",
                        "class": "base",
                        "title": "Account Management",
                        "params": [
                            {"id": "ac-1_prm_1", "label": "personnel or roles"},
                            {
                                "id": "ac-1_prm_2",
                                "select": {
                                    "how-many": "one-or-more",
                                    "choice": ["weekly", "{{ insert: param, ac-1_prm_3 }}"],
                                },
                            },
                            {"id": "ac-1_prm_3", "label": "another period"},
                        ],
                        "props": [
                            {"name": "label", "value": "AC-01", "class": "zero-padded"},
                            {"name": "label", "value": "AC-1"},
                        ],
                        "links": [
                            {"href": "#ac-2", "rel": "related"},
                            {"href": "#11111111-2222-4333-8444-555555555555", "rel": "reference"},
                        ],
                        "parts": [
                            {
                                "id": "ac-1_smt",
                                "name": "statement",
                                "parts": [
                                    {
                                        "id": "ac-1_smt.a",
                                        "name": "item",
                                        "props": [{"name": "label", "value": "a."}],
                                        "prose": "Require approval by {{ insert: param, ac-1_prm_1 }} for new accounts;",
                                    },
                                    {
                                        "id": "ac-1_smt.b",
                                        "name": "item",
                                        "props": [{"name": "label", "value": "b."}],
                                        "prose": "Review accounts:",
                                        "parts": [
                                            {
                                                "id": "ac-1_smt.b.1",
                                                "name": "item",
                                                "props": [{"name": "label", "value": "1."}],
                                                "prose": "{{ insert: param, ac-1_prm_2 }}.",
                                            }
                                        ],
                                    },
                                ],
                            },
                            {
                                "id": "ac-1_gdn",
                                "name": "guidance",
                                "prose": "Accounts include individual and shared accounts.",
                            },
                        ],
                        "controls": [
                            {
                                "id": "ac-1.1",
                                "class": "enhancement",
                                "title": "Automated Account Management",
                                "props": [{"name": "label", "value": "AC-1(1)"}],
                                "parts": [
                                    {
                                        "id": "ac-1.1_smt",
                                        "name": "statement",
                                        "prose": "Support account management with automated mechanisms.",
                                    }
                                ],
                            },
                            {
                                "id": "ac-1.2",
                                "class": "enhancement",
                                "title": "Shared Account Credentials",
                                "props": [
                                    {"name": "label", "value": "AC-1(2)"},
                                    {"name": "status", "value": "withdrawn"},
                                ],
                                "links": [{"href": "#ac-1_smt.b", "rel": "incorporated-into"}],
                            },
                        ],
                    },
                    {
                        "id": "ac-2",
                        "class": "base",
                        "title": "Least Privilege",
                        "props": [{"name": "label", "value": "AC-2"}],
                        "parts": [
                            {
                                "id": "ac-2_smt",
                                "name": "statement",
                                "prose": "Allow only the access a task needs.",
                            }
                        ],
                    },
                ],
            }
        ],
    }
}


def catalog(**changes) -> bytes:
    """The catalog as a file. `version` sets the version; `edit` is given the
    document to change in place."""
    doc = copy.deepcopy(CATALOG)
    if "version" in changes:
        doc["catalog"]["metadata"]["version"] = changes["version"]
    if "edit" in changes:
        changes["edit"](doc["catalog"])
    return json.dumps(doc).encode()


def other() -> bytes:
    """A second, differently shaped framework: outcomes, not controls."""

    def outcome(id: str, prose: str, **extra) -> dict:
        return {
            "id": id,
            "class": "outcome",
            "title": id,
            "props": [{"name": "label", "value": id}],
            "parts": [{"id": f"{id}_statement", "name": "statement", "prose": prose}],
            **extra,
        }

    doc = {
        "catalog": {
            "uuid": "0b7e5a52-6c1d-4a0f-8a55-0d3f6e1b2c33",
            "metadata": {
                "title": "Example Outcomes Framework",
                "last-modified": "2026-11-01T00:00:00Z",
                "version": "3",
                "oscal-version": "1.2.3",
            },
            "groups": [
                {
                    "id": "ID",
                    "class": "function",
                    "title": "IDENTITY",
                    "controls": [
                        outcome("ID.AM-01", "New accounts are approved before they are created"),
                        outcome("ID.AM-02", "Access is limited to what each task needs"),
                        outcome("ID.AM-03", "Visitors are escorted in the server room"),
                        outcome(
                            "ID.AM-09",
                            "Dropped",
                            links=[{"href": "ID.AM-01", "rel": "incorporated_into"}],
                        ),
                    ],
                }
            ],
        }
    }
    doc["catalog"]["groups"][0]["controls"][3]["props"].append(
        {"name": "status", "value": "withdrawn"}
    )
    return json.dumps(doc).encode()
