## This module provides functions to create volume and mesh materials in Blender, including
#  - create_volume_materials: Create individual volume materials for multiple species.
#  - create_mesh_materials: Create individual Principled BSDF mesh materials for multiple species.
#  - create_combined_grid_material: Create combined volume materials from multiple VDB grids via binary tree reduction.
#  - create_field_volume_material: Create continuous field-driven volume materials using a matplotlib colormap.
#  - create_transparent_mesh_materials: Create Principled BSDF mesh materials with Fresnel-driven transparency.
#  - create_band_material: Emission-only volume material made of Gaussian bands (yt / swiftsimio layers),
#    with optional fade sphere, AMR level blending and absorption. Used for glass bands and AMR levels.
#  - amr_level_band_material: per-object builder for setup_volume_animation on AMR level exports.


import bpy
import colorsys
from typing import Union
import numpy as np

## Node creation helpers

def _add_output_node(
    nt: bpy.types.NodeTree,
    location: tuple = (400, 0),
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeOutputMaterial")
    node.location = location
    return node


def _add_volume_principled(
    nt: bpy.types.NodeTree,
    density: float = 0.0,
    location: tuple = (100, 0),
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeVolumePrincipled")
    node.location = location
    node.inputs["Density"].default_value = density
    return node


def _add_attr_node(
    nt: bpy.types.NodeTree,
    attribute_name: str,
    location: tuple = (-400, 0),
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeAttribute")
    node.attribute_name = attribute_name
    node.location = location
    return node


def _add_map_range(
    nt: bpy.types.NodeTree,
    from_min: float = 0.0,
    from_max: float = 1.0,
    to_min: float = 0.0,
    to_max: float = 1.0,
    clamp: bool = True,
    location: tuple = (-550, 0),
    interpolation: str = "SMOOTHERSTEP" 
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeMapRange")
    node.location = location
    node.clamp = clamp
    node.inputs["From Min"].default_value = from_min
    node.inputs["From Max"].default_value = from_max
    node.inputs["To Min"].default_value = to_min
    node.inputs["To Max"].default_value = to_max
    node.interpolation_type = interpolation

    return node


def _add_color_ramp(
    nt: bpy.types.NodeTree,
    stops: list[tuple],
    interpolation: str = "LINEAR",
    location: tuple = (-200, 200),
) -> bpy.types.Node:
    """
    Create a ColorRamp node from a list of stops.

    Args:
        stops: list of (position, R, G, B, A) tuples, at least 2 entries.
               Use `sample_matplotlib_cmap` to build this.
        interpolation: ColorRamp interpolation mode.

    Returns:
        The ColorRamp node.
    """
    node = nt.nodes.new("ShaderNodeValToRGB")
    node.location = location
    node.color_ramp.interpolation = interpolation

    # Remove all but the first element (Blender always keeps at least one)
    while len(node.color_ramp.elements) > 1:
        node.color_ramp.elements.remove(node.color_ramp.elements[1])

    # Set the first stop
    node.color_ramp.elements[0].position = stops[0][0]
    node.color_ramp.elements[0].color = stops[0][1:]

    # Add remaining stops
    for pos, r, g, b, a in stops[1:]:
        el = node.color_ramp.elements.new(pos)
        el.color = (r, g, b, a)

    return node


def _add_emission_math(
    nt: bpy.types.NodeTree,
    multiplier: float = 0.1,
    location: tuple = (-200, -200),
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeMath")
    node.operation = "MULTIPLY"
    node.inputs[1].default_value = multiplier
    node.location = location
    return node


def _add_principled_bsdf(
    nt: bpy.types.NodeTree,
    base_color: tuple = (0.54, 0.20, 0.0, 1.0),
    emission_color: tuple = (0.57, 0.15, 0.0, 1.0),
    emission_strength: float = 0.15,
    metallic: float = 0.0,
    roughness: float = 1.0,
    ior: float = 1.5,
    alpha: float = 1.0,
    location: tuple = (0, 0),
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeBsdfPrincipled")
    node.location = location
    node.inputs["Base Color"].default_value = base_color
    node.inputs["Metallic"].default_value = metallic
    node.inputs["Roughness"].default_value = roughness
    node.inputs["IOR"].default_value = ior
    node.inputs["Alpha"].default_value = alpha
    node.inputs["Emission Color"].default_value = emission_color
    node.inputs["Emission Strength"].default_value = emission_strength
    return node

def _add_fresnel_node(
    nt: bpy.types.NodeTree,
    location: tuple = (0, 0),
    ior: float = 1.1
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeFresnel")
    node.location = location
    node.inputs["IOR"].default_value = ior
    return node

def _add_add_shader(
    nt: bpy.types.NodeTree,
    location: tuple = (0, 0),
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeAddShader")
    node.location = location
    return node

def _add_mix_shader(
    nt: bpy.types.NodeTree,
    location: tuple = (0, 0),
) -> bpy.types.Node:
    node = nt.nodes.new("ShaderNodeMixShader")
    node.location = location
    return node


##  Utility helpers

def _clear_node_tree(nt: bpy.types.NodeTree) -> None:
    """Remove all nodes from a node tree."""
    for node in nt.nodes:
        nt.nodes.remove(node)


def _get_or_create_material(mat_name: str) -> bpy.types.Material:
    """Remove any existing material with this name, then create a fresh one."""
    existing = bpy.data.materials.get(mat_name)
    if existing is not None:
        bpy.data.materials.remove(existing)
    mat = bpy.data.materials.new(mat_name)
    mat.use_nodes = True
    return mat


def _normalize_species_names(
    species_names: Union[str, bpy.types.Object, list[str], list[bpy.types.Object]]
) -> list[str]:
    """
    Normalize any accepted species/object input shape into a flat list of name strings.

    Accepts: a single name string, a single bpy.types.Object, or a list mixing
    either of those, in any combination.
    """
    if isinstance(species_names, str):
        return [species_names]
    elif isinstance(species_names, bpy.types.Object):
        return [species_names.name]
    elif isinstance(species_names, list):
        return [obj.name if isinstance(obj, bpy.types.Object) else obj for obj in species_names]
    else:
        raise TypeError(
            f"species_names must be a str, bpy.types.Object, or list of either; got {type(species_names)}"
        )


def _apply_material_to_object(name: str, mat: bpy.types.Material) -> bool:
    """Apply `mat` to bpy.data.objects[name].data if the object exists. Returns success."""
    obj = bpy.data.objects.get(name)
    if obj is None:
        print(f"  Warning: Object '{name}' not found in bpy.data.objects. Material '{mat.name}' not applied.")
        return False
    obj.data.materials.clear()
    obj.data.materials.append(mat)
    print(f"  Applied '{mat.name}' to object '{obj.name}'.")
    return True


def _apply_or_keep(name: str, mat: bpy.types.Material, apply: bool):
    """
    apply=True: put `mat` on object `name` (returns True/False for success).
    Otherwise, or when the object is missing, the material has no users, and Blender drops
    data with no users when the .blend is saved. Give it a fake user so it is kept
    (returns None when apply=False).
    """
    applied = _apply_material_to_object(name, mat) if apply else None
    if not applied:
        mat.use_fake_user = True
    return applied


## Colour helpers

def sample_matplotlib_cmap(
    cmap_name: str = "viridis",
    n_stops: int = 8,
) -> list[tuple]:
    """
    Sample a matplotlib colormap to produce ColorRamp stops.

    Args:
        cmap_name: matplotlib colormap name e.g. 'viridis', 'inferno', 'magma'
        n_stops:   number of stops to sample

    Returns:
        List of (R, G, B, A) tuples with values in [0, 1].
    """
    from .colormaps import get_cmap
    cmap = get_cmap(cmap_name)
    return [cmap(t) for t in np.linspace(0, 1, n_stops)]


def autogenerate_colors(n: int, alpha: float = 1.0) -> list[tuple]:
    """Generate N evenly-spaced HSV colors, returned as list of (R, G, B, A)."""
    return [colorsys.hsv_to_rgb(i / n, 0.6, 1) + (alpha,) for i in range(n)]


#  Public shader factories

def create_volume_materials(
    species_names: Union[str, bpy.types.Object, list[str], list[bpy.types.Object]],
    field_attribute: str = "density",
    species_colors_map: dict[str, tuple] = None,
    emission_multiplier: float = 0.1,
    apply: bool = True,
) -> dict[str, tuple]:
    """
    Create volume materials for one or more species.
    Existing materials with the same name will be overwritten.

    Args:
        species_names:       (list of) object/species name(s), or bpy.types.Object(s)
        field_attribute:     attribute field to visualise for all species
        species_colors_map:  optional dict mapping species_name to (R, G, B, A) color tuple
        emission_multiplier: scaling for emission strength
        apply:                if True, apply each material directly to the matching object

    Returns:
        dict: {species_name: (bpy_material, applied)}
    """
    species_names = _normalize_species_names(species_names)
    N = len(species_names)

    if species_colors_map is None:
        colors = autogenerate_colors(N)
        species_colors_map = {name: colors[i] for i, name in enumerate(species_names)}

    print(f"\n{'='*50}")
    print(f"Creating volume materials for species: {species_names}")
    print("-" * 50)
    print(f"  Field attribute: {field_attribute}")
    print(f"  Colors: {species_colors_map}")
    print(f"  Emission multiplier: {emission_multiplier}")
    print("-" * 50)

    stops = {
        name: [(0.0, *species_colors_map[name]), (1.0, *species_colors_map[name])]
        for name in species_names
    }

    materials = {}

    for name in species_names:
        mat = _get_or_create_material(f"{name}_volmat")
        nt = mat.node_tree
        _clear_node_tree(nt)

        # Nodes
        output_node  = _add_output_node(nt, location=(400, 0))
        volume_node  = _add_volume_principled(nt, location=(100, 0))
        attr_node    = _add_attr_node(nt, field_attribute, location=(-400, 0))
        ramp_node    = _add_color_ramp(nt, stops[name], location=(-200, 200))
        math_node    = _add_emission_math(nt, emission_multiplier, location=(-200, -200))

        # Links
        nt.links.new(attr_node.outputs["Fac"],   math_node.inputs[0])
        nt.links.new(attr_node.outputs["Fac"],   ramp_node.inputs["Fac"])
        nt.links.new(math_node.outputs[0],       volume_node.inputs["Emission Strength"])
        nt.links.new(ramp_node.outputs["Color"], volume_node.inputs["Emission Color"])
        nt.links.new(volume_node.outputs["Volume"], output_node.inputs["Volume"])

        print(f"Created volume material '{mat.name}' for species '{name}'.")
        applied = _apply_or_keep(name, mat, apply)
        materials[name] = (mat, applied)

    print("=" * 50)

    return materials


def create_mesh_materials(
    species_names: Union[str, bpy.types.Object, list[str], list[bpy.types.Object]],
    base_color: dict[str, tuple] = None,
    emission_color: dict[str, tuple] = None,
    emission_strength: float = 0.15,
    apply: bool = True,
) -> dict[str, tuple]:
    """
    Create Principled BSDF mesh materials for one or more species.

    Args:
        species_names:      (list of) object/species name(s), or bpy.types.Object(s)
        base_color:         dict mapping species names to (R, G, B, A) base color tuples
        emission_color:     dict mapping species names to (R, G, B, A) emission color tuples
        emission_strength:  emission strength
        apply:                if True, apply each material directly to the matching object

    Returns:
        dict: {species_name: (bpy_material, applied)}
    """
    species_names = _normalize_species_names(species_names)

    if base_color is None:
        base_color = {name: (0.54, 0.20, 0.0, 1.0) for name in species_names}

    if emission_color is None:
        emission_color = {name: (0.57, 0.15, 0.0, 1.0) for name in species_names}

    print(f"\n{'='*50}")
    print(f"Creating mesh materials for species: {species_names}")
    print("-" * 50)
    print(f"  Base colors: {base_color}")
    print(f"  Emission colors: {emission_color}")
    print(f"  Emission strength: {emission_strength}")
    print("-" * 50)

    materials = {}

    for name in species_names:
        mat = _get_or_create_material(f"{name}_meshmat")
        nt = mat.node_tree
        _clear_node_tree(nt)

        # Nodes
        output_node = _add_output_node(nt, location=(400, 0))
        bsdf_node   = _add_principled_bsdf(
            nt,
            base_color=base_color.get(name),
            emission_color=emission_color.get(name),
            emission_strength=emission_strength,
            location=(0, 0),
        )

        # Links
        nt.links.new(bsdf_node.outputs["BSDF"], output_node.inputs["Surface"])

        print(f"Created mesh material '{mat.name}' for species '{name}'.")
        applied = _apply_or_keep(name, mat, apply)
        materials[name] = (mat, applied)

    print("=" * 50)

    return materials


def create_combined_grid_material(
    species_names: Union[str, bpy.types.Object, list[str], list[bpy.types.Object]],
    field_min: float = 0.0,
    field_max: float = 1.0,
    emission_multiplier: float = 0.1,
    cmap_name: str = "viridis",
    apply: bool = True,
) -> dict[str, tuple]:
    """
    Create combined volume materials, each merging all grids from one VDB volume
    using an AddShader binary tree reduction.

    Legacy: only needed for the single-file block layout (write_volume(split="single")). For AMR
    data prefer layout="levels" with amr_level_band_material, which has no seams.

    Args:
        species_names:        (list of) volume object/species name(s) in bpy.data.volumes
        field_min:            minimum field value for Map Range node
        field_max:            maximum field value for Map Range node
        emission_multiplier:  scaling for emission strength
        cmap_name:            name of the matplotlib colormap
        apply:                 if True, apply each material directly to the matching object

    Returns:
        dict: {species_name: (bpy_material, applied)}
    """
    species_names = _normalize_species_names(species_names)

    print(f"\n{'='*50}")
    print(f"Creating combined grid materials for species: {species_names}")
    print("-" * 50)
    print(f"  Field range: [{field_min}, {field_max}]")
    print(f"  Emission multiplier: {emission_multiplier}")
    print(f"  Colormap: {cmap_name}")
    print("-" * 50)

    bpy.context.scene.render.engine = "CYCLES"

    colors = sample_matplotlib_cmap(cmap_name)
    stops = [(i / 7, *color) for i, color in enumerate(colors)]  ## Default 8 stops in colour map

    materials = {}

    for species_name in species_names:
        bpy.data.volumes[species_name].grids.load()
        grid_list = list(bpy.data.volumes[species_name].grids.keys())
        print(f"  '{species_name}': found {len(grid_list)} grids.")

        mat = _get_or_create_material(f"{species_name}_volmat")
        nt = mat.node_tree
        _clear_node_tree(nt)

        output_node   = _add_output_node(nt, location=(1000, 0))
        volume_outputs = []

        for i, grid_name in enumerate(grid_list):
            y = i * -300

            attr_node    = _add_attr_node(nt, grid_name, location=(-800, y))
            map_node     = _add_map_range(nt, field_min, field_max, location=(-550, y))
            ramp_node    = _add_color_ramp(nt, stops, location=(-300, y))
            math_node    = _add_emission_math(nt, emission_multiplier, location=(-300, y - 150))
            volume_node  = _add_volume_principled(nt, location=(0, y))

            nt.links.new(attr_node.outputs["Fac"],    map_node.inputs["Value"])
            nt.links.new(map_node.outputs["Result"],  ramp_node.inputs["Fac"])
            nt.links.new(map_node.outputs["Result"],  math_node.inputs[0])
            nt.links.new(ramp_node.outputs["Color"],  volume_node.inputs["Emission Color"])
            nt.links.new(math_node.outputs[0],        volume_node.inputs["Emission Strength"])

            volume_outputs.append(volume_node.outputs["Volume"])

        # Binary tree reduction using AddShader nodes
        add_x = 350
        level_counter = 0
        nodes_in_current_level = len(volume_outputs)

        while len(volume_outputs) > 1:
            out1 = volume_outputs.pop(0)
            out2 = volume_outputs.pop(0)

            add_shader = _add_add_shader(nt, location=(add_x, -level_counter * 80))
            level_counter += 1

            nt.links.new(out1, add_shader.inputs[0])
            nt.links.new(out2, add_shader.inputs[1])

            volume_outputs.append(add_shader.outputs["Shader"])

            nodes_in_current_level -= 2
            if nodes_in_current_level <= 1:
                add_x += 220
                nodes_in_current_level = len(volume_outputs)

        if volume_outputs:
            nt.links.new(volume_outputs[0], output_node.inputs["Volume"])

        print(f"Created combined grid material '{mat.name}' for species '{species_name}'.")
        applied = _apply_or_keep(species_name, mat, apply)
        materials[species_name] = (mat, applied)

    print("=" * 50)

    return materials


def create_field_volume_material(
    species_names: Union[str, bpy.types.Object, list[str], list[bpy.types.Object]],
    field: str = "density",
    field_min: float = 0.0,
    field_max: float = 1.0,
    emission_multiplier: float = 0.1,
    cmap_name: str = "viridis",
    apply: bool = True,
    ) -> dict[str, bpy.types.Material]:
    """
    Create volume material(s) driven by a field value using a matplotlib colormap.

    Args:
        species_names:        (list of) species name(s), or bpy.types.Object(s)
        field:                attribute field to visualise
        field_min:            minimum field value for Map Range node
        field_max:            maximum field value for Map Range node
        emission_multiplier:  scaling for emission strength
        cmap_name:            matplotlib colormap name e.g. 'viridis', 'inferno'
        apply:                 if True, apply each material directly to the matching object

    Returns:
        dict: {species_name: bpy_material}
    """
    species_names = _normalize_species_names(species_names)

    print(f"\n{'='*50}")
    print(f"Creating field volume materials for species: {species_names}")
    print("-" * 50)
    print(f"  Field: {field}")
    print(f"  Field range: [{field_min}, {field_max}]")
    print(f"  Emission multiplier: {emission_multiplier}")
    print(f"  Colormap: {cmap_name}")
    print("-" * 50)

    colors = sample_matplotlib_cmap(cmap_name)
    stops = [(i / 7, *color) for i, color in enumerate(colors)]  ## Default 8 stops in colour map

    materials = {}

    for species_name in species_names:
        mat = _get_or_create_material(f"{species_name}_volmat")
        nt = mat.node_tree
        _clear_node_tree(nt)

        # Nodes
        output_node    = _add_output_node(nt, location=(600, 0))
        volume_node    = _add_volume_principled(nt, location=(300, 0))
        attr_node      = _add_attr_node(nt, field, location=(-600, 0))
        map_range_node = _add_map_range(nt, field_min, field_max, location=(-350, 0))
        ramp_node      = _add_color_ramp(nt, stops, location=(-100, 200))
        math_node      = _add_emission_math(nt, emission_multiplier, location=(-100, -200))

        # Links
        nt.links.new(attr_node.outputs["Fac"],    map_range_node.inputs["Value"])
        nt.links.new(map_range_node.outputs["Result"], ramp_node.inputs["Fac"])
        nt.links.new(map_range_node.outputs["Result"], volume_node.inputs["Density"])
        nt.links.new(map_range_node.outputs["Result"], math_node.inputs[0])
        nt.links.new(math_node.outputs[0],        volume_node.inputs["Emission Strength"])
        nt.links.new(ramp_node.outputs["Color"],  volume_node.inputs["Emission Color"])
        nt.links.new(volume_node.outputs["Volume"], output_node.inputs["Volume"])

        print(f"Created field volume material '{mat.name}' for species '{species_name}'.")
        applied = _apply_or_keep(species_name, mat, apply)
        materials[species_name] = mat

    print("=" * 50)

    return materials


def create_transparent_mesh_materials(
    species_names: Union[str, bpy.types.Object, list[str], list[bpy.types.Object]],
    refractive_index: float = 1.1,
    constrast_index: tuple = (0.0, 1.0),
    base_color: dict[str, tuple] = None,
    emission_color: dict[str, tuple] = None,
    emission_strength: float = 5,
    apply: bool = True,
) -> dict[str, tuple]:
    """
    Create Principled BSDF mesh materials for one or more species using a Fresnel node.

    Args:
        species_names:      (list of) object/species name(s), or bpy.types.Object(s)
        base_color:         dict mapping species names to (R, G, B, A) base color tuples
        emission_color:     dict mapping species names to (R, G, B, A) emission color tuples
        emission_strength:  emission strength
        apply:                if True, apply each material directly to the matching object

    Returns:
        dict: {species_name: (bpy_material, applied)}
    """
    species_names = _normalize_species_names(species_names)
    N = len(species_names)

    if base_color is None:
        base_color = {name: c for name, c in zip(species_names, autogenerate_colors(N))}

    if emission_color is None:
        emission_color = base_color

    print(f"\n{'='*50}")
    print(f"Creating transparent mesh materials for species: {species_names}")
    print("-" * 50)
    print(f"  Base colors: {base_color}")
    print(f"  Emission colors: {emission_color}")
    print(f"  Emission strength: {emission_strength}")
    print(f"  Refractive index: {refractive_index}")
    print(f"  Contrast index: {constrast_index}")
    print("-" * 50)

    materials = {}

    for name in species_names:
        mat = _get_or_create_material(f"{name}_tranmeshmat")
        nt = mat.node_tree
        _clear_node_tree(nt)

        # Nodes
        bsdf_node_trans = _add_principled_bsdf(
            nt,
            base_color=base_color[name],
            emission_color=emission_color[name],
            emission_strength=0.0,
            alpha=0.0,
            location=(-300, -100),
        )

        bsdf_node_col = _add_principled_bsdf(
            nt,
            base_color=base_color[name],
            emission_color=emission_color[name],
            emission_strength=emission_strength,
            location=(-300, -500),
        )

        fresnel_node = _add_fresnel_node(nt, location=(-400, 200), ior=refractive_index)
        color_ramp_node = _add_color_ramp(
            nt,
            [(constrast_index[0], 0.0, 0.0, 0.0, 1.0), (constrast_index[1], 1.0, 1.0, 1.0, 1.0)],
            location=(-200, 200),
        )
        mix_shader_node = _add_mix_shader(nt, location=(200, 0))
        output_node = _add_output_node(nt, location=(400, 0))

        # Links
        nt.links.new(bsdf_node_trans.outputs["BSDF"], mix_shader_node.inputs[1])
        nt.links.new(bsdf_node_col.outputs["BSDF"], mix_shader_node.inputs[2])
        nt.links.new(fresnel_node.outputs["Fac"], color_ramp_node.inputs[0])
        nt.links.new(color_ramp_node.outputs["Color"], mix_shader_node.inputs[0])
        nt.links.new(mix_shader_node.outputs["Shader"], output_node.inputs["Surface"])

        print(f"Created transparent mesh material '{mat.name}' for species '{name}'.")
        applied = _apply_or_keep(name, mat, apply)
        materials[name] = (mat, applied)

    print("=" * 50)

    return materials


# ==================================================================
# Band transfer function ("layers", as in yt / swiftsimio)
# ==================================================================
#
# One builder, create_band_material, serves both band uses:
#   - Star Formation: many coloured bands on log density, blended across AMR levels
#   - glass bands:    one white band per render pass (Blender_Effect/glass_bands.py)
# It combines three parts: the bands (emission colour), a spatial weight (fade
# sphere, AMR level box) and the output (emission, optional black absorption).
# Positions are object coordinates, i.e. the coordinates the VDB was exported in.

def log_band_amplitudes(centers, base: float = 0.003, slope: float = 0.55) -> list:
    """
    Amplitudes for bands on a log field: base * 10**(slope * (c - c_min)).

    Denser gas sits in much smaller regions, so a band at higher log density
    needs more emission per unit length to be seen next to the large, diffuse
    outer layers. slope=0.55 balanced the Star_Formation example (log rho from
    -1 to 5.4 over 4 decades in size).
    """
    c0 = min(centers)
    return [base * 10 ** (slope * (c - c0)) for c in centers]


def gaussian_bands(
    centers,
    widths=0.05,
    amplitudes=1.0,
    colors: list = None,
    cmap_name: str = "turbo",
    vmin: float = None,
    vmax: float = None,
    grid: str = "density",
) -> list:
    """
    Band list for create_band_material: one dict per centre with keys
    grid, level, width, amplitude, color. widths/amplitudes may be scalars.
    Colours default to `cmap_name` sampled over [vmin, vmax] (default: the centres' range).
    """
    centers = list(centers)
    nb = len(centers)
    widths = [widths] * nb if isinstance(widths, (int, float)) else list(widths)
    amplitudes = [amplitudes] * nb if isinstance(amplitudes, (int, float)) else list(amplitudes)
    if colors is None:
        vmin = min(centers) if vmin is None else vmin
        vmax = max(centers) if vmax is None else vmax
        from .colormaps import get_cmap
        cm = get_cmap(cmap_name)
        colors = [cm(0.15 + 0.85 * (c - vmin) / max(vmax - vmin, 1e-9)) for c in centers]
    return [{"grid": grid, "level": float(c), "width": float(w), "amplitude": float(a), "color": tuple(col[:3])}
            for c, w, a, col in zip(centers, widths, amplitudes, colors)]


def _math(nt, op, a=None, b=None):
    """Math node; a/b are sockets or numbers. Returns its output socket."""
    n = nt.nodes.new("ShaderNodeMath")
    n.operation = op
    for i, v in enumerate((a, b)):
        if v is None:
            continue
        if isinstance(v, (int, float)):
            n.inputs[i].default_value = v
        else:
            nt.links.new(v, n.inputs[i])
    return n.outputs[0]


def _smooth_window(nt, q, lo, hi, interpolation="SMOOTHSTEP"):
    """1 below lo, smooth fall-off to 0 at hi."""
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.interpolation_type = interpolation
    mr.clamp = True
    mr.inputs["From Min"].default_value = lo
    mr.inputs["From Max"].default_value = hi
    mr.inputs["To Min"].default_value = 1.0
    mr.inputs["To Max"].default_value = 0.0
    nt.links.new(q, mr.inputs["Value"])
    return mr.outputs["Result"]


def _box_q(nt, position, center, half_size):
    """q = max_i |p_i - c_i| / h_i  (1 on the box surface)."""
    sub = nt.nodes.new("ShaderNodeVectorMath"); sub.operation = "SUBTRACT"
    nt.links.new(position, sub.inputs[0]); sub.inputs[1].default_value = tuple(center)
    div = nt.nodes.new("ShaderNodeVectorMath"); div.operation = "DIVIDE"
    nt.links.new(sub.outputs[0], div.inputs[0]); div.inputs[1].default_value = tuple(half_size)
    ab = nt.nodes.new("ShaderNodeVectorMath"); ab.operation = "ABSOLUTE"
    nt.links.new(div.outputs[0], ab.inputs[0])
    sep = nt.nodes.new("ShaderNodeSeparateXYZ"); nt.links.new(ab.outputs[0], sep.inputs[0])
    return _math(nt, "MAXIMUM", _math(nt, "MAXIMUM", sep.outputs[0], sep.outputs[1]), sep.outputs[2])


def _object_attr(nt, name):
    """Vector output of an Attribute node reading the object's custom property `name`."""
    a = nt.nodes.new("ShaderNodeAttribute")
    a.attribute_type = "OBJECT"
    a.attribute_name = name
    return a.outputs["Vector"]


def _box_q_attr(nt, position, center, half_size):
    """_box_q with the box centre and half size as sockets (object properties)."""
    sub = nt.nodes.new("ShaderNodeVectorMath"); sub.operation = "SUBTRACT"
    nt.links.new(position, sub.inputs[0]); nt.links.new(center, sub.inputs[1])
    div = nt.nodes.new("ShaderNodeVectorMath"); div.operation = "DIVIDE"
    nt.links.new(sub.outputs[0], div.inputs[0]); nt.links.new(half_size, div.inputs[1])
    ab = nt.nodes.new("ShaderNodeVectorMath"); ab.operation = "ABSOLUTE"
    nt.links.new(div.outputs[0], ab.inputs[0])
    sep = nt.nodes.new("ShaderNodeSeparateXYZ"); nt.links.new(ab.outputs[0], sep.inputs[0])
    return _math(nt, "MAXIMUM", _math(nt, "MAXIMUM", sep.outputs[0], sep.outputs[1]), sep.outputs[2])


def _smooth_window_attr(nt, q, radii, interpolation="SMOOTHSTEP"):
    """_smooth_window with (lo, hi) from the x, y of a vector socket."""
    sep = nt.nodes.new("ShaderNodeSeparateXYZ"); nt.links.new(radii, sep.inputs[0])
    mr = nt.nodes.new("ShaderNodeMapRange")
    mr.interpolation_type = interpolation
    mr.clamp = True
    nt.links.new(sep.outputs[0], mr.inputs["From Min"])
    nt.links.new(sep.outputs[1], mr.inputs["From Max"])
    mr.inputs["To Min"].default_value = 1.0
    mr.inputs["To Max"].default_value = 0.0
    nt.links.new(q, mr.inputs["Value"])
    return mr.outputs["Result"]


# Object properties read by create_band_material(per_object=True). Every one is a
# 3-vector; set_band_object_properties writes (and keyframes) them.
BAND_OBJECT_PROPS = ("av_level_c", "av_level_h", "av_child_c", "av_child_h", "av_fade_c", "av_fade_r")
_FAR = 1e30


def _action_fcurves(obj) -> list:
    """F-curves of the object's action, in Blender 4.x and in 5.x (slotted actions, no Action.fcurves)."""
    ad = obj.animation_data
    act = ad.action if ad else None
    if act is None:
        return []
    if hasattr(act, "fcurves"):                 # Blender < 5.0
        return list(act.fcurves)
    from bpy_extras import anim_utils            # Blender >= 4.4
    bag = anim_utils.action_get_channelbag_for_slot(act, ad.action_slot)
    return list(bag.fcurves) if bag else []


def set_band_object_properties(obj, frame=None, level_box=None, child_box=None, fade=None,
                               fade_center=(0.0, 0.0, 0.0)):
    """
    Store the spatial weights of create_band_material(per_object=True) on `obj`, and
    keyframe them (constant) at `frame` if given. Boxes as in create_band_material;
    None for the level box = no outer window, None for the child box = no hole,
    None for fade = no fade.
    """
    if level_box is None:
        lc, lh = (0.0, 0.0, 0.0), (_FAR, _FAR, _FAR)
    else:
        lc, lh = _box_center_half(level_box)
    if child_box is None:
        cc, ch = (_FAR, _FAR, _FAR), (1e-12, 1e-12, 1e-12)
    else:
        cc, ch = _box_center_half(child_box)
    fr = (_FAR, 2 * _FAR, 0.0) if fade is None else (float(fade[0]), float(fade[1]), 0.0)
    values = {"av_level_c": lc, "av_level_h": lh, "av_child_c": cc, "av_child_h": ch,
              "av_fade_c": tuple(fade_center), "av_fade_r": fr}
    for key, v in values.items():
        obj[key] = [float(x) for x in v]
        if frame is not None:
            obj.keyframe_insert(data_path=f'["{key}"]', frame=frame)
    if frame is not None:
        for fc in _action_fcurves(obj):
            if fc.data_path.startswith('["av_'):
                for kp in fc.keyframe_points:
                    kp.interpolation = "CONSTANT"


def _gaussian(nt, attrs, band):
    """exp(-(f - level)^2 / 2 width^2) of the band's grid (attribute nodes shared per grid)."""
    grid = band["grid"]
    if grid not in attrs:
        a = nt.nodes.new("ShaderNodeAttribute")
        a.attribute_name = grid
        attrs[grid] = a.outputs["Fac"]
    d = _math(nt, "DIVIDE", _math(nt, "SUBTRACT", attrs[grid], band["level"]), band["width"])
    return _math(nt, "EXPONENT", _math(nt, "MULTIPLY", _math(nt, "MULTIPLY", d, d), -0.5))


def _box_center_half(box):
    """Accept ((center), (half_size)) or {"left_edge", "right_edge"} (sidecar bounds)."""
    if isinstance(box, dict):
        le, re = box["left_edge"], box["right_edge"]
        return [(a + b) / 2 for a, b in zip(le, re)], [(b - a) / 2 for a, b in zip(le, re)]
    return box


def create_band_material(
    name: str,
    bands: list,
    fade: tuple = None,
    fade_center: tuple = (0.0, 0.0, 0.0),
    fade_interpolation: str = "SMOOTHSTEP",
    level_box=None,
    child_box=None,
    blend: tuple = (0.80, 0.95),
    absorption: float = 0.0,
    absorb_bands: list = None,
    volume_interpolation: str = "CUBIC",
    per_object: bool = False,
) -> bpy.types.Material:
    """
    Emission-only volume material made of Gaussian bands ("layers"), the transfer
    function used by yt and swiftsimio volume renders.

    Each band adds  amplitude * color * exp(-(f - level)^2 / (2 width^2))  of its VDB
    grid, so gas glows only near the chosen values. Narrow bands look like
    translucent isosurfaces; several bands show nested structures at once.

    bands       : dicts with "grid", "level", "width" and optional "amplitude" (1)
                  and "color" (white). Build them with `gaussian_bands`, or use the
                  glass-band layers from a write_volume(bands=...) sidecar.
    fade        : (r0, r1): emission fades smoothly to 0 between these distances from
                  `fade_center` (object coordinates). Hides the box edge.
    level_box / child_box : box of this AMR level and of the next finer one, as
                  ((center), (half_size)) or sidecar bounds {"left_edge", "right_edge"}.
                  The weight m(level) - m(child), m = 1 - smoothstep(blend, q), makes
                  the weights of all levels add up to 1, so levels blend with no seam.
                  None for the coarsest level / for the finest level.
    absorption  : black absorption, density = absorption x sum of the Gaussians of
                  `absorb_bands` (default: `bands`) x spatial weight. Shells behind
                  others come out dimmer. Off (0) by default.
    per_object  : read the level box, child box and fade from the object's properties
                  (set_band_object_properties) instead of fixed values. One material then
                  serves a whole VDB sequence, with the boxes and fade keyframed per frame.
    """
    mat = _get_or_create_material(name)
    mat.use_nodes = True
    mat.cycles.volume_interpolation = volume_interpolation   # thin bands: avoid the voxel staircase
    nt = mat.node_tree
    _clear_node_tree(nt)

    attrs = {}
    color = None
    for band in bands:
        g = _gaussian(nt, attrs, band)
        ga = _math(nt, "MULTIPLY", g, float(band.get("amplitude", 1.0)))
        sc = nt.nodes.new("ShaderNodeVectorMath"); sc.operation = "SCALE"
        sc.inputs[0].default_value = tuple(band.get("color", (1.0, 1.0, 1.0))[:3])
        nt.links.new(ga, sc.inputs["Scale"])
        if color is None:
            color = sc.outputs[0]
        else:
            add = nt.nodes.new("ShaderNodeVectorMath"); add.operation = "ADD"
            nt.links.new(color, add.inputs[0]); nt.links.new(sc.outputs[0], add.inputs[1])
            color = add.outputs[0]

    # spatial weight: fade sphere x AMR level window
    weight = None
    if per_object:
        pos = nt.nodes.new("ShaderNodeTexCoord").outputs["Object"]
        dist = nt.nodes.new("ShaderNodeVectorMath"); dist.operation = "DISTANCE"
        nt.links.new(pos, dist.inputs[0]); nt.links.new(_object_attr(nt, "av_fade_c"), dist.inputs[1])
        weight = _smooth_window_attr(nt, dist.outputs["Value"], _object_attr(nt, "av_fade_r"), fade_interpolation)
        level_w = _smooth_window(nt, _box_q_attr(nt, pos, _object_attr(nt, "av_level_c"),
                                                 _object_attr(nt, "av_level_h")), *blend)
        child_w = _smooth_window(nt, _box_q_attr(nt, pos, _object_attr(nt, "av_child_c"),
                                                 _object_attr(nt, "av_child_h")), *blend)
        weight = _math(nt, "MULTIPLY", weight, _math(nt, "SUBTRACT", level_w, child_w))
    elif fade is not None or level_box is not None or child_box is not None:
        pos = nt.nodes.new("ShaderNodeTexCoord").outputs["Object"]
        if fade is not None:
            dist = nt.nodes.new("ShaderNodeVectorMath"); dist.operation = "DISTANCE"
            nt.links.new(pos, dist.inputs[0]); dist.inputs[1].default_value = tuple(fade_center)
            weight = _smooth_window(nt, dist.outputs["Value"], fade[0], fade[1], fade_interpolation)
        level_w = None
        if level_box is not None:
            level_w = _smooth_window(nt, _box_q(nt, pos, *_box_center_half(level_box)), *blend)
        if child_box is not None:
            child_w = _smooth_window(nt, _box_q(nt, pos, *_box_center_half(child_box)), *blend)
            level_w = _math(nt, "SUBTRACT", level_w if level_w is not None else 1.0, child_w)
        if level_w is not None:
            weight = level_w if weight is None else _math(nt, "MULTIPLY", weight, level_w)
    if weight is not None:
        sc = nt.nodes.new("ShaderNodeVectorMath"); sc.operation = "SCALE"
        nt.links.new(color, sc.inputs[0]); nt.links.new(weight, sc.inputs["Scale"])
        color = sc.outputs[0]

    em = nt.nodes.new("ShaderNodeEmission")
    nt.links.new(color, em.inputs["Color"])
    em.inputs["Strength"].default_value = 1.0
    shader = em.outputs[0]
    if absorption:
        tot = None
        for band in (absorb_bands or bands):
            g = _gaussian(nt, attrs, band)
            tot = g if tot is None else _math(nt, "ADD", tot, g)
        dens = _math(nt, "MULTIPLY", tot, float(absorption))
        if weight is not None:
            dens = _math(nt, "MULTIPLY", dens, weight)
        ab = nt.nodes.new("ShaderNodeVolumeAbsorption")
        ab.inputs["Color"].default_value = (0, 0, 0, 1)
        nt.links.new(dens, ab.inputs["Density"])
        add = nt.nodes.new("ShaderNodeAddShader")
        nt.links.new(shader, add.inputs[0]); nt.links.new(ab.outputs[0], add.inputs[1])
        shader = add.outputs[0]
    out = _add_output_node(nt, location=(600, 0))
    nt.links.new(shader, out.inputs["Volume"])
    return mat


def amr_level_band_material(
    centers,
    widths=0.09,
    amplitudes=None,
    colors: list = None,
    cmap_name: str = "turbo",
    vmin: float = None,
    vmax: float = None,
    fade: tuple = None,
    fade_center: tuple = (0.0, 0.0, 0.0),
    frame_fade: dict = None,
    blend: tuple = (0.80, 0.95),
    absorption: float = 0.0,
):
    """
    Material builder for AMR level exports (a volume layer loaded with layout "levels"),
    to pass as `setup_volume_animation(..., material=amr_level_band_material(...))`.

    For each imported level it reads the sidecar (grid name, level box, next finer
    box) and builds a create_band_material that blends the level into its neighbours.
    Band arguments go to `gaussian_bands`; amplitudes=None uses log_band_amplitudes.

    fade / fade_center: soft spherical fade (r0, r1), the same for every frame.
    frame_fade: {frame: (center, (r0, r1))} overrides it per frame, e.g. the output of
    `setup_core_tracking_camera`, so the fade follows the camera.
    """
    if amplitudes is None:
        amplitudes = log_band_amplitudes(centers)

    def build(obj, meta, frame):
        if not meta:
            raise ValueError(f"{obj.name}: no AstroCanvas metadata; export with a volume layer loaded with layout \"levels\".")
        extra = meta.get("extra", {})
        bands = gaussian_bands(centers, widths, amplitudes, colors, cmap_name, vmin, vmax,
                               grid=meta["grids"][0]["name"])
        f_center, f_fade = fade_center, fade
        if frame_fade is not None and frame in frame_fade:
            f_center, f_fade = frame_fade[frame]
        # march each level at its own voxel size
        obj.data.render.space = "OBJECT"
        obj.data.render.step_size = 0.0
        return create_band_material(
            f"{obj.name}_mat", bands, fade=f_fade, fade_center=tuple(f_center),
            level_box=None if extra.get("coarsest") else meta["bounds"],
            child_box=extra.get("child_bounds"), blend=blend, absorption=absorption)

    def for_sequence(obj, metas):
        """One material for a VDB sequence object; boxes and fade keyframed per frame."""
        first = min(metas)
        bands = gaussian_bands(centers, widths, amplitudes, colors, cmap_name, vmin, vmax,
                               grid=metas[first]["grids"][0]["name"])
        obj.data.render.space = "OBJECT"
        obj.data.render.step_size = 0.0
        for frame, meta in sorted(metas.items()):
            extra = meta.get("extra", {})
            f_center, f_fade = fade_center, fade
            if frame_fade is not None and frame in frame_fade:
                f_center, f_fade = frame_fade[frame]
            set_band_object_properties(obj, frame=frame,
                                       level_box=None if extra.get("coarsest") else meta["bounds"],
                                       child_box=extra.get("child_bounds"), fade=f_fade,
                                       fade_center=tuple(f_center))
        return create_band_material(f"{obj.name}_mat", bands, blend=blend, absorption=absorption,
                                    per_object=True)

    build.for_sequence = for_sequence
    return build
