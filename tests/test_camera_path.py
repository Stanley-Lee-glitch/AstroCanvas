import math

from astrocanvas.Backend.calculate.camera_path import auto_camera_path, core_track, zoom_distance


def _cores(peaks, positions=None):
    positions = positions or [(float(i), 0.0, 0.0) for i in range(len(peaks))]
    return {i: {"position": positions[i], "max": m} for i, m in enumerate(peaks)}


def test_holds_home_until_formation_then_locks_on():
    track = core_track(_cores([1, 2, 3, 4, 5, 5, 5, 5]), form_value=3, zoom_frames=2, smooth=0, verbose=False)
    assert [t["progress"] for t in track.values()][:3] == [0.0, 0.0, 0.0]
    assert track[3]["progress"] == 0.5 and track[4]["progress"] == 1.0 and track[7]["progress"] == 1.0
    assert track[0]["center"] == (0.0, 0.0, 0.0)
    assert track[7]["center"] == (7.0, 0.0, 0.0)


def test_never_forms_and_already_formed():
    assert all(t["progress"] == 0 for t in core_track(_cores([1, 1, 1]), 5, verbose=False).values())
    assert all(t["progress"] == 1 for t in core_track(_cores([6, 6, 6]), 5, verbose=False).values())
    assert core_track({}, verbose=False) == {}


def test_pre_formation_noise_is_ignored_by_smoothing():
    # the densest cell jumps around before formation; the path must not drift towards it
    pos = [(50.0, 0, 0), (-50.0, 0, 0), (1.0, 0, 0), (1.0, 0, 0), (1.0, 0, 0)]
    track = core_track(_cores([0, 0, 9, 9, 9], pos), form_value=5, zoom_frames=1, smooth=1.0, verbose=False)
    assert abs(track[4]["center"][0] - 1.0) < 1e-9


def test_auto_camera_path_zooms_in_log_space():
    path = auto_camera_path(_cores([0, 9, 9, 9]), far=100.0, near=1.0, form_value=5, zoom_frames=2, smooth=0, verbose=False)
    assert path[0]["distance"] == 100.0 and path[3]["distance"] == 1.0
    assert math.isclose(path[2]["distance"], 10.0)           # halfway in log = geometric mean
    assert math.isclose(zoom_distance(0.5, 100.0, 1.0), 10.0)
    still = auto_camera_path(_cores([0, 9, 9]), far=100.0, near=1.0, form_value=5, zoom=False, verbose=False)
    assert all(p["distance"] == 100.0 for p in still.values())
