import pytest

from apps import CHECK, dwmt, put, stale

PLUGIN = "import pytest\n@pytest.fixture\ndef value():\n    return {}\n"


@pytest.mark.parametrize("files, change", [
    ({"env/settings.py": "VALUE = 1\n", "test_x.py": "from env.settings import VALUE\n" + CHECK},
     ("env/settings.py", "VALUE = 2\n")),
    ({"mod.py": "VALUE = 1\n", "test_x.py": "import pytest\nVALUE = pytest.importorskip('mod').VALUE\n" + CHECK},
     ("mod.py", "VALUE = 2\n")),
    ({"plug.py": PLUGIN.format(1), "conftest.py": "pytest_plugins = ['plug']\n",
      "test_x.py": "def test_a(value):\n    assert value == 1\n"}, ("plug.py", PLUGIN.format(2))),
    ({"golden.md": "1", "test_x.py": "from pathlib import Path\nVALUE = int(Path('golden.md').read_text())\n" + CHECK},
     ("golden.md", "2")),
    ({"mod.py": "VALUE = 1\n", "tests/__init__.py": "import mod\n",
      "tests/test_x.py": "import sys\nVALUE = sys.modules['mod'].VALUE\n" + CHECK}, ("mod.py", "VALUE = 2\n")),
], ids=["package named env", "importorskip", "pytest_plugins", "markdown data", "parent init"])
def test_every_file_of_the_project_is_an_input(tmp_path, files, change):
    stale(tmp_path, files, change)


@pytest.mark.parametrize("name, config", [("PYTHON_APP_VALUE", None), ("PYTEST_APP_VALUE", None),
                                          ("APP_VALUE", '{"stack": "pytest", "env": ["APP_VALUE"]}')])
def test_watched_variable_invalidates(tmp_path, name, config):
    test = f"import os\nVALUE = int(os.environ.get('{name}', 1))\n" + CHECK
    stale(tmp_path, {"test_x.py": test}, None, config, **{name: "2"})


def test_virtual_environment_and_python_caches_are_not_inputs(tmp_path):
    app = tmp_path / "app"
    put(app, "pytest.ini", "[pytest]\n")
    put(app, "test_x.py", "def test_a():\n    pass\n")
    put(app, "sandbox/pyvenv.cfg", "home = nowhere\n")
    assert dwmt(tmp_path, "draft", "w", "test_x")[0] == 0
    put(app, "sandbox/lib/x.py", "VALUE = 2\n")
    put(app, ".git/index", "2")
    code, out = dwmt(tmp_path, "draft", "w", "test_x")
    assert code == 0 and "cached from" in out, out


def test_again_bypasses_a_green_result_without_a_limit(tmp_path):
    put(tmp_path / "site", "dep.py", "VALUE = 1\n")
    put(tmp_path / "app", "pytest.ini", "[pytest]\npythonpath = ../site\n")
    put(tmp_path / "app", "test_x.py", "from dep import VALUE\n" + CHECK)
    for number in range(3):
        code, out = dwmt(tmp_path, "draft", "w", "test_x", "--again", "outside dependency")
        assert code == 0 and "cached" not in out, out
    put(tmp_path / "site", "dep.py", "VALUE = 2\n")
    code, out = dwmt(tmp_path, "draft", "w", "test_x")
    assert code == 0 and "cached from" in out, out
    code, out = dwmt(tmp_path, "draft", "w", "test_x", "--again", "outside dependency")
    assert code == 1, out


def test_help_names_what_the_cache_cannot_see(tmp_path):
    put(tmp_path / "app", "pytest.ini", "[pytest]\n")
    code, out = dwmt(tmp_path, "draft", "--help")
    assert code == 0 and "outside the project" in " ".join(out.split()) and "--again" in out, out


def test_file_changed_during_every_run_is_named_and_not_remembered(tmp_path):
    app = tmp_path / "app"
    put(app, "pytest.ini", "[pytest]\npythonpath = .\n")
    put(app, "test_x.py", "import time\nfrom pathlib import Path\ndef test_a():\n"
                          "    Path('mod.txt').write_text(str(time.time_ns()))\n")
    for number in range(2):
        code, out = dwmt(tmp_path, "draft", "w", "test_x")
        assert code == 3 and "mod.txt" in out and "cached" not in out, f"got {code}:\n{out}"


def test_file_changed_during_run_is_not_green(tmp_path):
    app = tmp_path / "app"
    put(app, "pytest.ini", "[pytest]\npythonpath = .\n")
    put(app, "mod.py", "VALUE = 1\n")
    put(app, "test_x.py", "from pathlib import Path\nfrom mod import VALUE\ndef test_a():\n"
                          "    assert VALUE == 1\n    Path('mod.py').write_text('VALUE = 2\\n')\n")
    code, out = dwmt(tmp_path, "draft", "w", "test_x")
    assert code == 1 and "mod.py" in out, f"got {code}:\n{out}"


@pytest.mark.parametrize("change, reason", [
    (("data.txt", "2"), "non-python file or conftest changed (data.txt)"),
    (("conftest.py", "X = 2\n"), "non-python file or conftest changed (conftest.py)"),
    (("loose.py", "X = 2\n"), "no test imports the changed file (loose.py)"),
    (("test_x.py", "import subprocess\ndef test_a():\n    pass\n"), "dynamic import or plugin reachable from test_x.py"),
])
def test_affected_runs_everything_when_in_doubt(tmp_path, change, reason):
    app = tmp_path / "app"
    put(app, "pytest.ini", "[pytest]\npythonpath = .\n")
    for name, text in (("data.txt", "1"), ("conftest.py", "X = 1\n"), ("loose.py", "X = 1\n"),
                       ("test_x.py", "def test_a():\n    pass\n"), ("test_y.py", "def test_a():\n    pass\n")):
        put(app, name, text)
    assert dwmt(tmp_path, "final", "w")[0] == 0
    put(app, *change)
    code, out = dwmt(tmp_path, "draft", "w", "--affected")
    assert code == 0 and reason in out and "test_x.py: total 1" in out and "test_y.py: total 1" in out, out
