import json
from pathlib import Path

from verified_reply.cli import main
from verified_reply.host import Principals

WR = Path(__file__).resolve().parents[1]
POLICIES = WR / "policies"


def test_add_principal_prints_token_once_and_stores_only_its_hash(tmp_path, capsys):
    operator = tmp_path / "operator"
    for persona in ("priya-raman-support", "daniel-okafor-cfo"):
        assert main(["operator", "add-principal", "--persona", persona,
                     "--operator-dir", str(operator)]) == 0
    tokens = [line for line in capsys.readouterr().out.splitlines() if line and " " not in line]
    assert len(tokens) == 2
    stored = (operator / "principals.json").read_text(encoding="utf-8")
    assert all(token not in stored for token in tokens)
    principals = Principals.from_file(operator / "principals.json")
    assert principals.persona_for(tokens[0]) == "priya-raman-support"
    assert principals.persona_for(tokens[1]) == "daniel-okafor-cfo"


def test_operator_activate_and_reset(tmp_path):
    operator = tmp_path / "operator"
    common = ["--persona", "priya-raman-support", "--operator-dir", str(operator),
              "--policy-dir", str(POLICIES)]
    assert main(["operator", "activate", "--bundle", "priya-support.v2.json", *common]) == 0
    override = json.loads((operator / "active-policy.json").read_text(encoding="utf-8"))
    assert override["priya-raman-support"] == "priya-support.v2.json"
    assert main(["operator", "reset", *common]) == 0
    path = operator / "active-policy.json"
    if path.exists():
        assert "priya-raman-support" not in json.loads(path.read_text(encoding="utf-8"))


def test_verify_exit_code_follows_the_decision(tmp_path, capsys):
    script = json.loads((WR / "fixtures" / "plans" / "priya-refund-320.json").read_text(
        encoding="utf-8"))
    operator = tmp_path / "operator"
    codes = []
    for index, plan in enumerate(script["candidates"][:2]):
        plan_file = tmp_path / f"plan-{index}.json"
        plan_file.write_text(json.dumps(plan), encoding="utf-8")
        codes.append(main(["verify", "--case", "priya-refund-320", "--plan", str(plan_file),
                           "--operator-dir", str(operator)]))
    decisions = [json.loads(chunk)["decision"] for chunk in
                 capsys.readouterr().out.replace("}\n{", "}\n\x00{").split("\x00")]
    assert decisions == ["BLOCKED", "VERIFIED"]
    assert codes == [1, 0]


def test_demo_single_part_requires_a_running_verifier(monkeypatch, capsys):
    monkeypatch.delenv("VRL_VERIFIER_URL", raising=False)
    assert main(["demo", "--part", "1"]) == 2
    assert "verifier" in capsys.readouterr().err


def test_compare_and_mutation_check_succeed_on_the_approved_suite(capsys):
    assert main(["compare"]) == 0
    assert main(["mutation-check"]) == 0
    out = capsys.readouterr().out
    assert "SURVIVED" not in out and "CAUGHT" in out
