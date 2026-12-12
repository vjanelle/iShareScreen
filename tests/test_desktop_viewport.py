import pytest

from isharescreen.frontend.desktop.app import _video_point
from isharescreen.frontend.desktop.gpu import video_extent


@pytest.mark.parametrize("width,height", [(3440, 1369), (3441, 1368), (3441, 1369)])
def test_even_rounded_canvas_stays_pixel_aligned(width, height):
    size = width, height
    assert video_extent(*size, 3440, 1368) == (3440, 1368)
    assert _video_point(1720, 684, *size, size, 3440, 1368) == (1720, 684)
    assert _video_point(3440, 1368, *size, size, 3440, 1368) == (3439, 1367)


def test_scaled_canvas_still_fills_window_and_maps_logical_input():
    assert video_extent(3000, 1800, 2000, 1200) == (3000, 1800)
    assert _video_point(750, 450, 1500, 900, (3000, 1800), 2000, 1200) == (1000, 600)
