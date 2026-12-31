# SPH particle data structures and loading functions for yt datasets.

import inspect
import numpy as np
from dataclasses import dataclass, field
from typing import List, Dict, Union, Callable

import logging
logger = logging.getLogger("astrocanvas")

# yt's standard particle fields that are read in code units. Every yt frontend maps its own
# on-disk names (SWIFT "Masses", Tipsy "Mass", ...) to these. Other fields keep yt's own unit.
CODE_UNITS = {
    "particle_position": "code_length",
    "smoothing_length": "code_length",
    "particle_mass": "code_mass",
    "density": "code_mass/code_length**3",
}

# Kernel radius (where the kernel reaches zero) / smoothing length. SWIFT stores a smoothing
# length that is shorter than the radius: 1.936492 for the Wendland-C2 kernel used here
# (Dehnen & Aly 2012).
SWIFT_KERNEL_GAMMA = 1.936492

# yt dataset types whose smoothing length is not the kernel radius. AREPO has none on disk: yt
# gives 2 x the cell radius, which holds only ~8 cells and makes this kernel lumpy (density 1.8x
# too high at the cells); 1.936 x that holds ~58 and gives the density of the snapshot.
_KERNEL_GAMMA = {"swift": SWIFT_KERNEL_GAMMA, "arepo_hdf5": SWIFT_KERNEL_GAMMA}


def kernel_gamma_of(ds):
    """
    Kernel radius / smoothing length for the code that wrote the yt dataset ``ds``: 1 unless
    listed above, because GADGET, GIZMO, Tipsy, ... give the full radius themselves.
    """
    return _KERNEL_GAMMA.get(getattr(ds, "dataset_type", None), 1.0)


def period_of(ds):
    """
    Length of the periodic box along x, y, z in code units, 0 along an axis that does not wrap; None if
    none does. SWIFT writes in its files whether the box is periodic. For the other codes yt says "periodic"
    even for an isolated galaxy, so theirs only counts in a cosmological run.
    """
    if getattr(ds, "dataset_type", None) != "swift" and not getattr(ds, "cosmological_simulation", False):
        return None
    if getattr(ds, "_domain_override", False) or not any(ds.periodicity):
        return None
    return np.where(ds.periodicity, ds.domain_width.to_value("code_length"), 0.0)


def checked_period(ds):
    """
    ``period_of(ds)``, after testing it on the gas: a file can call its box periodic when it is not
    (a piece cut from a larger run), and wrapping then draws gas along the edges that is not there.

    The stored density of a particle was summed over its neighbours. If the box really wraps, a
    particle at a face has neighbours across it, and summing them with wrapping gives its stored
    density about as well as for a particle inside the box. If it gives it much less often, the box
    is not wrapped. What was found is logged. Without gas densities and smoothing lengths, or when
    they cannot be reproduced inside the box either, the file is taken at its word.
    """
    period = period_of(ds)
    if period is None:
        return None
    gas = next(iter(getattr(ds, "_sph_ptypes", ())), None)
    names = ("particle_position", "smoothing_length", "particle_mass", "density")
    if gas is None or any((gas, n) not in ds.derived_field_list for n in names):
        logger.warning("The file says the box is periodic. This could not be checked (no gas density and "
                       "smoothing length): wrapping.")
        return period
    data = ds.all_data()
    x, h, m, rho = (read_field(data, gas, n) for n in names)
    x = x - ds.domain_left_edge.to_value("code_length")
    match = periodic_match(x, h * kernel_gamma_of(ds), m, rho, period)
    if match is None:
        logger.warning("The file says the box is periodic. This could not be checked (the stored gas densities "
                       "cannot be reproduced): wrapping.")
        return period
    inside, faces = match
    found = (f"stored gas density reproduced for {faces:.0%} of the particles at the faces (with wrapping), "
             f"{inside:.0%} inside the box")
    if faces < 0.75 * inside:
        logger.warning(f"The file says the box is periodic, but its gas does not fit that: {found}. NOT wrapping.")
        return None
    logger.info(f"Periodic box confirmed: {found}. Wrapping.")
    return period


def periodic_match(x, radius, mass, density, period, sample=1000):
    """
    Shares (inside, faces) of sampled particles whose stored density is reproduced, within 3% of the
    typical ratio inside the box, by summing the kernels of their neighbours across the periodic box.
    "faces" are particles whose kernel crosses a periodic face. None if there is nothing to tell
    from: too few of either kind, or less than half of the inner ones are reproduced.
    ``x`` starts at 0, ``radius`` is where each kernel ends, ``period`` is 0 along open axes.
    """
    from scipy.spatial import cKDTree     # here: reading the .h5 files must need only numpy

    x = np.array(x, dtype=np.float64)
    period = np.asarray(period, dtype=np.float64)
    axes = period > 0
    x[:, axes] %= period[axes]
    x[:, axes] = np.where(x[:, axes] >= period[axes], 0.0, x[:, axes])
    at_face = ((x[:, axes] < radius[:, None]) | (x[:, axes] > period[axes] - radius[:, None])).any(axis=1)
    rng = np.random.default_rng(0)
    groups = [np.flatnonzero(~at_face), np.flatnonzero(at_face)]
    if min(len(g) for g in groups) < 50:
        return None
    tree = cKDTree(x, boxsize=np.where(axes, period, 0.0))
    ratios = []
    for group in groups:
        chosen = rng.choice(group, min(sample, len(group)), replace=False)
        q = np.empty(len(chosen))
        for k, (i, near) in enumerate(zip(chosen, tree.query_ball_point(x[chosen], radius[chosen], workers=-1))):
            d = x[near] - x[i]
            d[:, axes] -= period[axes] * np.round(d[:, axes] / period[axes])
            u = np.minimum(np.linalg.norm(d, axis=1) / radius[i], 1.0)
            # cubic spline; the ratio to the typical inner value cancels most of the difference to other kernels
            w = np.where(u < 0.5, 1 - 6 * u ** 2 + 6 * u ** 3, 2 * (1 - u) ** 3)
            q[k] = 8 / np.pi * np.sum(mass[near] * w) / radius[i] ** 3 / density[i]
        ratios.append(q)
    typical = np.median(ratios[0])
    inside, faces = (float(np.mean(np.abs(q / typical - 1) < 0.03)) for q in ratios)
    return (inside, faces) if inside >= 0.5 else None


def resolve_ptype(ds, ptype):
    """`ptype`, with "gas" meaning the dataset's SPH particle type (PartType0, io, ...)."""
    if ptype == "gas":
        sph = getattr(ds, "_sph_ptypes", ())
        if sph:
            return sph[0]
    return ptype


def read_field(source, ptype, name):
    """One particle field of a yt data source as an array: yt's standard fields in code units, others as yt gives them."""
    values = source[ptype, name]
    return (values.to(CODE_UNITS[name]) if name in CODE_UNITS else values).to_value()


@dataclass
class SPHFields:
    data: Dict[str, np.ndarray] = field(default_factory=dict)

    def __getitem__(self, key: str) -> np.ndarray:
        """Access fields using dictionary-style indexing."""
        try:
            return self.data[key]
        except KeyError:
            raise KeyError(f"Field '{key}' not found in SPH fields.")

    def __getattr__(self, key: str) -> np.ndarray:
        """Access fields using attribute-style, e.g., fields.rho"""
        # Only intercept keys that exist in data
        if key in self.data:
            return self.data[key]
        # Otherwise, let normal attribute lookup raise AttributeError
        raise AttributeError(f"SPHFields has no attribute '{key}'")

    def __contains__(self, key: str) -> bool:
        return key in self.data

    # Safe methods for dictionary-like operations
    def keys(self):
        """Return all field names."""
        return self.data.keys()

    def items(self):
        """Return all (key, value) pairs."""
        return self.data.items()
    
    def filter(self, mask: np.ndarray):
        """
        Return a new SPHFields object with fields filtered by mask.
        
        mask: boolean array of shape (N,)
        """
        filtered_data = {name: arr[mask] for name, arr in self.data.items()}
        return SPHFields(data=filtered_data)

    
@dataclass
class SPHParticleData:
    coordinates: np.ndarray          # (N, 3)
    fields: SPHFields                # what was loaded or calculated, by name ("particle_mass", "smoothing_length", ...)
    time: float
    units: Dict[str, object] = field(default_factory=dict)
    left_edge: np.ndarray = None
    right_edge: np.ndarray = None
    kernel_gamma: float = SWIFT_KERNEL_GAMMA    # kernel radius / smoothing length (see kernel_gamma_of)
    period: np.ndarray = None        # (3,) periodic box length per axis, 0 = does not wrap (see period_of)

    @property
    def N(self) -> int:
        return self.coordinates.shape[0]
    
    def __getitem__(self, key: str) -> np.ndarray:
    # First try direct attribute (coordinates, time, etc.)
        if hasattr(self, key):
            return getattr(self, key)
        # Then fall back to fields dict
        if key in self.fields:
            return self.fields[key]
        raise KeyError(f"Field '{key}' not found in particle data or fields.")
    
    def __getattr__(self, key: str) -> np.ndarray:
        # Look for field data
        if "fields" in self.__dict__ and key in self.fields:
            return self.fields[key]
        raise AttributeError(f"'{key}' not found in particle data or fields.")

    def keys(self):
        """Return all available field names, including attributes and fields."""
        return list(self.__dict__.keys()) + list(self.fields.keys())

    def filter(self, mask: np.ndarray):
        """
        Return a new SPHParticleData object with particles filtered by mask.
        
        mask: boolean array of shape (N,)
        """
        if mask.dtype != bool:
            raise ValueError("Mask must be a boolean array")
        
        if mask.shape[0] != self.N:
            raise ValueError("Mask length must match number of particles")

        return SPHParticleData(
            coordinates=self.coordinates[mask],
            fields=self.fields.filter(mask),
            time=self.time,
            units=self.units,
            left_edge=self.left_edge,
            right_edge=self.right_edge,
            kernel_gamma=self.kernel_gamma,
            period=self.period
        )
    
    
def load_particles(ds, 
                   ptype="stars", 
                   fields: Union[str, List[str], Dict[str, Callable[[], np.ndarray]]] = None, 
                   region=None):
    """
    Load particle data from a yt dataset.

    Parameters
    ----------
    ds : yt Dataset
        The yt dataset object.
    ptype : str
        Particle type name (e.g. 'PartType0', 'io', 'stars'). "gas" picks the dataset's SPH
        particle type, so the same call works for SWIFT, GADGET, GIZMO, AREPO, ...
        Positions are always read; everything else only if it is in `fields`.
    fields : str or list[str] or dict[str, Callable]
        - str: A single field name (e.g., 'particle_mass')
        - list[str]: List of field names to extract (e.g., ['particle_mass', 'smoothing_length']),
            ** [ptype, field] can be checked by ds.derived_field_list / ds.field_list
            yt's standard names particle_mass, smoothing_length and density work for every
            code and are read in code units (CODE_UNITS); names on disk work too.
        - Dict of field name to callable that returns the field array (None: read the field of that name).
            Example:
            def custom_field(data=None):   # load_particles passes the snapshot as `data`
                ad = ds.all_data()
                data = ad[ptype, "SomeField"].to_value()
                return np.ascontiguousarray(data)
            You may use generate_species_fraction_fields to create such a dict for species
            fractions for SWIFT datasets. To combine multiple such dicts (e.g. several
            species), merge them yourself before calling this function:
                fields = {**O_fields, **H_fields}
            Additional fields must be added manually to the dict by callable functions.
    region : yt object or None
        A region (sphere, box) to subset particles

    Returns
    -------
    SPHParticleData
        A structured container of particle data: coordinates, fields, time, and units.
    """
    ptype = resolve_ptype(ds, ptype)
    data_source = ds.all_data() if region is None else region
    if (ptype, "particle_position") not in ds.derived_field_list:
        raise KeyError(f"yt has no {(ptype, 'particle_position')} field; particle types in this "
                       f"dataset: {sorted(getattr(ds, 'particle_types', []))}")
    coordinates = read_field(data_source, ptype, "particle_position")
    n = coordinates.shape[0]
    logger.debug(f"Loading {n} particles of type '{ptype}'.")
    logger.debug(f"{'-'*50}")

    left_edge = ds.domain_left_edge.to_value() if ds.domain_left_edge is not None else None
    right_edge = ds.domain_right_edge.to_value() if ds.domain_right_edge is not None else None
    if region is not None:
        # the grid made from these particles should span the region, not the whole domain
        from .volume_data import _region_bbox
        bbox = _region_bbox(region)
        if bbox is not None:
            left_edge, right_edge = bbox
    logger.debug(f"  Left edge: {left_edge}")
    logger.debug(f"  Right edge: {right_edge}")

    field_data = {}
    if fields is not None:
        if isinstance(fields, str):
            field_data[fields] = read_field(data_source, ptype, fields)
            logger.debug(f"  Field '{fields}' loaded for {field_data[fields].shape[0]} particles.")

        elif isinstance(fields, list):
            for f in fields:
                if not isinstance(f, str):
                    raise ValueError(f"List `fields` must contain only field name strings, got {type(f)}.")
                field_data[f] = read_field(data_source, ptype, f)
                logger.debug(f"  Field '{f}' loaded for {field_data[f].shape[0]} particles.")

        elif isinstance(fields, dict):
            for f, func in fields.items():
                if func is None:
                    field_data[f] = read_field(data_source, ptype, f)
                    continue
                if not callable(func):
                    raise ValueError(f"Field '{f}' in fields dict must be a callable returning an array.")
                # getters with a `data` parameter (e.g. generate_species_fraction_fields) get
                # this snapshot's data source; plain zero-argument callables are called as is
                if "data" in inspect.signature(func).parameters:
                    field_data[f] = func(data_source)
                else:
                    field_data[f] = func()
                logger.debug(f"  Field '{f}' loaded via callable for {field_data[f].shape[0]} particles.")

        else:
            raise ValueError(
                "Fields parameter must be a field name (str), a list of field names, "
                "or a dict of field name to callable."
            )
                    
    sph_fields_data = SPHFields(data=field_data)

    unit_dict = {
        "length": (ds.length_unit.v, str(ds.length_unit.units)),
        "mass": (ds.mass_unit.v, str(ds.mass_unit.units)),
        "time": (ds.time_unit.v, str(ds.time_unit.units)),
    }
    
    logger.debug(f"  Units: {unit_dict}")
    logger.debug(f"{'='*50}")
   
    return SPHParticleData(
        coordinates=coordinates,
        fields=sph_fields_data,
        time=ds.current_time.v, 
        units=unit_dict,
        left_edge=left_edge,
        right_edge=right_edge,
        kernel_gamma=kernel_gamma_of(ds),
        # a region holds only its own particles, not the ones across the edge
        period=checked_period(ds) if region is None else None
    )