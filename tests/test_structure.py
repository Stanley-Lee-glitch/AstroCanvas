"""The folder rules of Documentation/Architecture.md: which part of astrocanvas/ may import which."""
import ast
import pathlib
import re
import subprocess
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
PACKAGE = ROOT / "astrocanvas"

# folder (or file) -> the parts of astrocanvas/ it may import
ALLOWED = {
    "backend/registry.py": set(),
    "backend/settings.py": {"backend/registry.py"},
    "backend/load": {"backend/registry.py", "backend/settings.py"},
    "backend/calculate": {"backend/registry.py", "backend/settings.py", "backend/load"},
    "backend/export": {"backend/registry.py", "backend/settings.py", "backend/load", "backend/calculate"},
    "viewer": {"backend/load", "backend/calculate", "backend/export"},
    "blender": {"backend/load", "backend/calculate", "backend/export"},
}


def _part(path):
    rel = path.relative_to(PACKAGE).as_posix()
    return next((p for p in ALLOWED if rel == p or rel.startswith(p + "/")), rel)


def _imports(path):
    """The astrocanvas modules a file imports with "from .x import y", as paths."""
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.ImportFrom) and node.level:
            folder = path.parents[node.level - 1]
            base = folder.joinpath(*(node.module or "").split(".")) if node.module else folder
            for name in [None] if base.with_suffix(".py").is_file() else [a.name for a in node.names]:
                target = base.with_suffix(".py") if name is None else base / f"{name}.py"
                if target.is_file():
                    yield target


def test_each_layer_only_imports_the_layers_before_it():
    wrong = []
    for path in PACKAGE.rglob("*.py"):
        part = _part(path)
        if part in ALLOWED:
            wrong += [f"{path.relative_to(ROOT)} imports {t.relative_to(ROOT)}" for t in _imports(path)
                      if _part(t) != part and _part(t) not in ALLOWED[part]]
    assert not wrong, "\n".join(wrong)


def test_what_blender_reads_needs_only_numpy():
    """Blender's Python has numpy, but no scipy, numba, scikit-image, yt or openvdb."""
    code = ("import sys\n"
            "for m in ('scipy', 'numba', 'skimage', 'yt', 'openvdb', 'matplotlib', 'h5py'): sys.modules[m] = None\n"
            f"sys.path.insert(0, {str(ROOT)!r})\n"
            "from astrocanvas.backend.calculate import auto_camera, camera_path, surface\n"
            "from astrocanvas.backend.export import bands, h5, lines, manifest, vdb\n")
    subprocess.run([sys.executable, "-c", code], check=True)


def test_files_named_in_the_agent_rules_exist():
    named = re.findall(r"\b(?:Tools|tests|astrocanvas|Documentation|\.github)/[\w./-]+\.\w+", (ROOT / "AGENTS.md").read_text(encoding="utf-8"))
    missing = [n for n in named if not (ROOT / n).exists()]
    assert named and not missing, f"AGENTS.md names files that don't exist: {missing}"
