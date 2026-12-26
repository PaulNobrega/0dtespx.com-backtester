"""Strategy definition entry points (CONTRACT-2 merge gap, ENTRY-9, UI-14).

Every way a definition gets into the database -- ``POST /api/strategies``,
``PUT /api/strategies/{id}``, ``POST /api/strategies/import`` -- and
``POST /api/strategies/validate-definition`` check it with the generator's
single source of truth (``param_catalog.validate_definition``) plus the
catalog's per-value ranges, so a definition the generator refuses is rejected
with a readable reason instead of being stored and failing later. Strategy IDs
follow the builder's pattern, and the definition provenance (``source``,
``unsupported``, ``notes``) is stored and returned.
"""

import json
from pathlib import Path

import pytest

from backend import main
from backend.models import STRATEGY_ID_PATTERN, StrategyConfig, strategy_id_problem

ROOT = Path(__file__).resolve().parent.parent
SAMPLES = ROOT / "samples" / "strategies_import.json"

VALID = {"STRUCTURE": "pcs", "SHORT_PUT_DELTA": 0.1, "LONG_PUT_METHOD": "WIDTH", "LONG_PUT_VALUE": 5,
         "STOP_LOSS_PCT": 200, "PROFIT_TARGET_PCT": 50}


def entry(strategy_id="def_ok", name=None, signal_type="time", **params):
    return {"strategy_id": strategy_id, "name": name or strategy_id, "signal_type": signal_type,
            "parameters": {**VALID, **params}}


def bare(strategy_id, params, signal_type="time"):
    return {"strategy_id": strategy_id, "name": strategy_id, "signal_type": signal_type, "parameters": params}


def import_(api, strategies, **extra):
    response = api.post("/api/strategies/import", json={"strategies": strategies, **extra})
    assert response.status_code == 200, response.text
    return response.json()


def stored_ids(api):
    return {s["strategy_id"] for s in api.get("/api/strategies").json()}


def detail_text(response):
    detail = response.json()["detail"]
    if isinstance(detail, str):
        return detail
    assert all(isinstance(item.get("msg"), str) and item.get("loc") for item in detail), detail
    return " | ".join(item["msg"] for item in detail)


# ---------------------------------------------------------------------------
# Import: one check per entry, readable reasons, nothing half-stored
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("params, signal_type, reason", [
    ({k: v for k, v in VALID.items() if k != "STRUCTURE"}, "time", "STRUCTURE is required"),
    ({**VALID, "STRUCTURE": "naked_put"}, "time", "STRUCTURE"),
    ({**VALID, "SHORT_DELTA_STOP": 0.05}, "time", "SHORT_DELTA_STOP=0.05"),
    ({**VALID, "ORB_DIRECTION": "DOWN"}, "orb", "ORB_DIRECTION=DOWN contradicts STRUCTURE pcs"),
    (dict(VALID), "no_such_model", "Unknown entry model"),
    ({**VALID, "STOP_LOSS_PCT": 5000}, "time", "'STOP_LOSS_PCT' has an invalid value 5000"),
    ({**VALID, "NOT_A_PARAM": 1}, "time", "Unknown parameter 'NOT_A_PARAM'"),
])
def test_import_rejects_what_the_generator_refuses(api, params, signal_type, reason):
    result = import_(api, [bare("good_one", dict(VALID)), bare("bad_one", params, signal_type)])
    assert (result["imported"], result["created"], result["failed"]) == (1, 1, 1)
    ok, bad = result["results"]
    assert ok["ok"] and ok["action"] == "created" and ok["id"] and not ok["errors"]
    assert not bad["ok"] and bad["action"] is None and bad["id"] is None
    assert any(reason in msg for msg in bad["errors"]), bad["errors"]
    assert len(result["errors"]) == 1 and result["errors"][0].startswith("bad_one (bad_one): ")
    assert reason in result["errors"][0]
    assert stored_ids(api) == {"good_one"}


def test_import_rejects_an_unavailable_entry_model(api):
    from backend.signals.entrymodels import ENTRY_MODELS

    unavailable = [k for k, m in ENTRY_MODELS.items() if not m.available]
    if not unavailable:
        pytest.skip("every entry model is available in this catalog")
    result = import_(api, [bare("gated", dict(VALID), signal_type=unavailable[0])])
    assert result["imported"] == 0
    assert "not available on the 0dtespx platform" in result["errors"][0]
    assert stored_ids(api) == set()


def test_import_reports_malformed_entries_per_entry(api):
    result = import_(api, [
        "not an object",
        {"name": "no id", "parameters": dict(VALID)},
        {"strategy_id": "no_name", "parameters": dict(VALID)},
        {"strategy_id": "bad params", "name": "x", "parameters": []},
        entry("fine"),
    ])
    assert result["imported"] == 1 and result["failed"] == 4
    messages = [r["errors"] for r in result["results"]]
    assert messages[0] == ["Each strategy must be a JSON object."]
    assert any("strategy_id" in m for m in messages[1])
    assert any(m.startswith("name:") for m in messages[2])
    assert result["results"][4]["ok"]
    assert result["errors"][0].startswith("entry 1: ")
    assert stored_ids(api) == {"fine"}


def test_import_upserts_and_reports_created_and_updated(api):
    first = import_(api, [entry("a"), entry("b")])
    assert (first["created"], first["updated"]) == (2, 0)
    uuid_a = first["results"][0]["id"]
    second = import_(api, [entry("a", name="A renamed"), entry("c")])
    assert (second["imported"], second["created"], second["updated"]) == (2, 1, 1)
    assert second["results"][0]["id"] == uuid_a  # the UUID sweeps reference is kept
    assert api.get(f"/api/strategies/{uuid_a}").json()["name"] == "A renamed"


def test_import_repeated_ids_last_copy_wins(api):
    result = import_(api, [entry("dup", name="first"), entry("dup", name="second")])
    assert [r["action"] for r in result["results"]] == ["created", "updated"]
    assert "entry 1" in result["results"][1]["warnings"][-1]
    rows = api.get("/api/strategies").json()
    assert [r["name"] for r in rows] == ["second"]


def test_atomic_import_stores_nothing_when_one_entry_fails(api):
    result = import_(api, [entry("x1"), bare("x2", {"SHORT_PUT_DELTA": 0.1})], atomic=True)
    assert result["imported"] == 0 and result["failed"] == 2
    assert "atomic" in result["results"][0]["errors"][0]
    assert "STRUCTURE is required" in result["results"][1]["errors"][0]
    assert stored_ids(api) == set()
    # Without atomic the valid entry is stored.
    assert import_(api, [entry("x1"), bare("x2", {"SHORT_PUT_DELTA": 0.1})])["imported"] == 1


def test_import_never_stores_an_entry_whose_generation_fails(api, monkeypatch):
    real = main.generate_strategy_code

    def flaky(strategy_id, params):
        if strategy_id == "boom":
            raise RuntimeError("generator exploded")
        return real(strategy_id=strategy_id, params=params)

    monkeypatch.setattr(main, "generate_strategy_code", flaky)
    result = import_(api, [entry("boom"), entry("fine")])
    assert result["imported"] == 1
    assert "Could not generate Starlark: generator exploded" in result["results"][0]["errors"][0]
    assert stored_ids(api) == {"fine"}


def test_import_database_failure_stores_nothing(api, monkeypatch):
    calls = []
    real = api.db.save_strategies

    def broken(rows):
        calls.append(len(rows))
        # Store the first row, then fail: the transaction must roll it back.
        bad = [rows[0], {**rows[1], "signal_config": {"x": object()}}]
        return real(bad)

    monkeypatch.setattr(api.db, "save_strategies", broken)
    result = import_(api, [entry("t1"), entry("t2")])
    assert calls == [2]
    assert result["imported"] == 0 and result["failed"] == 2
    assert all("database write failed" in r["errors"][0] for r in result["results"])
    assert stored_ids(api) == set()


def test_save_strategies_is_one_transaction(api):
    with pytest.raises(TypeError):
        api.db.save_strategies([
            {"strategy_id": "ok", "name": "ok", "signal_type": "time", "signal_config": {}, "starlark_code": "#"},
            {"strategy_id": "bad", "name": "bad", "signal_type": "time", "signal_config": {"x": object()},
             "starlark_code": "#"},
        ])
    assert api.db.list_strategies() == []


# ---------------------------------------------------------------------------
# Schema 2.0 files and the canonical sample set
# ---------------------------------------------------------------------------


def test_import_the_canonical_sample_file(api):
    """samples/strategies_import.json imported as a whole file: every kept
    strategy is stored or refused with a precise reason; excluded rows are
    counted, never imported; provenance is stored."""
    data = json.loads(SAMPLES.read_text(encoding="utf-8"))
    response = api.post("/api/strategies/import", json=data)
    assert response.status_code == 200, response.text
    result = response.json()
    kept, excluded = data["strategies"], data.get("excluded") or []
    assert result["schema_version"] == data["schema_version"]
    assert result["excluded"] == len(excluded)
    assert len(result["results"]) == len(kept)
    assert result["imported"] + result["failed"] == len(kept)
    for r in result["results"]:
        assert r["ok"] or (r["errors"] and all(isinstance(m, str) and len(m) > 20 for m in r["errors"])), r
    rows = {s["strategy_id"]: s for s in api.get("/api/strategies").json()}
    assert set(rows) == {r["strategy_id"] for r in result["results"] if r["ok"]}
    assert not set(rows) & {e["strategy_id"] for e in excluded}
    for row in kept:
        stored = rows.get(row["strategy_id"])
        if stored is None:
            continue
        assert stored["source"] == row.get("source")
        assert stored["unsupported"] == row.get("unsupported")
        assert stored["notes"] == row.get("notes")
        assert stored["starlark_code"].startswith("# Auto-generated Starlark strategy")


def test_import_accepts_a_bare_list(api):
    response = api.post("/api/strategies/import", json=[entry("listed")])
    assert response.status_code == 200, response.text
    assert response.json()["imported"] == 1 and response.json()["excluded"] == 0


# ---------------------------------------------------------------------------
# ENTRY-9: source / unsupported / notes end to end
# ---------------------------------------------------------------------------


PROVENANCE = {
    "source": {"doc": "whispertrades_docs/whispertrades_ira_bots.md", "section": "### 7. IRA PCS", "quote": "q"},
    "unsupported": ["Short put delta bounds 5-11 (target 10 is used)"],
    "notes": "Derived from the WT bot.",
}


def test_provenance_is_stored_listed_and_detailed(api):
    result = import_(api, [{**entry("prov"), **PROVENANCE}])
    uuid = result["results"][0]["id"]
    detail = api.get(f"/api/strategies/{uuid}").json()
    listed = next(s for s in api.get("/api/strategies").json() if s["id"] == uuid)
    for row in (detail, listed):
        assert {k: row[k] for k in PROVENANCE} == PROVENANCE


def test_provenance_shapes_are_normalised(api):
    result = import_(api, [{**entry("shapes"), "source": "a plain string", "unsupported": "one item",
                            "notes": ["line 1", "line 2"]}])
    row = api.get(f"/api/strategies/{result['results'][0]['id']}").json()
    assert (row["source"], row["unsupported"], row["notes"]) == ("a plain string", ["one item"], "line 1\nline 2")
    plain = import_(api, [entry("none")])
    row = api.get(f"/api/strategies/{plain['results'][0]['id']}").json()
    assert (row["source"], row["unsupported"], row["notes"]) == (None, None, None)
    # Another JSON shape never blocks the import: it is kept as JSON text.
    odd = import_(api, [{**entry("odd_source"), "source": ["doc a", "doc b"]}])
    assert odd["imported"] == 1
    row = api.get(f"/api/strategies/{odd['results'][0]['id']}").json()
    assert json.loads(row["source"]) == ["doc a", "doc b"]


def test_export_import_round_trip_keeps_everything(api):
    """The UI exports ``{strategies: <GET /api/strategies>}`` and re-imports it."""
    import_(api, [{**entry("rt1"), **PROVENANCE}, entry("rt2", signal_type="orb", ORB_DIRECTION="UP")])
    exported = api.get("/api/strategies").json()
    api.delete("/api/strategies/all")
    result = import_(api, json.loads(json.dumps(exported)))
    assert (result["imported"], result["created"]) == (2, 2)
    again = {s["strategy_id"]: s for s in api.get("/api/strategies").json()}
    for before in exported:
        after = again[before["strategy_id"]]
        for key in ("name", "signal_type", "parameters", "source", "unsupported", "notes"):
            assert after[key] == before[key], key
        strip = lambda code: [l for l in code.splitlines() if not l.startswith("# Generated:")]
        assert strip(after["starlark_code"]) == strip(before["starlark_code"])


def test_legacy_database_gains_the_provenance_columns(tmp_path):
    import sqlite3

    from backend.database import Database

    path = tmp_path / "legacy.db"
    conn = sqlite3.connect(path)
    conn.execute("""CREATE TABLE strategies (id TEXT PRIMARY KEY, name TEXT NOT NULL, strategy_id TEXT NOT NULL,
                    signal_type TEXT NOT NULL, signal_config_json TEXT NOT NULL, starlark_code TEXT NOT NULL,
                    created_at TEXT NOT NULL, updated_at TEXT NOT NULL)""")
    conn.execute("INSERT INTO strategies VALUES ('u1', 'old', 'old', 'time', '{}', '#', 't', 't')")
    conn.commit()
    conn.close()
    db = Database(path)
    db.initialize()
    row = db.get_strategy("u1")
    assert (row["source_json"], row["unsupported_json"], row["notes"]) == (None, None, None)
    db.close()


# ---------------------------------------------------------------------------
# UI-14: strategy_id pattern on every entry point
# ---------------------------------------------------------------------------


BAD_IDS = ["has space", "new\nline", "tab\tid", "quote\"id", "semi;colon", "", "dot.id", "\u00e9t\u00e9",
           "x" * 129, "cr\rid", "nul\x00id"]


def test_pattern_matches_the_builder():
    """frontend/js/strategy_ui.js: STRATEGY_ID_PATTERN = /^[A-Za-z0-9_-]+$/."""
    assert STRATEGY_ID_PATTERN.pattern == r"^[A-Za-z0-9_-]+$"
    for good in ("abc", "A-b_9", "x" * 128):
        assert strategy_id_problem(good) is None
    for bad in BAD_IDS:
        assert strategy_id_problem(bad), bad
    # $ in a Python regex also matches before a trailing newline; fullmatch must not.
    assert strategy_id_problem("trailing\n")


@pytest.mark.parametrize("bad_id", BAD_IDS + ["trailing\n"])
def test_bad_ids_are_refused_everywhere(api, bad_id):
    result = import_(api, [entry(bad_id, name="bad"), entry("good_id")])
    assert result["imported"] == 1
    assert any("strategy_id" in m for m in result["results"][0]["errors"]), result["results"][0]
    response = api.post("/api/strategies", json=entry(bad_id, name="bad"))
    assert response.status_code == 422 and "strategy_id" in json.dumps(response.json()["detail"])
    checked = api.post("/api/strategies/validate-definition", json={
        "strategy_id": bad_id, "signal_type": "time", "parameters": dict(VALID)}).json()
    assert checked["valid"] is False and checked["starlark_code"] is None
    assert any("Strategy ID" in m for m in checked["errors"])
    assert stored_ids(api) == {"good_id"}


def test_strategy_config_model_refuses_bad_ids():
    with pytest.raises(ValueError):
        StrategyConfig.model_validate(entry("evil\nid"))
    assert StrategyConfig.model_validate({"id": "via_alias", "name": "n"}).strategy_id == "via_alias"


def test_legacy_row_with_a_bad_id_stays_editable_and_never_leaks(api):
    """A row stored before the ID rule: PUT still works, the header is sanitised."""
    uuid = api.db.save_strategy(strategy_id="legacy id\nwith newline", name="legacy", signal_type="time",
                                signal_config=dict(VALID), starlark_code="# old")
    response = api.put(f"/api/strategies/{uuid}", json={"name": "legacy", "parameters": dict(VALID),
                                                        "strategy_id": "legacy id\nwith newline"})
    assert response.status_code == 200, response.text
    code = response.json()["starlark_code"]
    header = [line for line in code.splitlines() if line.startswith("# Strategy ID:")]
    assert header == ["# Strategy ID: legacy_id_with_newline"]
    assert "with newline" not in code.replace("legacy_id_with_newline", "")


# ---------------------------------------------------------------------------
# POST /api/strategies (create) and PUT (update)
# ---------------------------------------------------------------------------


def test_create_returns_201_with_warnings(api):
    response = api.post("/api/strategies", json={**entry("created", ARM_PCT=20, TRAIL_PCT=10), **PROVENANCE})
    assert response.status_code == 201, response.text
    body = response.json()
    assert body["strategy_id"] == "created" and body["starlark_code"]
    assert any("ARM_PCT" in w for w in body["warnings"]), body["warnings"]  # no effect under standard
    assert {k: body[k] for k in PROVENANCE} == PROVENANCE
    assert stored_ids(api) == {"created"}


def test_create_refuses_an_existing_id_ignoring_case(api):
    assert api.post("/api/strategies", json=entry("Clash")).status_code == 201
    response = api.post("/api/strategies", json=entry("clash"))
    assert response.status_code == 409 and "'Clash' already exists" in response.json()["detail"]


def test_create_refuses_an_invalid_definition_with_a_422_list(api):
    response = api.post("/api/strategies", json=bare("nostruct", {"SHORT_PUT_DELTA": 0.1}))
    assert response.status_code == 422
    detail = response.json()["detail"]
    assert detail[0]["loc"] == ["body", "parameters"] and "STRUCTURE is required" in detail[0]["msg"]
    assert stored_ids(api) == set()


def test_update_validates_like_create(api):
    uuid = api.post("/api/strategies", json=entry("upd")).json()["id"]
    response = api.put(f"/api/strategies/{uuid}", json={"name": "upd", "parameters": {"SHORT_PUT_DELTA": 0.1}})
    assert response.status_code == 422 and "STRUCTURE is required" in detail_text(response)
    response = api.put(f"/api/strategies/{uuid}", json={"name": "upd", "parameters": {**VALID,
                                                                                    "SHORT_DELTA_STOP": 0.05}})
    assert response.status_code == 422 and "SHORT_DELTA_STOP" in detail_text(response)
    stored = api.get(f"/api/strategies/{uuid}").json()
    assert stored["parameters"] == VALID  # nothing half-stored


def test_update_keeps_id_and_entry_model_fixed(api):
    uuid = api.post("/api/strategies", json=entry("fixed")).json()["id"]
    response = api.put(f"/api/strategies/{uuid}", json={"name": "x", "strategy_id": "other",
                                                        "parameters": dict(VALID)})
    assert response.status_code == 422 and "fixed once saved" in detail_text(response)
    response = api.put(f"/api/strategies/{uuid}", json={"name": "x", "signal_type": "orb",
                                                        "parameters": dict(VALID)})
    assert response.status_code == 422 and "entry model is fixed" in detail_text(response)
    # The UI sends the stored values back: accepted.
    response = api.put(f"/api/strategies/{uuid}", json={"name": "renamed", "strategy_id": "fixed",
                                                        "signal_type": "time", "parameters": dict(VALID)})
    assert response.status_code == 200 and response.json()["name"] == "renamed"


def test_update_keeps_provenance_unless_sent(api):
    uuid = api.post("/api/strategies", json={**entry("keep"), **PROVENANCE}).json()["id"]
    # The builder's PUT carries no provenance: it is kept.
    response = api.put(f"/api/strategies/{uuid}", json={"name": "keep", "parameters": {**VALID, "VIX_MIN": 12}})
    assert response.status_code == 200, response.text
    assert {k: response.json()[k] for k in PROVENANCE} == PROVENANCE
    assert response.json()["parameters"]["VIX_MIN"] == 12
    # Sent explicitly: replaced (null clears).
    response = api.put(f"/api/strategies/{uuid}", json={"name": "keep", "parameters": dict(VALID),
                                                        "notes": "edited", "unsupported": None})
    row = api.get(f"/api/strategies/{uuid}").json()
    assert (row["notes"], row["unsupported"], row["source"]) == ("edited", None, PROVENANCE["source"])


def test_stored_definitions_are_canonical(api):
    result = import_(api, [bare("legacy_names", {"STRUCTURE": "PUT_CREDIT_SPREAD", "SHORT_PUT_DELTA": 0.1,
                                                  "LONG_PUT_DELTA": 0.05, "STOP_LOSS_PCT": 200,
                                                  "USE_TRAILING_STOP": True, "TRAIL_ARM_PCT": 30,
                                                  "TRAIL_PCT": 10}, signal_type="TIME")])
    assert result["imported"] == 1, result["errors"]
    row = api.get(f"/api/strategies/{result['results'][0]['id']}").json()
    assert row["signal_type"] == "time"
    p = row["parameters"]
    assert p["STRUCTURE"] == "pcs"
    assert (p["LONG_PUT_METHOD"], p["LONG_PUT_VALUE"]) == ("DELTA", 0.05) and "LONG_PUT_DELTA" not in p
    assert (p["EXIT_METHOD"], p["ARM_PCT"]) == ("trailing_profit", 30) and "USE_TRAILING_STOP" not in p


def test_graduated_schedules_through_the_api(api):
    """GRADUATED_SL steps are negative losses: accepted (any order or form) and stored as the canonical
    text sorted by minute. The old positive form and a step at minute 0 are refused with the explaining
    message, not the generic shape message; nothing of a refused definition is stored."""
    response = api.post("/api/strategies", json=entry("grad_sl", EXIT_METHOD="graduated_sl",
                                                     GRADUATED_SL=[[60, -100], [30, -200]]))
    assert response.status_code == 201, response.text
    uuid = response.json()["id"]
    assert api.get(f"/api/strategies/{uuid}").json()["parameters"]["GRADUATED_SL"] == "(30,-200),(60,-100)"
    refused = [
        ({"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,150),(60,100)"},
         "GRADUATED_SL steps are losses and must be negative: (30,-150) closes at a 150% loss through minute 30. "
         "(30,150) is refused. Written with each step in force from its minute on and STOP_LOSS_PCT=200 before "
         "the first (the old meaning)? In today's form that is (30,-200),(60,-150),(390,-100), and "
         "STOP_LOSS_PCT can then be removed (the last step lasts to the close)."),
        ({"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "(0,80),(30,50),(60,25)"},
         "In today's form that is (30,80),(60,50),(390,25)."),
        # one refusal per mistake, with the field's own example (a stop example is negative)
        ({"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": "soon"},
         "GRADUATED_TP is not a list of (minutes, %) pairs, e.g. \"(30,50),(60,25)\"."),
        ({"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30;-200)"},
         "GRADUATED_SL is not a list of (minutes, %) pairs, e.g. \"(30,-200),(60,-100)\"."),
        ({"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "(30,-200);(60,-100)"},
         "GRADUATED_SL is not a list of (minutes, %) pairs, e.g. \"(30,-200),(60,-100)\"."),
        ({"STRUCTURE": "put_debit_spread", "EXIT_METHOD": "graduated_sl", "GRADUATED_SL": "abc"},
         "GRADUATED_SL is not a list of (minutes, %) pairs, e.g. \"(30,-50),(60,-30)\"."),
        # a step that is not a pair: a readable refusal (it was an HTTP 500)
        ({"EXIT_METHOD": "graduated_sl", "GRADUATED_SL": [30, -150]},
         "GRADUATED_SL has a step that is not a (minutes, %) pair: 30. Write each step as (minutes, %), "
         "e.g. \"(30,-200),(60,-100)\"."),
        ({"EXIT_METHOD": "graduated_tp", "GRADUATED_TP": [[30, 50, 1]]},
         "GRADUATED_TP has a step that is not a (minutes, %) pair: [30, 50, 1]."),
        # a schedule the method does not read keeps the value-shape refusal
        ({"EXIT_METHOD": "standard", "GRADUATED_SL": "soon"},
         "'GRADUATED_SL' must be a list of (minutes, %) pairs, e.g. \"(30,-200),(60,-100)\"."),
    ]
    for params, reason in refused:
        response = api.post("/api/strategies", json=entry("grad_bad", **params))
        assert response.status_code == 422, response.text
        text = detail_text(response)
        assert reason in text, text
        if "must be a list" not in reason:
            assert "must be a list" not in text, text
        assert text.count("(minutes, %) pair") <= 1, text
    assert stored_ids(api) == {"grad_sl"}


@pytest.mark.parametrize("value, reason", [
    ([30, -150], "GRADUATED_SL has a step that is not a (minutes, %) pair: 30."),
    ("[30,-150]", "GRADUATED_SL has a step that is not a (minutes, %) pair: 30."),
    ([[30]], "GRADUATED_SL has a step that is not a (minutes, %) pair: [30]."),
    ("[(30,-150,1)]", "GRADUATED_SL has a step that is not a (minutes, %) pair: (30, -150, 1)."),
])
def test_a_schedule_step_that_is_not_a_pair_is_a_readable_refusal_everywhere(api, value, reason):
    """Validate, save and import answer a flat list or a step of the wrong length with the readable
    refusal (the message used to crash on its own "%)", an HTTP 500 / "Could not check")."""
    params = {**VALID, "EXIT_METHOD": "graduated_sl", "GRADUATED_SL": value}
    body = api.post("/api/strategies/validate-definition", json={
        "strategy_id": "draft", "signal_type": "time", "parameters": params})
    assert body.status_code == 200, body.text
    assert body.json()["valid"] is False and any(reason in m for m in body.json()["errors"]), body.json()
    response = api.post("/api/strategies", json=bare("grad_pair", params))
    assert response.status_code == 422, response.text
    assert reason in detail_text(response)
    result = import_(api, [bare("grad_pair", params)])
    assert result["imported"] == 0 and any(reason in m for m in result["results"][0]["errors"]), result
    assert not any("Could not check" in m or "ValueError" in m for m in result["results"][0]["errors"])
    assert stored_ids(api) == set()


# ---------------------------------------------------------------------------
# validate-definition
# ---------------------------------------------------------------------------


def test_validate_definition_reports_problems_without_code(api):
    body = api.post("/api/strategies/validate-definition", json={
        "strategy_id": "draft", "signal_type": "time", "parameters": {"SHORT_PUT_DELTA": 0.1}}).json()
    assert body["valid"] is False and body["starlark_code"] is None
    assert any("STRUCTURE is required" in m for m in body["errors"])
    assert body["data_source"] == "mock"


def test_validate_definition_structure_override_and_warnings(api):
    params = {k: v for k, v in VALID.items() if k != "STRUCTURE"}
    body = api.post("/api/strategies/validate-definition", json={
        "strategy_id": "draft", "signal_type": "time", "structure": "pcs",
        "parameters": {**params, "ARM_PCT": 20}}).json()
    assert body["valid"] is True, body
    assert body["data_source"] == "mock"
    assert body["code_bytes"] == len(body["starlark_code"].encode("utf-8"))
    assert any("ARM_PCT" in w for w in body["warnings"])


def test_platform_validation_answer_shapes():
    from packages.zerodtespx_api.dtespx_client.models import ValidationResult

    assert main._platform_validation({"ok": True}) == (True, [], [])
    assert main._platform_validation({"ok": False, "message": "line 3: bad"}) == (False, ["line 3: bad"], [])
    refused = ValidationResult(valid=False, error="invalid_source", message="line 9: undefined x")
    assert main._platform_validation(refused) == (False, ["line 9: undefined x"], [])
    mock = ValidationResult(valid=False, errors=["Starlark does not support imports"], warnings=[])
    assert main._platform_validation(mock) == (False, ["Starlark does not support imports"], [])
    assert main._platform_validation(ValidationResult(valid=True, warning="slow")) == (True, [], ["slow"])


# ---------------------------------------------------------------------------
# /api/signals: additive fields the builder uses to disable models
# ---------------------------------------------------------------------------


def test_signals_serve_availability_and_structure_bias(api):
    from backend.signals.entrymodels import ENTRY_MODELS, STRUCTURES

    body = api.get("/api/signals").json()
    models = {m["key"]: m for m in body["entry_models"]}
    assert set(models) == set(ENTRY_MODELS)
    for key, model in ENTRY_MODELS.items():
        served = models[key]
        assert served["available"] is model.available and served["needs_gate"] is model.needs_gate
        for name in ("params", "gate_params", "gate_defaults", "materialised"):
            if hasattr(model, name):
                assert served[name] == list(getattr(model, name)), name
        assert {"label", "description", "defaults"} <= set(served)
    structures = {s["value"]: s for s in body["structures"]}
    for key, spec in STRUCTURES.items():
        assert (structures[key]["bias"], structures[key]["effect"]) == (spec.bias, spec.effect)
    assert body["model_structures"]
