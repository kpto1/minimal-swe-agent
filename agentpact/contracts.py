"""Versioned requirements and externally scored JSON function cases."""
import json
import re


def canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def validate(contract):
    if not isinstance(contract, dict) or contract.get("version") != 1:
        raise ValueError("Contract requires version 1")
    for key in ("module", "function"):
        if not isinstance(contract.get(key), str) or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]*", contract[key]):
            raise ValueError("Contract module/function must be simple identifiers")
    cases, requirements = contract.get("cases"), contract.get("requirements")
    if not isinstance(cases, list) or not 1 <= len(cases) <= 100 or not isinstance(requirements, list) or not requirements:
        raise ValueError("Contract needs 1–100 cases and mapped requirements")
    ids = set()
    for c in cases:
        if not isinstance(c, dict) or not isinstance(c.get("id"), str) or not c["id"] or c["id"] in ids:
            raise ValueError("Case IDs must be unique nonempty strings")
        ids.add(c["id"])
        if not isinstance(c.get("args"), list) or not isinstance(c.get("kwargs", {}), dict):
            raise ValueError("Case args/kwargs must be JSON array/object")
        if ("expected" in c) == ("raises" in c):
            raise ValueError("Each case requires exactly one expected value or exception name")
        if "raises" in c and c["raises"] not in {"ValueError", "TypeError", "KeyError", "IndexError", "ZeroDivisionError"}:
            raise ValueError("Unsupported expected exception")
    mapped, requirement_ids = set(), set()
    for req in requirements:
        if not isinstance(req, dict) or not isinstance(req.get("id"), str) or req["id"] in requirement_ids or not req.get("text"):
            raise ValueError("Requirements need unique IDs and descriptions")
        requirement_ids.add(req["id"])
        if not isinstance(req.get("cases"), list) or not req["cases"] or not set(req["cases"]) <= ids:
            raise ValueError("Every requirement must map to existing cases")
        mapped.update(req["cases"])
    if mapped != ids:
        raise ValueError("Every case must map to a requirement")
    if len(canonical(contract).encode()) > 100_000:
        raise ValueError("Contract exceeds 100 KB")
    return contract


def inputs(contract):
    """Expected answers and requirement text NEVER enter the candidate container."""
    return {"module": contract["module"], "function": contract["function"],
            "cases": [{k: c[k] for k in ("id", "args", "kwargs") if k in c} for c in contract["cases"]]}


def grade(contract, observations):
    validate(contract)
    if not isinstance(observations, list) or len(observations) != len(contract["cases"]):
        raise ValueError("Missing/extra observations")
    observed = {}
    for row in observations:
        if not isinstance(row, dict) or not isinstance(row.get("id"), str) or row["id"] in observed:
            raise ValueError("Malformed/duplicate observations")
        observed[row["id"]] = row
    if set(observed) != {c["id"] for c in contract["cases"]}:
        raise ValueError("Observation IDs differ from case IDs")
    results = []
    for case in contract["cases"]:
        row = observed[case["id"]]
        expected = {"status": "exception", "exception": case["raises"]} if "raises" in case else {"status": "returned", "value": case["expected"]}
        actual = {k: v for k, v in row.items() if k != "id"}
        results.append({"id": case["id"], "passed": canonical(actual) == canonical(expected),
                        "expected": expected, "observed": actual})
    statuses = {r["id"]: r["passed"] for r in results}
    return {"status": "passed" if all(statuses.values()) else "failed", "cases": results,
            "requirements": [{**r, "passed": all(statuses[c] for c in r["cases"])} for r in contract["requirements"]]}
