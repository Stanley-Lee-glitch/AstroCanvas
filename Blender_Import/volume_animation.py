import os
import sys
import tempfile

import json

import bpy
from ..Blender_Effect.object import set_object_shader
from ..Backend.vdb_io import read_vdb_metadata, read_sequence_manifest


def _filter_suppressed_vdb_stderr(stderr_text: str) -> str:
    visible_lines = []
    for line in stderr_text.splitlines(True):
        if "unsupported VDB file format" in line and "got version" in line:
            continue
        visible_lines.append(line)
    return "".join(visible_lines)


def _run_volume_import(filepath: str, suppress_vdb_warnings: bool):
    if not suppress_vdb_warnings:
        return bpy.ops.object.volume_import(
            filepath=filepath,
            use_sequence_detection=False,
        ), ""

    saved_stderr_fd = None
    try:
        stderr_fd = sys.stderr.fileno()
        saved_stderr_fd = os.dup(stderr_fd)
        captured_stderr_file = tempfile.TemporaryFile(mode="w+t")
    except (AttributeError, OSError, ValueError):
        if saved_stderr_fd is not None:
            os.close(saved_stderr_fd)
        return bpy.ops.object.volume_import(
            filepath=filepath,
            use_sequence_detection=False,
        ), ""

    with captured_stderr_file as captured_stderr:
        sys.stderr.flush()
        os.dup2(captured_stderr.fileno(), stderr_fd)
        try:
            result = bpy.ops.object.volume_import(
                filepath=filepath,
                use_sequence_detection=False,
            )
        finally:
            sys.stderr.flush()
            os.dup2(saved_stderr_fd, stderr_fd)
            os.close(saved_stderr_fd)

        captured_stderr.seek(0)
        return result, captured_stderr.read()


def _create_volume_object_from_filepath(filepath: str, name: str):
    vol_data = bpy.data.volumes.new(name=name)
    vol_data.filepath = filepath
    return bpy.data.objects.new(name=name, object_data=vol_data)


def _reset_imported_volume_transform(obj):
    obj.location = (0.0, 0.0, 0.0)
    obj.rotation_euler = (0.0, 0.0, 0.0)


def _cleanup_imported_objects(imported_objects):
    for imported_object in imported_objects:
        volume_data = imported_object.data
        bpy.data.objects.remove(imported_object, do_unlink=True)
        if volume_data is not None and volume_data.users == 0:
            bpy.data.volumes.remove(volume_data)


def _import_volume_object(filepath: str, name: str, suppress_vdb_warnings: bool):
    existing_object_ids = {existing.as_pointer() for existing in bpy.data.objects}
    result, captured_stderr = _run_volume_import(filepath, suppress_vdb_warnings)

    imported_objects = [
        existing for existing in bpy.data.objects
        if existing.as_pointer() not in existing_object_ids and existing.type == 'VOLUME'
    ]

    if 'FINISHED' in result and len(imported_objects) == 1:
        obj = imported_objects[0]
        obj.name = name
        obj.data.name = name
        _reset_imported_volume_transform(obj)
        if captured_stderr:
            visible_stderr = _filter_suppressed_vdb_stderr(captured_stderr)
            if visible_stderr:
                sys.stderr.write(visible_stderr)
        return obj

    if captured_stderr:
        sys.stderr.write(captured_stderr)

    if imported_objects:
        _cleanup_imported_objects(imported_objects)

    return _create_volume_object_from_filepath(filepath, name=name)


def attach_vdb_metadata(obj, filepath: str) -> dict:
    """
    Read the AstroCanvas sidecar ``<file>.vdb.json`` and store it on the object as the
    custom property ``astrovis_meta`` (JSON text), so later tools (materials, glass
    bands, cameras) can look up grid names, ranges and bounds. Returns the metadata,
    or {} with a warning when the sidecar is missing (file not exported by AstroCanvas).
    """
    meta = read_vdb_metadata(filepath, required=False)
    if meta is None:
        print(f"  Warning: no metadata sidecar for {os.path.basename(filepath)}; "
              f"re-export it with AstroCanvas to get {os.path.basename(filepath)}.json")
        return {}
    obj["astrovis_meta"] = json.dumps(meta)
    return meta


def get_vdb_metadata(obj) -> dict:
    """The sidecar metadata stored on a volume object by setup_volume_animation ({} if none)."""
    raw = obj.get("astrovis_meta") if obj is not None else None
    return json.loads(raw) if raw else {}


def _setup_stream_sequences(vdb_folder, manifest, material, start_frame, end_frame):
    """
    One volume object per stream in sequence.json. Blender plays the numbered files
    <dir>/<stream>_NNNN.vdb itself, so scene setup does not grow with the frame count.
    """
    folder = os.path.abspath(vdb_folder)
    file_of = {}
    for rec in manifest.get("frames", []):
        for rel in rec.get("files", []):
            stream = os.path.basename(os.path.dirname(rel))
            if stream in manifest.get("streams", {}):
                file_of[(stream, rec["frame"])] = os.path.join(folder, rel)

    material_fn = material if callable(material) and not isinstance(material, bpy.types.Material) else None
    name = manifest.get("object_name") or "Volume"
    col = bpy.data.collections.get(name) or bpy.data.collections.new(name)
    if col.name not in bpy.context.scene.collection.children:
        bpy.context.scene.collection.children.link(col)

    objects = {}
    print(f"\n{'='*50}")
    print(f"Setting up volume sequences from: {vdb_folder} ({'complete' if manifest.get('complete') else 'export still running'})")
    for stream, info in sorted(manifest.get("streams", {}).items()):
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
        if hasattr(material, "for_sequence"):
            mat = material.for_sequence(obj, metas)
        elif material_fn is not None:
            mat = material_fn(obj, metas[first], first)
        else:
            mat = material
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


def setup_volume_animation(
    vdb_folder: str,
    object_name: str = "Volume",
    material=None,
    suppress_vdb_warnings: bool = True,
    start_frame: int = 0,
    end_frame: int = None
    ) -> dict:
    """
    Sets up volume animation in Blender by importing VDB files per frame and
    controlling their visibility. Each object gets its AstroCanvas sidecar metadata
    (``<file>.vdb.json``) as the custom property ``astrovis_meta``.

    Layout is auto-detected from `vdb_folder`:
      - flat layout: one .vdb file directly in `vdb_folder` per frame
      - partitioned layout: frame_* subfolders, each containing one or more
        .vdb partitions (blocks, AMR levels) for that frame

    material : a bpy Material applied to every object, or a callable
               ``material(obj, meta, frame) -> Material`` that builds one per object
               from its sidecar metadata (e.g. ``amr_level_band_material(...)``).

    With a ``sequence.json`` in `vdb_folder` (every AstroCanvas export since the manifest
    was added), each stream (e.g. one AMR level) becomes ONE volume object playing its
    numbered files as a Blender VDB sequence. `material` may then also have a
    ``for_sequence(obj, {frame: meta})`` method (amr_level_band_material does) that
    builds one material for all frames.

    Returns {frame: [objects]}.
    """
    manifest = read_sequence_manifest(vdb_folder)
    if manifest is not None and manifest.get("streams"):
        return _setup_stream_sequences(vdb_folder, manifest, material, start_frame, end_frame)


    frame_to_filepaths = {}
    ## Auto-detect layout: frame_* subfolders containing .vdb files means
    ## each frame is split across multiple VDB partitions.
    subfolders = sorted([
        d for d in os.listdir(vdb_folder)
        if os.path.isdir(os.path.join(vdb_folder, d)) and d.startswith("frame_")
    ])
    multi_vdb_per_frame = any(
        any(f.endswith(".vdb") for f in os.listdir(os.path.join(vdb_folder, d)))
        for d in subfolders
    )

    ## Construct frame to filepaths mapping
    if multi_vdb_per_frame:
        for subfolder in subfolders:
            frame_num = int(subfolder.split("_")[1]) ## format: frame_000, frame_001, etc.
            current_frame_folder = os.path.join(vdb_folder, subfolder)
            vdb_files = sorted([f for f in os.listdir(current_frame_folder) if f.endswith(".vdb")])

            if vdb_files:
                frame_to_filepaths[frame_num] = [os.path.join(current_frame_folder, f) for f in vdb_files]
    else:
        vdb_files = sorted([f for f in os.listdir(vdb_folder) if f.endswith(".vdb")])
        for vdb_file in vdb_files:
            frame_num = int(os.path.splitext(vdb_file)[0].split("_")[-1]) ## format: volume_000.vdb
            frame_to_filepaths[frame_num] = [os.path.join(vdb_folder, vdb_file)]

    if not frame_to_filepaths:
        print("Warning: No valid VDB sequence data detected. Exiting.")
        return {}

    material_fn = material if callable(material) and not isinstance(material, bpy.types.Material) else None
    print(f"\n{'='*50}")
    print(f"Setting up volume animation from: {vdb_folder}")
    print(f"{'-'*50}")
    print(f"  Layout: {'partitioned (frame_*/*.vdb)' if multi_vdb_per_frame else 'flat (*.vdb)'}")
    print(f"  Frames detected: {len(frame_to_filepaths)}")
    print(f"  VDB files detected: {sum(len(files) for files in frame_to_filepaths.values())}")
    print(f"  Material: {'built per object' if material_fn else (material.name if material else 'none')}")
    print(f"{'-'*50}")

    objects = {}
    for frame_num, filepaths in sorted(frame_to_filepaths.items()):
        if start_frame is not None and frame_num < start_frame:
            continue
        if end_frame is not None and frame_num > end_frame:
            continue
        print(f"Processing Frame {frame_num:03d}: Importing {len(filepaths)} VDB partitions...")

        ## Create collection for this frame
        col = bpy.data.collections.new(f"frame_{frame_num:03d}")
        bpy.context.scene.collection.children.link(col)

        ## Import VDB files for this frame
        objs = []
        for filepath in filepaths:
            name = os.path.splitext(os.path.basename(filepath))[0]
            obj = _import_volume_object(filepath, name, suppress_vdb_warnings)
            meta = attach_vdb_metadata(obj, filepath)
            if material_fn is not None:
                mat = material_fn(obj, meta, frame_num)
                obj.data.materials.clear()
                obj.data.materials.append(mat)
            else:
                set_object_shader(obj, material)

            for existing_collection in list(obj.users_collection):
                existing_collection.objects.unlink(obj)
            col.objects.link(obj)
            objs.append(obj)

        ## Visibility control: each frame's objects are shown only on that frame
        for obj in objs:
            for hidden, fr in ((True, 0), (False, frame_num), (True, frame_num + 1)):
                obj.hide_viewport = hidden
                obj.hide_render = hidden
                obj.keyframe_insert(data_path="hide_viewport", frame=fr)
                obj.keyframe_insert(data_path="hide_render", frame=fr)
        objects[frame_num] = objs

    print(f"Volume animation registered ({len(objects)} frames).")
    print(f"{'='*50}")
    return objects
