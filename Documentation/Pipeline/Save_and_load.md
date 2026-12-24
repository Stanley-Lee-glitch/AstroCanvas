# Exporting or Saving Backend Data

*Covers `astrocanvas/backend/export/h5.py`*

The HDF5 format of the `surface` and `particles` export objects: it saves/loads `SPHParticleData` and `SurfaceData` objects, with any number of frames. Blender reads it for mesh and particle animation. Volumes are written as VDB (`export/vdb.py`) and magnetic field lines have their own `.h5` layout (`export/lines.py`), not here.

## File format

```
/{object_name}/                  attrs: type ("Particles"|"Surface"), frames (int)
    /frame_0/
        ... type-specific datasets/groups (see below) ...
    /frame_1/
        ...
```

- **Particles** (`SPHParticleData`): datasets `coordinates`, `masses`, `densities`, `smoothing_lengths`, `fields/*`; attrs `time`, `units` (JSON), `left_edge`, `right_edge`, `kernel_gamma` (files without it are read with SWIFT's value).
- **Surface** (`SurfaceData`): datasets `vertices`, `faces`, optional `normals`, `fields/*` (per-vertex attributes).

## Main Function: Save and Load

### `save(file_path, data, mode="w", compression="gzip", compression_opts=4)`

`data` is `{object_name: instance_or_list_of_instances}` — a list represents animation frames, and must be a single consistent type per object.  
`mode="a"` appends/replaces named objects while leaving other objects in an existing file untouched while `mode="w"` overwrites the whole file.

```python
save("scene.hdf5", {
    "Planet_Surface": [surface_frame_0, surface_frame_1, ...],
    "Dust":           [particles_frame_0, particles_frame_1, ...],
})
```

### `load(file_path, object_names=None) -> dict`

`object_names` restricts loading to a subset (default: everything in the file). Returns `{object_name: [instances...]}`.

## Notes

- Compression (`gzip` by default) applies only to non-scalar array datasets; scalar arrays are stored uncompressed.
- Unit dicts (yt unit objects) are stored as JSON via `str()` — this preserves the *display* representation but not necessarily round-trippable unit objects; if you need to reconstruct actual `yt` unit-aware quantities from a loaded file, you'll need to re-parse these strings.