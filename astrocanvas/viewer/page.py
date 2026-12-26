"""The text of the web page: viewer.html with the look presets of Blender in it (standard library only)."""
import json
import pathlib

HERE = pathlib.Path(__file__).resolve().parent
PRESETS = HERE.parent / "blender" / "presets"


def page_html() -> str:
    """viewer.html for a page folder. The page stands alone, so a look in blender.json that "extends" a preset of
    blender/presets/ finds it in the page itself."""
    presets = {p.stem: json.loads(p.read_text(encoding="utf-8")) for p in sorted(PRESETS.glob("*.json"))}
    html = (HERE / "viewer.html").read_text(encoding="utf-8")
    if html.count("const PRESETS = {};") != 1:
        raise RuntimeError("viewer.html needs one line 'const PRESETS = {};'")
    return html.replace("const PRESETS = {};", f"const PRESETS = {json.dumps(presets, ensure_ascii=False)};")
