from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from isharescreen.proxy.session import Session, SessionConfig


@pytest.mark.parametrize("hdr", [False, True])
@pytest.mark.parametrize("codec", ["hevc", "avc"])
def test_dynamic_resize_preserves_hdr_request(monkeypatch, hdr, codec):
    from isharescreen.proxy.protocol import rfb
    build = Mock(return_value=b"display-config")
    monkeypatch.setattr(rfb, "build_virtual_display", build)
    session = Session(SessionConfig(host="test", username="test", password="", hdr=hdr))
    session._video_codec = codec
    session._negotiation = SimpleNamespace(sock=object(), cipher=SimpleNamespace(encrypt_and_send=Mock()))
    session.request_fir = Mock()
    session.send_dynamic_resolution(1920, 1080, hidpi_scale=1)
    assert build.call_args.kwargs["hdr"] is hdr
    assert session.request_fir.call_count == (0 if codec == "hevc" else 1)


@pytest.mark.parametrize("hdr,expected", [(False, "bgra8unorm"), (True, "rgba16float")])
def test_windows_surface_uses_scrgb_only_when_requested(monkeypatch, hdr, expected):
    from isharescreen.frontend.desktop import app
    monkeypatch.setattr(app.sys, "platform", "win32")
    context = SimpleNamespace(get_preferred_format=lambda adapter: "bgra8unorm-srgb", configure=Mock())
    device = SimpleNamespace(adapter=SimpleNamespace(info={"backend_type": "D3D12"}))
    assert app._configure_surface(context, device, hdr=hdr) == expected
    assert context.configure.call_args.kwargs["format"] == expected
