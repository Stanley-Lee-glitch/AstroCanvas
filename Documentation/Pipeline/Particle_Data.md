# Processing Particle Data

*Covers `astrocanvas/backend/load/particle_data.py`, `astrocanvas/backend/calculate/sph_to_grid.py`, and `astrocanvas/backend/plugin/swift_chimes_species.py` (an example plugin).*

Particle data refers to simulation snapshots produced by **Smoothed Particle Hydrodynamics (SPH)** codes, which represent a fluid as a set of discrete particles rather than a fixed grid. Each particle carries a position, mass, and a *smoothing length* — the radius over which its contribution is spread. [SWIFT](https://swift.strw.leidenuniv.nl/) is one example of an SPH code, and is used as the running example throughout this page.

## Overview of the Particle Data Pipeline

If you just want to go from a directory of SPH snapshots to Blender-ready files, write a `pipeline.json`
with the `particles` loader, a `deposit` step and one or more export objects (all keys: [Pipeline](pipeline_json.md)). See the
[Readme Quickstart](https://github.com/Stanley-Lee-glitch/AstroCanvas#quickstart) for the Blender side.

```json
{
  "snapshot": {"name": "Gas", "input": {"dir": "snapshots", "pattern": "*.hdf5"}},
  "loading":  {"type": "particles", "ptype": "PartType0", "fields": ["particle_mass", "smoothing_length", "Temperatures"]},
  "calculation": [{"op": "deposit",
                   "input": {"field": "particle_mass", "smoothing_length": "smoothing_length"},
                   "settings": {"intensive": false, "res": 256},
                   "output": {"grid": "gas", "field": "density"}},
                  {"op": "isosurface", "input": {"grid": "gas", "field": "density"}, "settings": {"threshold": 0.5}}],
  "export": {
    "space": {"center": true, "fit": 1},
    "blender": {"enabled": true, "dir": "Output"},
    "objects": [
      {"type": "volume", "grid": "gas", "fields": ["density"], "log": true},
      {"type": "surface"},
      {"type": "particles", "fields": ["Temperatures"]}
    ]
  }
}
```

```bash
astrocanvas run pipeline.json
# -> Output/Gas_volume0/Gas_volume0_NNNN.vdb (+ .vdb.json), Output/Gas_surface1/Gas_surface1_NNNN.h5,
#    Output/Gas_particles2/Gas_particles2_NNNN.h5, Output/sequence.json   (give an object "name" to choose)
```

A wrong `ptype` stops the run at the first snapshot and lists the particle types the file has.

### The `particles` loader

| Option | Default | Meaning |
|---|---|---|
| `ptype` | `"gas"` | yt particle type |
| `fields` | `[]` | every particle field the run uses, e.g. `["particle_mass", "smoothing_length", "density"]` (only the positions are read without being named) |
| `derived` | `[]` | derived plugins whose getters are added, e.g. `[{"type": "species_fraction", "element": "N"}]` for SWIFT/CHIMES `NI_fraction`, `NII_fraction`, ... |
| `yt` | `{}` | extra `yt.load` arguments |

### From particles to files

| Step or object | Options | Makes or writes |
|---|---|---|
| `smoothing_length` step | `settings.neighbours`, `output.field` | a smoothing length for particles that have none (dark matter), from their nearest neighbours |
| `deposit` step | `input` (`field`, `smoothing_length`, `mass`, `density`, `where`), `settings` (`res`, `intensive`, `kernel_scale`, `box`), `output` (`grid`, `field`) | the named grid |
| `filter_particles` step | `input` (`where`, `smoothing_length`), `settings` (`origin`, `box`, `kernel_scale`), `output.particles` | a named set of particles |
| `isosurface` step | `input` (`grid`, `field`, `attributes`), `settings.threshold`, `output.surface` | a mesh |
| `volume` object | `grid`, `fields`, `log` | the grid as VDB |
| `surface` object | `surface` | the mesh as `.h5`; not interpolated |
| `particles` object | `particles`, `fields` | positions in world units and `fields`; not interpolated |

**Region.** `box: {"center": [x, y, z], "size": L}` (code units) deposits or keeps only the particles in
that cube, so a small disc in a big box gets the whole grid. `"center": "context:key"` takes the centre
from a step with `"once": true` (the Planet Impact example centres on the target body). Without `box` the grid
covers all particles.

### Glass bands

Glass bands (the Strömgren example): one thin shell per ion, rendered in Blender with `render_glass_bands`.

```json
"loading": {"type": "particles", "ptype": "PartType0", "fields": ["particle_mass", "smoothing_length", "density"],
            "derived": [{"type": "species_fraction", "element": "N"}]},
"calculation": [
  {"op": "deposit",
   "input": {"field": ["NI_fraction", "NII_fraction"], "smoothing_length": "smoothing_length",
             "mass": "particle_mass", "density": "density"},
   "settings": {"res": 256}, "output": {"grid": "ions"}},
  {"op": "ridges", "input": {"grid": "ions", "field": "NII_fraction"}},
  {"op": "bands", "input": {"grid": "ions"}, "settings": {"bands": [
    {"field": "NI_fraction",  "mode": "contour", "level": 0.5, "width": 0.02},
    {"field": "NII_fraction", "mode": "ridge",   "level": 0.9, "width": 0.04}]}}
],
"export": {"space": {"center": true, "fit": 1}, "blender": {"enabled": true, "dir": "Output"},
           "objects": [{"type": "volume", "grid": "ions", "half_float": true}]}
```

Each band lights one thin shell of one field:

| Band key | Meaning |
|---|---|
| `field` | Grid field, e.g. `"NII_fraction"`. |
| `mode` | `"contour"`: shell where the field equals `level`. `"ridge"`: shell where `<field>_ridge` (from the `ridges` step, `field_ops.ridge_relative_field`) equals `level`, i.e. at that fraction of the nearest ridge's height, so it follows ridges whose height changes along the shell. |
| `level`, `width` | Shell position and thickness (Gaussian width). |

The colour and brightness of each shell are set in `blender.json` (`layers` of the [`glass_bands`](../Blender/blender_json.md#objects) object).

The `bands` step's `smooth` (0.8) smooths contour bands; the ridge options are on the `ridges` step. The bands are stored in the sidecar
(`extra["layers"]`, each with its VDB `grid` name), so `render_glass_bands` in Blender reads them from
the imported object. In your own script, calculate the band fields with `field_ops.band_fields` and
write them with `write_volume(..., background=0.0, extra={"layout": "glass_bands", "layers": [...]})`
(see the Strömgren notebook): export only writes.


## Data Structures

### `SPHParticleData`
The main container, returned by `load_particles()`.

| Attribute | Type | Meaning |
|---|---|---|
| `coordinates` | `(N,3) np.ndarray` | Particle positions |
| `fields` | `SPHFields` | The loaded and calculated fields, by the names given in `fields` |
| `time` | `float` | Snapshot time |
| `units` | `dict` | Length/mass/time unit info |
| `left_edge`, `right_edge` | `(3,) np.ndarray` | Domain bounds |
| `kernel_gamma` | `float` | Kernel radius / smoothing length. `load_particles` sets 1.936492 for SWIFT, whose smoothing length is shorter than the kernel radius, 1.936492 for AREPO, where yt makes a length up from the cell volume, and 1 for every other code (GADGET, GIZMO, Tipsy, ...), where yt gives the full radius. If you build an `SPHParticleData` yourself the default is SWIFT's; pass `kernel_gamma=1` if your lengths are the full radius. |

### `SPHFields`
Thin wrapper around `dict[str, np.ndarray]`, held by `SPHParticleData.fields`. Supports both `fields["name"]` and `fields.name` access, `in` membership checks, and `.filter(mask)` (used internally — see `SPHParticleData.filter` below).

## Loading the Data

### ```load_particles(ds, ptype="stars", fields=None, region=None) -> SPHParticleData```

Loads particle data for one particle type (`ptype`) from a yt dataset. Only the positions are always read; name everything else in `fields`. yt's standard names `smoothing_length`, `particle_mass` and `density` are read in code units and work for any particle code yt can load (SWIFT, GADGET, GIZMO, AREPO, ...) without knowing that code's on-disk names. Pass `ptype="gas"` to pick the dataset's SPH particle type, whatever the code calls it (`PartType0`, `io`, ...). Dark matter and stars often have no smoothing length: `field_ops.neighbour_smoothing_length(particles)` calculates one from the nearest neighbours (the `smoothing_length` step). Available `ptype`/field combinations can be checked via `ds.derived_field_list` / `ds.field_list`, which list them as `(ptype, field)` tuples.

```python
ds = yt.load("dataset")
particles = load_particles(ds, ptype="stars", fields="temperature")
```

`fields` accepts three forms:

- **`str` or `list[str]`** — a single field name or several.
- **`dict[str, Callable]`** — custom fields computed by a supplied getter function, for derived quantities not directly stored as a yt field. Each callable returns an `(N,)` array; `None` instead of a callable reads the field of that name. If it has a parameter named `data`, `load_particles` passes the data source of the snapshot being loaded (so one getter dict works for every snapshot of a sequence); otherwise it is called with no arguments. For example, to pull a single raw species-fraction column directly:

  ```python
  def OI_fraction():
      ad = ds.all_data()
      all_species = ad['PartType0', "SpeciesFractions"]
      return np.ascontiguousarray(np.array(all_species[:, 23]))  # column 23 = OI in SWIFT

  particles = load_particles(ds, ptype="PartType0", fields={"OI_fraction": OI_fraction})
  ```

  This is the same pattern `generate_species_fraction_fields` uses internally — see [Chemistry Species Helper for SWIFT](#chemistry-species-helper-for-swift) below.

`region` restricts loading to a subset of the domain (a sphere, box, disk, etc.) instead of the full `ds.all_data()`:

```python
sp = ds.sphere("c", (100, "kpc"))  # 100 kpc sphere centered on the domain center
particles = load_particles(ds, ptype="gas", region=sp)
```

## Accessing the Data

Both core attributes and `fields` entries can be accessed either dictionary- or attribute-style:

```python
particles["coordinates"]   # same as particles.coordinates
particles["OI_fraction"]   # same as particles.OI_fraction, falls through to fields
```

Useful attributes and methods:

| Member | Meaning |
|---|---|
| `.N` | Particle count |
| `.keys()` | All available field names, including core attributes and `fields` |
| `.filter(mask)` | Returns a new `SPHParticleData` with every array (core attributes and all fields) subset by the same boolean mask |

```python
particles = load_particles(ds, ptype="PartType0", fields=["temperature"])
hot_mask = particles.temperature > 1e6
hot_particles = particles.filter(hot_mask)
```
## Exporting the Data to Blender
After manipulating the dataset, you can save it into a .hdf5 file and prepare it for Blender.
### `save(file_path, data, mode="w", compression="gzip", compression_opts=4)`

`data` is `{object_name: instance_or_list_of_instances}` — a list represents animation frames, and must be a single consistent type per object.  
`mode="a"` appends/replaces named objects while leaving other objects in an existing file untouched while `mode="w"` overwrites the whole file.

```python
save("Planet.hdf5", {
    "Planet_Core":    [core_frame_0, core_frame_1, ...],
    "Dust":           [dust_frame_0, dust_frame_1, ...],
})
```

## Transforming to Grid Data

If you want to deposit SPH particle data onto a uniform grid to use the volume pipeline instead of importing particles directly into Blender, `sph_to_grid` converts an `SPHParticleData` into a `GridBlock` of resolution `res³`.

### ```sph_to_grid(particle_data, fields, smoothing_length, mass=None, density=None, res=256, intensive=True, center=True) -> GridBlock```

| Param | Default | Meaning |
|---|---|---|
| `fields` | | Field name(s) to rasterize. |
| `smoothing_length` | | Name of the field with the smoothing lengths. |
| `mass`, `density` | `None` | Names of the fields with the masses (needed for an average) and densities. Without `density` the average is weighted by mass instead of volume. |
| `intensive` | `True` | `True` for intensive quantities (temperature, ion fractions, velocity): the SPH volume-weighted average, sum(m f / rho W) / sum(m / rho W). `False` for extensive quantities: sum(f W), a per-volume deposit. |
| `center` | `True` | Puts the grid centre at the origin instead of at the domain centre. |

The masses with `intensive=False` give the SPH mass density, sum(m W), in the dataset's mass / length³ units. The grid is a cube of side equal to the longest side of the domain, starting at the domain's left edge, so voxels are cubes and kernels stay round (each kernel ends at `kernel_gamma` x its smoothing length); a non-cubic domain gets empty space on its short sides.

In a periodic box, the part of a kernel that crosses an edge is deposited at the opposite edge, so the grid holds all of the mass. `load_particles` stores the box length in `particles.period`: SWIFT files say whether the box is periodic; for other codes only cosmological runs count as periodic, because yt reports "periodic" for isolated galaxies too. The file is not taken at its word: the stored gas densities of particles at the faces are summed again with wrapping, and if they fit much worse than inside the box (a piece cut from a larger run), the box is not wrapped. The log says what was found. Without gas densities and smoothing lengths the check is not possible and the file's flag counts. Set `particles.period = None` to switch wrapping off, or to `[Lx, Ly, Lz]` (0 = does not wrap) to switch it on. A cropped `box`, or particles loaded from a `region`, do not wrap.

```python
grid = sph_to_grid(particles, "temperature", "smoothing_length", mass="particle_mass", density="density", res=256)
```

### Methodology: `scatter` / `kernel`

The core rasterization is adapted from the scatter implementation of [`swiftsimio`](https://github.com/SWIFTSIM/swiftsimio)
([Borrow & Borrisov 2020](../References.md#borrow-2020)):

- **[`kernel(r, H)`](https://github.com/SWIFTSIM/swiftsimio/blob/master/swiftsimio/visualisation/slice_backends/sph.py)** — the Wendland-C2 smoothing kernel ([Dehnen & Aly 2012](../References.md#dehnen-2012)), evaluated as a function of distance `r` and smoothing width `H`.
- **[`scatter(x, y, z, m, h, res, box_x=0, box_y=0, box_z=0)`](https://github.com/SWIFTSIM/swiftsimio/blob/master/swiftsimio/visualisation/volume_render_backends/scatter.py)** — for each particle, deposits its weighted contribution (`m`) into every voxel within its kernel's compact support, using the SPH kernel as the deposit weight. Positions and smoothing lengths are first normalized to `[0,1]` for deposition, and the resulting grid is rescaled back to its original physical size.

## Chemistry Species Helper for SWIFT

Since `yt` doesn't natively support SWIFT's chemistry-species convention, `astrocanvas/backend/plugin/swift_chimes_species.py` (an example plugin, named in pipeline.json as `"plugins": ["swift_chimes_species"]`) provides lookup tables and a helper to expose them as loadable fields.

### Species map
`ELEMENT_MAP` and `MOLECULE_MAP` are lookup tables encoding SWIFT's fixed `SpeciesFractions` column indexing.

### ```generate_species_fraction_fields(ds, species) -> dict[str, Callable]```

Given a yt dataset `ds` and a species/molecule name (e.g. `"O"`, `"Fe"`, `"H2"`), returns a dict of `{field_name: getter_function}` suitable for passing directly as the `fields` argument to `load_particles`.

- For an **element** in `ELEMENT_MAP` (e.g. `"O"`), returns one getter per ionization state (`OI_fraction`, `OII_fraction`, ...), each normalizing that ion's raw `SpeciesFractions` column by the sum across all ionization states of the element — so fractions sum to 1 within the element.
- For a **molecule** in `MOLECULE_MAP` (e.g. `"H2"`), returns a single unnormalized getter (`H2_fraction`) directly.

To load fractions for multiple species/molecules together, merge the returned dicts before calling `load_particles`:

```python
fields = {**generate_species_fraction_fields(ds, "O"), **generate_species_fraction_fields(ds, "H2")}
particles = load_particles(ds, ptype="gas", fields={"smoothing_length": None, "particle_mass": None, "density": None, **fields})
```

## See also
- [`Animation`](../Blender/Animation_setup.md) — `setup_mesh_animation` and `setup_volume_animation`, which bring an exported `.h5`/`.vdb` sequence into Blender
- [`Volume_data`](Volume_Data.md) — the AMR/grid-native counterpart to this module, for datasets that aren't SPH
