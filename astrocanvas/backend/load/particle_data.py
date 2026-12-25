# SPH particle data structures and loading functions for yt datasets.

import inspect
import warnings
import numpy as np
from dataclasses import dataclass, field
from typing import List, Dict, Union, Callable

import logging
logger = logging.getLogger("astrocanvas")

# yt's standard particle fields and the code units they are returned in. Every yt
# frontend maps its own on-disk names (SWIFT "Mass", GIZMO "Masses", ...) to these.
STANDARD_FIELDS = {
    "coordinates": ("particle_position", "code_length"),
    "smoothing_lengths": ("smoothing_length", "code_length"),
    "masses": ("particle_mass", "code_mass"),
    "densities": ("density", "code_mass/code_length**3"),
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


def resolve_ptype(ds, ptype):
    """`ptype`, with "gas" meaning the dataset's SPH particle type (PartType0, io, ...)."""
    if ptype == "gas":
        sph = getattr(ds, "_sph_ptypes", ())
        if sph:
            return sph[0]
    return ptype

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
    smoothing_lengths: np.ndarray    # (N,)
    masses: np.ndarray              # (N,)
    densities: np.ndarray           # (N,)
    fields: SPHFields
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
    # First try direct attribute (masses, densities, smoothing_lengths, etc.)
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
            masses=self.masses[mask],
            densities=self.densities[mask],
            smoothing_lengths=self.smoothing_lengths[mask],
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
        Positions, smoothing lengths, masses and densities are read through yt's standard
        fields (particle_position, smoothing_length, particle_mass, density) in code units,
        so any code yt can load works without knowing its on-disk names.
    fields : str or list[str] or dict[str, Callable]
        - str: A single field name (e.g., 'mass')
        - list[str]: List of field names to extract (e.g., ['mass', 'temperature']),
            ** [ptype, field] can be checked by ds.derived_field_list / ds.field_list
        - Dict of field name to callable that returns the field array.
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
        A structured container of particle data, including coordinates, smoothing lengths, fields, time, and units.
    """
    ptype = resolve_ptype(ds, ptype)
    data_source = ds.all_data() if region is None else region
    available = set(ds.derived_field_list)

    def _standard(key):
        """yt's standard field for `key`, in code units, or None if yt has none for ptype."""
        name, unit = STANDARD_FIELDS[key]
        if (ptype, name) not in available:
            return None
        return data_source[ptype, name].to(unit).to_value()

    coordinates = _standard("coordinates")
    if coordinates is None:
        raise KeyError(f"yt has no {(ptype, 'particle_position')} field; particle types in this "
                       f"dataset: {sorted(getattr(ds, 'particle_types', []))}")
    n = coordinates.shape[0]
    logger.debug(f"Loading {n} particles of type '{ptype}'.")
    logger.debug(f"{'-'*50}")

    smoothing_lengths = _standard("smoothing_lengths")
    if smoothing_lengths is None:
        smoothing_lengths = np.ones(n)
        warnings.warn(f"yt has no smoothing_length for {ptype!r}: every particle gets smoothing length 1 "
                      "(code units). Deposited grids will not be physical.", stacklevel=2)

    masses = _standard("masses")
    if masses is None:
        masses = np.ones(n)
        warnings.warn(f"yt has no particle_mass for {ptype!r}: every particle gets mass 1. "
                      "Deposited density will not be physical.", stacklevel=2)

    densities = _standard("densities")
    if densities is None:
        densities = np.ones(n)
        warnings.warn(f"yt has no density for {ptype!r}: intensive fields will be mass-weighted "
                      "averages instead of SPH volume-weighted ones.", stacklevel=2)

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
            field_data[fields] = data_source[ptype, fields].to_value()
            logger.debug(f"  Field '{fields}' loaded for {field_data[fields].shape[0]} particles.")

        elif isinstance(fields, list):
            for f in fields:
                if not isinstance(f, str):
                    raise ValueError(f"List `fields` must contain only field name strings, got {type(f)}.")
                field_data[f] = data_source[ptype, f].to_value()
                logger.debug(f"  Field '{f}' loaded for {field_data[f].shape[0]} particles.")

        elif isinstance(fields, dict):
            for f, func in fields.items():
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
        smoothing_lengths=smoothing_lengths,
        masses=masses,
        densities=densities,
        fields=sph_fields_data,
        time=ds.current_time.v, 
        units=unit_dict,
        left_edge=left_edge,
        right_edge=right_edge,
        kernel_gamma=kernel_gamma_of(ds),
        # a region holds only its own particles, not the ones across the edge
        period=period_of(ds) if region is None else None
    )