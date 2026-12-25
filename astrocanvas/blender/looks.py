"""Looks: named sets of settings on top of the plain ones in blender.json.

    "look": "cinematic",
    "looks": {"cinematic": {"extends": "cinematic_nebula", "lights": [...], ...only what differs...}}

"extends" starts from a preset: a file in presets/ next to this one, or a path to your own .json (relative to
blender.json). A preset can extend another one. It does not know the names of your objects, so it can say
"by_type": {"volume": {...}} for every enabled object of a type.
"""
import copy
import json
import os

PRESETS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "presets")


def strip_comments(node):
    """The settings without the keys that start with "_"."""
    if isinstance(node, dict):
        return {k: strip_comments(v) for k, v in node.items() if not k.startswith("_")}
    if isinstance(node, list):
        return [strip_comments(v) for v in node]
    return node


def merge(base, top):
    """`top` on `base`: dicts are merged, other values replaced; a dict of another "type" replaces the whole one."""
    if not (isinstance(base, dict) and isinstance(top, dict)) or top.get("type", base.get("type")) != base.get("type"):
        return copy.deepcopy(top)
    return {**base, **{k: merge(base.get(k), v) for k, v in top.items()}}


def preset_names() -> list:
    return sorted(f[:-5] for f in os.listdir(PRESETS) if f.endswith(".json"))


def _read_preset(name, folder):
    path = os.path.join(folder, name) if name.endswith(".json") else os.path.join(PRESETS, name + ".json")
    if not os.path.isfile(path):
        raise ValueError(f"extends {name!r}: no such preset. Use one of {preset_names()} or a path to a .json file")
    with open(path) as fh:
        return strip_comments(json.load(fh)), os.path.dirname(os.path.abspath(path))


def resolve(look: dict, folder: str, seen=()) -> dict:
    """A look with everything it extends filled in."""
    name = look.get("extends")
    if not name:
        return look
    if name in seen:
        raise ValueError(f"extends goes round in a circle: {' -> '.join([*seen, name])}")
    preset, preset_folder = _read_preset(name, folder)
    base = resolve(preset, preset_folder, (*seen, name))
    return merge(base, {k: v for k, v in look.items() if k != "extends"})


def apply_look(cfg: dict, folder: str = ".") -> dict:
    """The settings with the look that "look" names on top. No "look" or null: as they are."""
    name = cfg.get("look")
    if not name:
        return cfg
    if name not in cfg.get("looks", {}):
        raise ValueError(f"look {name!r} is not in blender.json 'looks' {sorted(cfg.get('looks', {}))}")
    look = dict(resolve(cfg["looks"][name], folder))
    by_type = look.pop("by_type", {})
    objects = {}
    for key, o in merge(cfg.get("objects", {}), look.get("objects", {})).items():
        if o.get("enabled", True) and o.get("type") in by_type:       # plain settings, then by_type, then the look's own
            objects[key] = merge(cfg.get("objects", {}).get(key, {"type": o["type"]}), by_type[o["type"]])
    return merge(merge(cfg, {"objects": objects}), look)
