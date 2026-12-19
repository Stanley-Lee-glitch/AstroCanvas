import math

import json

from astrocanvas.backend.calculate.camera_path import camera_track, core_track, read_camera_track, zoom_distance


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


def test_zoom_distance_is_log_space():
    assert math.isclose(zoom_distance(0.5, 100.0, 1.0), 10.0)           # halfway in log = geometric mean
    assert zoom_distance(0.0, 100.0, 1.0) == 100.0 and zoom_distance(1.0, 100.0, 1.0) == 1.0


def test_camera_track_settings_are_automatic_and_overridable():
    cores = _cores([2, 2, 2, 3, 6, 10, 10, 10, 10, 10, 10, 10, 10])
    t = camera_track(cores, snapshot_step=5)
    assert t["form_value"] == 4.0 and t["formed_frame"] == 4        # a quarter of the rise 2 -> 10
    assert t["zoom_snapshots"] == round(8 / 3 * 5, 2)                # a third of the 8 frames left, in snapshots
    assert set(t["auto"]) == {"form_value", "zoom_snapshots", "smooth_snapshots"}
    assert t["frames"][0]["progress"] == 0 and t["frames"][12]["progress"] == 1
    o = camera_track(cores, snapshot_step=5, override={"form_value": 9})
    assert o["formed_frame"] == 5 and o["auto"] == ["zoom_snapshots", "smooth_snapshots"]


def test_read_camera_track_from_sequence_json(tmp_path):
    frames = [{"frame": i, "snapshot_number": 5 * i, "files": [],
               "facts": {"Cloud": {"core": {"position": [float(i), 0, 0], "max": m}}}}
              for i, m in enumerate([2, 2, 3, 6, 10, 10, 10])]
    seq = {"frames": frames}
    seq["camera_track"] = json.loads(json.dumps(camera_track(
        {f["frame"]: f["facts"]["Cloud"]["core"] for f in frames}, 5)))       # as written: str keys
    (tmp_path / "sequence.json").write_text(json.dumps(seq))
    stored = read_camera_track(str(tmp_path))
    assert stored["frames"][6] == seq["camera_track"]["frames"]["6"]
    again = read_camera_track(str(tmp_path), {"form_value": 9.5})
    assert again["formed_frame"] == 4 and again["form_value"] == 9.5
