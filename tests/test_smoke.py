import subprocess
import sys

import clinical_data_mcp


def test_package_imports_with_version() -> None:
    assert clinical_data_mcp.__version__.count(".") == 2


def test_module_entry_point_runs() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "clinical_data_mcp"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr
    assert clinical_data_mcp.__version__ in result.stdout
