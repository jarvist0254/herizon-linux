"""Launcher geometry: persistence, clamping, and multi-monitor recovery."""
import json

import pytest

from li.desktop_position import (
    LauncherGeometryStore,
    ScreenRect,
    clamp_to_screens,
    contain_panel,
    default_launcher_position,
    fully_contained,
    is_visible,
    screens_from_rects,
)


PRIMARY = ScreenRect(0, 0, 1280, 720)
SECONDARY = ScreenRect(1280, -200, 1440, 900)


def test_visible_keeps_negative_and_secondary_positions():
    assert is_visible(-50, 100, 104, 48, [PRIMARY])
    assert is_visible(1300, 0, 104, 48, [PRIMARY, SECONDARY])
    assert not is_visible(5000, 5000, 104, 48, [PRIMARY, SECONDARY])


def test_clamp_keeps_a_visible_position_unchanged():
    assert clamp_to_screens(-50, 100, 104, 48, [PRIMARY]) == (-50, 100)
    assert clamp_to_screens(1300, 0, 104, 48, [PRIMARY, SECONDARY]) == (1300, 0)


def test_clamp_recovers_off_screen_to_primary_corner():
    placed = clamp_to_screens(5000, 5000, 104, 48, [PRIMARY])
    assert placed == (1280 - 104 - 16, 720 - 48 - 16)
    assert is_visible(*placed, 104, 48, [PRIMARY])


def test_clamp_recovers_after_monitor_removal():
    saved = (1350, 100)
    assert is_visible(*saved, 104, 48, [PRIMARY, SECONDARY])
    recovered = clamp_to_screens(*saved, 104, 48, [PRIMARY])
    assert recovered != saved
    assert is_visible(*recovered, 104, 48, [PRIMARY])


def test_default_is_bottom_right_of_primary():
    assert default_launcher_position(104, 48, [PRIMARY]) == (1280 - 104 - 16, 720 - 48 - 16)
    assert default_launcher_position(104, 48, [PRIMARY, SECONDARY]) == (1280 - 104 - 16, 720 - 48 - 16)


def test_rects_reject_garbage_but_keep_negative_origins():
    rects = screens_from_rects([(0, 0, 1280, 720), None, ("a", 0, 1, 1), (0, 0, 0, 10)])
    assert rects == [PRIMARY]
    assert screens_from_rects([(-1920, 0, 1920, 1080)]) == [ScreenRect(-1920, 0, 1920, 1080)]


def test_save_and_load_roundtrip(tmp_path):
    store = LauncherGeometryStore(tmp_path / "state")
    assert store.load() is None
    store.save(1350, -40)
    assert store.load() == (1350, -40)
    reopened = LauncherGeometryStore(tmp_path / "state")
    assert reopened.load() == (1350, -40)


def test_save_rejects_unbounded_coordinates(tmp_path):
    store = LauncherGeometryStore(tmp_path / "state")
    with pytest.raises(ValueError):
        store.save(100000, 0)
    with pytest.raises(ValueError):
        store.save(0, True)


def test_corrupt_geometry_returns_none_without_erasing(tmp_path):
    path = tmp_path / "state" / "desktop-launcher-geometry.json"
    path.parent.mkdir(parents=True)
    path.write_bytes(b"{not json")
    store = LauncherGeometryStore(tmp_path / "state")
    assert store.load() is None
    assert path.read_bytes() == b"{not json"


def test_wrong_schema_returns_none_without_erasing(tmp_path):
    path = tmp_path / "state" / "desktop-launcher-geometry.json"
    path.parent.mkdir(parents=True)
    payload = json.dumps({"version": 1, "x": 10, "y": 20, "extra": 1}).encode()
    path.write_bytes(payload)
    assert LauncherGeometryStore(tmp_path / "state").load() is None
    assert path.read_bytes() == payload


def test_reset_clears_saved_position(tmp_path):
    store = LauncherGeometryStore(tmp_path / "state")
    store.save(100, 100)
    store.reset()
    assert store.load() is None


def test_partial_intersection_is_visible_but_not_contained():
    # A 1px sliver still counts for launcher persistence ...
    assert is_visible(1279, 100, 430, 590, [PRIMARY])
    assert not fully_contained(1279, 100, 430, 590, [PRIMARY])
    # ... but the panel policy repositions it fully onscreen.
    assert contain_panel(1279, 100, 430, 590, [PRIMARY]) == (1280 - 430, 100, 430, 590)
    # Launcher persistence is unchanged by the panel policy.
    assert clamp_to_screens(1279, 100, 104, 48, [PRIMARY]) == (1279, 100)


def test_contained_panel_is_left_unchanged():
    assert fully_contained(100, 100, 430, 590, [PRIMARY])
    assert contain_panel(100, 100, 430, 590, [PRIMARY]) == (100, 100, 430, 590)
    assert fully_contained(1300, 0, 400, 440, [PRIMARY, SECONDARY])
    assert contain_panel(1300, 0, 400, 440, [PRIMARY, SECONDARY]) == (1300, 0, 400, 440)


def test_panel_follows_largest_part_after_resize_or_removal():
    # Monitor removal: panel lived on the removed secondary.
    moved = contain_panel(1350, 100, 430, 590, [PRIMARY])
    assert fully_contained(*moved, [PRIMARY])
    assert moved[2:] == (430, 590)
    # Resize: screen shrinks so the old corner overflows on every side.
    small = ScreenRect(0, 0, 800, 600)
    moved = contain_panel(700, 500, 430, 590, [small])
    assert moved == (800 - 430, 600 - 590, 430, 590)
    assert fully_contained(*moved, [small])


def test_panel_shrinks_when_screen_is_smaller_than_panel():
    tiny = ScreenRect(0, 32, 200, 200)
    placed = contain_panel(0, 32, 430, 590, [tiny])
    assert placed == (0, 32, 200, 200)
    assert fully_contained(*placed, [tiny])


def test_contain_panel_without_screens_keeps_values():
    assert contain_panel(10, 20, 430, 590, []) == (10, 20, 430, 590)
    assert not fully_contained(10, 20, 430, 590, [])


# --- negative-origin desktops: a monitor placed left of / above primary ---

LEFT = ScreenRect(-1920, 0, 1920, 1080)
ABOVE = ScreenRect(0, -1080, 1920, 1080)


def assert_inside(x, y, width, height, screen):
    """The whole rect lies inside one screen's work area."""
    assert x >= screen.x, (x, screen)
    assert y >= screen.y, (y, screen)
    assert x + width <= screen.x + screen.width, (x, width, screen)
    assert y + height <= screen.y + screen.height, (y, height, screen)


def test_default_position_lands_inside_a_negative_origin_work_area():
    placed = default_launcher_position(104, 48, [LEFT])
    assert_inside(*placed, 104, 48, LEFT)
    assert placed[0] < 0
    placed = default_launcher_position(104, 48, [ABOVE])
    assert_inside(*placed, 104, 48, ABOVE)
    assert placed[1] < 0


def test_default_position_uses_the_first_screen_of_the_desktop():
    screens = [LEFT, PRIMARY]
    assert default_launcher_position(104, 48, screens) == \
        (LEFT.x + LEFT.width - 104 - 16, LEFT.y + LEFT.height - 48 - 16)
    assert_inside(*default_launcher_position(104, 48, screens), 104, 48, LEFT)


def test_clamp_recovers_an_unseen_launcher_into_the_negative_origin_screen():
    # Nothing at y=5000 on either screen, so recovery must land on screens[0]
    # (the left-of-primary monitor), not on positive desktop coordinates.
    placed = clamp_to_screens(-100, 5000, 104, 48, [LEFT, PRIMARY])
    assert placed != (-100, 5000)
    assert_inside(*placed, 104, 48, LEFT)
    assert is_visible(*placed, 104, 48, [LEFT, PRIMARY])


def test_clamp_leaves_a_launcher_that_only_touches_the_negative_screen():
    assert clamp_to_screens(-1000, 500, 104, 48, [LEFT, PRIMARY]) == (-1000, 500)
    assert clamp_to_screens(100, -1000, 104, 48, [ABOVE, PRIMARY]) == (100, -1000)


def test_clamp_recovers_after_the_negative_origin_screen_is_removed():
    saved = (-1000, 500)
    assert is_visible(*saved, 104, 48, [LEFT, PRIMARY])
    placed = clamp_to_screens(*saved, 104, 48, [PRIMARY])
    assert placed != saved
    assert_inside(*placed, 104, 48, PRIMARY)


def test_launcher_is_reachable_not_contained_after_a_resolution_change():
    # The launcher policy is reachability: a saved spot that still intersects
    # the new, smaller work area is kept exactly as the user left it, even
    # though it now overflows the edge.
    shrunk = ScreenRect(0, 0, 1280, 720)
    assert is_visible(1250, 690, 104, 48, [shrunk])
    assert not fully_contained(1250, 690, 104, 48, [shrunk])
    assert clamp_to_screens(1250, 690, 104, 48, [shrunk]) == (1250, 690)
    # A spot that was fine at 1440x900 and is entirely off the new work area
    # is recovered fully inside it.
    assert not is_visible(1380, 830, 104, 48, [shrunk])
    placed = clamp_to_screens(1380, 830, 104, 48, [shrunk])
    assert_inside(*placed, 104, 48, shrunk)
    assert is_visible(*placed, 104, 48, [shrunk])


def test_panel_is_contained_inside_a_negative_origin_screen():
    placed = contain_panel(-1000, 1000, 430, 590, [LEFT])
    assert_inside(*placed, LEFT)
    assert placed[2:] == (430, 590)


def test_panel_follows_the_largest_part_onto_a_negative_origin_screen():
    # Straddling the desktop seam: 350px of the panel sits on the left-of-
    # primary monitor and only 80px on primary, so it must anchor to the
    # negative-origin screen instead of being pushed to x>=0.
    placed = contain_panel(-350, 100, 430, 590, [LEFT, PRIMARY])
    assert placed[2:] == (430, 590)
    assert placed[0] == LEFT.x + LEFT.width - 430 == -430
    assert_inside(*placed, LEFT)


def test_persisted_negative_coordinates_survive_reopen_then_recover(tmp_path):
    store = LauncherGeometryStore(tmp_path / "state")
    store.save(-1800, 500)
    assert LauncherGeometryStore(tmp_path / "state").load() == (-1800, 500)
    assert clamp_to_screens(-1800, 500, 104, 48, [LEFT]) == (-1800, 500)
    placed = clamp_to_screens(-1800, 500, 104, 48, [PRIMARY])
    assert_inside(*placed, 104, 48, PRIMARY)


def test_clamp_recovers_after_resolution_shrink():
    # A position that was valid at the old resolution can be entirely outside
    # the new, smaller work area; it then recovers into the new corner.
    recovered = clamp_to_screens(1200, 400, 104, 48, [ScreenRect(0, 0, 800, 600)])
    assert recovered == (800 - 104 - 16, 600 - 48 - 16)
    assert is_visible(*recovered, 104, 48, [ScreenRect(0, 0, 800, 600)])


def test_clamp_keeps_position_still_valid_within_shrunk_resolution():
    # The work area shrank but the saved spot is still fully inside it; the
    # persisted position must be returned unchanged.
    assert clamp_to_screens(100, 100, 104, 48, [ScreenRect(0, 0, 800, 600)]) == (100, 100)


def test_clamp_recovers_negative_origin_secondary_after_removal():
    # A negative-origin secondary screen was valid at save time; after it is
    # removed the position must recover inside the remaining primary.
    secondary = ScreenRect(-1920, -200, 1920, 1080)
    saved = (-100, -150)
    assert is_visible(*saved, 104, 48, [secondary])
    recovered = clamp_to_screens(*saved, 104, 48, [ScreenRect(0, 0, 1280, 720)])
    assert recovered != saved
    assert is_visible(*recovered, 104, 48, [ScreenRect(0, 0, 1280, 720)])
