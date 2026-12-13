import sys
from unittest.mock import Mock

import numpy as np
import pytest

from isharescreen.frontend.desktop import app, audio_sink
from isharescreen.proxy.session import Session, SessionConfig


def test_audio_during_connect(monkeypatch):
    monkeypatch.setitem(sys.modules, "sounddevice", Mock())
    monkeypatch.setattr(audio_sink.time, "monotonic", lambda: 1.0)
    session = Session(SessionConfig(host="test", username="test", password=""))
    session._aac = Mock()
    session._audio_decryptor = Mock()
    session._audio_decryptor.decrypt.return_value = (b"", b"audio")
    samples = np.full((480, 2), 0.25, dtype=np.float32)
    session._aac.decode.return_value = samples
    monkeypatch.setattr(session, "connect", lambda: session._handle_audio_rtp(b"packet"))
    sink = app._connect_with_audio(session, True)
    try:
        assert session._playback_status(100) == "Output stalled"
        out = np.zeros_like(samples)
        sink._cb(out, len(samples), None, None)
        np.testing.assert_array_equal(out, samples)
        assert session._playback_status(100) == "Playing"
        sink.feed(np.zeros_like(samples))
        assert session._playback_status(100) == "Decoded silence"
        assert session._playback_status(100) == "No decoded audio"
        assert session._playback_status(0) == "No audio packets"
        session._audio_user_mute = True
        assert session._playback_status(100) == "Muted"
    finally:
        sink.stop()


def test_connection_failure_releases_output(monkeypatch):
    sink = Mock(spec=audio_sink.AudioSink)
    monkeypatch.setattr(app, "make_audio_sink", lambda: sink)
    session = Mock()
    session.connect.side_effect = OSError("offline")
    with pytest.raises(OSError):
        app._connect_with_audio(session, True)
    session.set_audio_callback.assert_called_with(None)
    sink.stop.assert_called_once()


def test_disabled_audio_never_opens_device(monkeypatch):
    factory = Mock()
    monkeypatch.setattr(app, "make_audio_sink", factory)
    session = Mock()
    assert app._connect_with_audio(session, False) is None
    session.connect.assert_called_once()
    factory.assert_not_called()
