import importlib.util
import json
import os
from pathlib import Path
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[3]


def test_intervention_attribution_through_pytest_and_report(tmp_path, monkeypatch):
    source = tmp_path / "test_cases.py"
    source.write_text("""
from scripts.smart_finder_reporting import record_intervention

class TestCases:
    def test_direct(self):
        pass

    def test_recovered(self):
        record_intervention()

    def test_failed(self):
        record_intervention()
        record_intervention()
        assert False, 'expected failure after intervention'
""")
    result = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", "-p", "scripts.smart_finder_reporting",
         "--json-report", "--json-report-file=report.json", "--junitxml=report.xml", source.name],
        cwd=tmp_path, env={**os.environ, "PYTHONPATH": str(ROOT)}, capture_output=True, text=True,
    )
    assert result.returncode == 1 and "1 failed, 2 passed" in result.stdout, result.stdout
    sys_path = str(ROOT / "scripts")
    monkeypatch.syspath_prepend(sys_path)
    spec = importlib.util.spec_from_file_location("execute_for_finder", ROOT / "scripts/05_execute.py")
    execute = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(execute)

    from parallel import _report
    from scripts import report_html
    report = json.loads((tmp_path / "report.json").read_text())
    for test in report["tests"]:
        test["nodeid"] = "tests/generated/demo/" + test["nodeid"]
    counts = execute.parse_finder_counts(report)
    outcomes = execute.parse_results(report)
    assert sorted(counts.values()) == [0, 1, 2]
    metadata = [{"id": "unrelated", "title": "unexecuted case"}]
    single = execute._build_rows_html(outcomes, metadata, "demo", finder_counts=counts)
    monkeypatch.setattr(_report, "_scan_generated_groups", lambda: {"demo": [source]})
    monkeypatch.setattr(_report, "_load_cases_for_group", lambda _: metadata)
    parallel = _report.build_parallel_html(outcomes, report["summary"], "today", finder_counts=counts)
    for html in (single, parallel):
        assert html.count('<span class="finder-badge">') == 2
        assert "개입 1회" in html and "개입 2회" in html and "미개입" in html
        assert "unexecuted case" not in html
        assert 'data-status="fail"' in html
    legacy = report_html.case_row({}, "old", "passed")
    assert "기록 없음" in legacy and "미개입" not in legacy
