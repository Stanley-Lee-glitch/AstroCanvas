"""
Triangle meshes: the ``SurfaceData`` container, and joining the meshes of several AMR levels.
numpy only, because Blender reads this module too. field_ops.grid_to_surface makes the meshes.
"""

from dataclasses import dataclass, field
from typing import Dict

import numpy as np


@dataclass
class SurfaceData:
    vertices: np.ndarray       # (N,3)
    faces: np.ndarray          # (M,3)
    normals: np.ndarray = None # optional, (N,3)
    # optional per-vertex values {name: (N,)}; Blender gets them as point attributes
    attributes: Dict[str, np.ndarray] = field(default_factory=dict)


def merge_surfaces(surfaces):
    """Concatenate SurfaceData objects into one."""
    surfaces = [s for s in surfaces if s is not None and np.asarray(s.vertices).size and np.asarray(s.faces).size]
    if not surfaces:
        raise ValueError("No valid surfaces to merge.")
    if len(surfaces) == 1:
        return surfaces[0]
    vertices, faces, normals, offset = [], [], [], 0
    for s in surfaces:
        v = np.asarray(s.vertices, dtype=float)
        vertices.append(v)
        faces.append(np.asarray(s.faces, dtype=int) + offset)
        if s.normals is not None:
            normals.append(np.asarray(s.normals, dtype=float))
        offset += v.shape[0]
    return type(surfaces[0])(vertices=np.concatenate(vertices), faces=np.concatenate(faces),
                             normals=np.concatenate(normals) if len(normals) == len(vertices) else None)


def drop_faces_inside(surface, left_edge, right_edge):
    """Remove triangles whose centroid lies inside the box (covered by a finer AMR level)."""
    if surface is None:
        return None
    v = np.asarray(surface.vertices, dtype=float)
    f = np.asarray(surface.faces, dtype=int)
    c = v[f].mean(axis=1)
    keep = ~np.all((c > np.asarray(left_edge)) & (c < np.asarray(right_edge)), axis=1)
    return type(surface)(vertices=v, faces=f[keep], normals=surface.normals)
