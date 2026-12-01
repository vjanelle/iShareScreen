from isharescreen.frontend.desktop import windows_hdr


def test_white_level_follows_the_window_monitor_and_caches_queries(monkeypatch):
    calls = []
    monkeypatch.setattr(windows_hdr, "_white_levels", lambda: calls.append(1) or {"display1": 480, "display2": 240})
    monkeypatch.setattr(windows_hdr, "_monitor_name", lambda hwnd: "display1" if hwnd == 1 else "display2")
    clock = [100.0]
    monkeypatch.setattr(windows_hdr.time, "monotonic", lambda: clock[0])
    luminance = windows_hdr.WindowsHdrLuminance()
    assert luminance.for_window(1) == 480
    assert luminance.for_window(2) == 240
    assert len(calls) == 1
    clock[0] += 2
    assert luminance.for_window(2) == 240
    assert len(calls) == 2


def test_failed_white_level_query_uses_hdr_reference_white(monkeypatch):
    def fail():
        raise OSError("query unavailable")
    monkeypatch.setattr(windows_hdr, "_white_levels", fail)
    monkeypatch.setattr(windows_hdr, "_monitor_name", lambda hwnd: "unknown")
    assert windows_hdr.WindowsHdrLuminance().for_window(1) == 203
