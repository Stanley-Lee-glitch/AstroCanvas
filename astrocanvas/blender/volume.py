"""The VDB sequences of a pipeline output folder as Blender volume objects."""
import json
import os

import bpy

from ..backend.export.manifest import read_sequence_manifest
from ..backend.export.vdb import read_vdb_metadata


def volume_files(vdb_folder: str, start_frame: int = 0, end_frame: int = None) -> dict:
    """{frame: [(vdb path, sidecar), ...]} of every volume stream in ``vdb_folder/sequence.json``."""
    manifest = read_sequence_manifest(vdb_folder, required=True)
    out = {}
    for rec in manifest.get("frames", []):
        if (start_frame is not None and rec["frame"] < start_frame) or (end_frame is not None and rec["frame"] > end_frame):
            continue
        for rel in rec.get("files", []):
            info = manifest.get("streams", {}).get(os.path.basename(os.path.dirname(rel)))
            if info and info.get("format", "vdb") == "vdb":
                path = os.path.join(os.path.abspath(vdb_folder), rel)
                out.setdefault(rec["frame"], []).append((path, read_vdb_metadata(path)))
    return out


def setup_volume_animation(vdb_folder: str, material=None, start_frame: int = 0, end_frame: int = None) -> dict:
    """
    One volume object per VDB stream in ``vdb_folder/sequence.json`` (e.g. one per AMR level).
    Blender plays the numbered files <dir>/<stream>_NNNN.vdb itself, so scene setup does not
    grow with the frame count. Each object gets its first sidecar (``.vdb.json``) as the
    custom property ``astrovis_meta``.

    material : None, a bpy Material for every object, or a callable
               ``material(obj, {frame: sidecar}) -> Material`` that builds one per object
               (amr_level_band_material returns one).

    Returns {frame: [objects]}.
    """
    manifest = read_sequence_manifest(vdb_folder, required=True)
    folder = os.path.abspath(vdb_folder)
    file_of = {}
    for rec in manifest.get("frames", []):
        for rel in rec.get("files", []):
            stream = os.path.basename(os.path.dirname(rel))
            if stream in manifest.get("streams", {}):
                file_of[(stream, rec["frame"])] = os.path.join(folder, rel)

    name = manifest.get("object_name") or "Volume"
    col = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    if col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)

    objects = {}
    print(f"\n{'='*50}")
    print(f"Setting up volume sequences from: {vdb_folder} ({'complete' if manifest.get('complete') else 'export still running'})")
    for stream, info in sorted(manifest.get("streams", {}).items()):
        if info.get("format", "vdb") != "vdb":       # meshes, particles, field lines: other objects read them
            continue
        frames = sorted(f for f in info["frames"]
                        if (start_frame is None or f >= start_frame) and (end_frame is None or f <= end_frame))
        if not frames:
            continue
        first, last = frames[0], frames[-1]
        vol = bpy.data.volumes.new(stream)
        vol.filepath = file_of[(stream, first)]
        vol.is_sequence = True
        # Blender reads file number (scene frame - frame_start + 1 + frame_offset):
        # with these values file N is shown on scene frame N.
        vol.frame_start = first
        vol.frame_offset = first - 1
        vol.frame_duration = last - first + 1
        vol.sequence_mode = "CLIP"
        obj = bpy.data.objects.new(stream, vol)
        col.objects.link(obj)

        metas = {f: read_vdb_metadata(file_of[(stream, f)], required=False) or {} for f in frames}
        obj["astrovis_meta"] = json.dumps(metas[first])
        obj["astrovis_stream"] = stream
        mat = material(obj, metas) if callable(material) else material
        if mat is not None:
            obj.data.materials.clear()
            obj.data.materials.append(mat)

        # hide the object on frames inside its range that have no file (gaps, late levels)
        present = set(frames)
        holes = [f for f in range(first, last + 1) if f not in present]
        if holes:
            for f in range(first, last + 1):
                obj.hide_render = obj.hide_viewport = f not in present
                obj.keyframe_insert(data_path="hide_render", frame=f)
                obj.keyframe_insert(data_path="hide_viewport", frame=f)
        for f in frames:
            objects.setdefault(f, []).append(obj)
        print(f"  {stream}: frames {first}..{last} ({len(frames)} files)")
    print(f"Volume sequences registered ({len(objects)} frames).")
    print(f"{'='*50}")
    return objects
