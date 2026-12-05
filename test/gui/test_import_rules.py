"""``import nanofactorysystem`` never imports Qt; the GUI imports offaxisholo / mira GUIs only
optionally (T192)."""

import ast
import subprocess
import sys
from pathlib import Path

PACKAGE = Path(__file__).resolve().parents[2] / "nanofactorysystem"


def test_import_loads_no_qt():
    code = ("import sys, nanofactorysystem, nanofactorysystem.experiment_spec, nanofactorysystem.gui; "
            "print(any(m.split('.')[0] in ('PySide6', 'pyqtgraph', 'nfqt') for m in sys.modules))")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip().splitlines()[-1] == "False"


def test_core_never_imports_the_gui_and_gui_imports_other_guis_lazily():
    gui_only = ("nanofactorysystem.gui", "PySide6", "pyqtgraph", "nfqt")
    for path in PACKAGE.rglob("*.py"):
        rel = path.relative_to(PACKAGE)
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        in_gui = rel.parts[0] == "gui"
        for node in tree.body:  # module-level imports only
            names = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
                names = [node.module]
            for name in names:
                if not in_gui:
                    assert not name.startswith(gui_only), f"{rel} imports {name}"
                else:
                    assert not name.startswith(("offaxisholo", "mira")), \
                        f"{rel} imports {name} at module level (must be optional)"
