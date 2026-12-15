import os
import time
from concurrent.futures.process import BrokenProcessPool
from io import BytesIO
from unittest.mock import MagicMock, patch

import pytest
from PIL import Image

from app.services.background_removal import (
    BackgroundRemovalProvider,
    HttpProvider,
    RembgProvider,
    close_provider,
    get_provider,
)
from app.workers import rembg_child


def _make_rgba_image(w=100, h=100):
    return Image.new("RGBA", (w, h), (255, 0, 0, 128))


def _make_rgb_image(w=100, h=100):
    return Image.new("RGB", (w, h), (200, 150, 100))


_FAKE_REMBG = """
import os

SESSIONS = 0


def new_session(model):
    global SESSIONS
    SESSIONS += 1
    return {"model": model}


def remove(image, session):
    if image.size == (13, 13):
        os._exit(1)  # stands in for the kernel killing the child for memory
    out = image.convert("RGBA")
    out.info.update(pid=os.getpid(), sessions=SESSIONS, model=session["model"])
    return out
"""


@pytest.fixture
def fake_rembg(tmp_path, monkeypatch):
    """A stand-in rembg the spawned child imports: spawn hands the child this sys.path."""
    (tmp_path / "rembg.py").write_text(_FAKE_REMBG)
    monkeypatch.syspath_prepend(str(tmp_path))


def _wait_for(condition, timeout=10.0):
    deadline = time.monotonic() + timeout
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError("condition not met in time")
        time.sleep(0.05)


class TestRembgChild:
    def test_load_session_then_remove(self):
        mock_new_session = MagicMock(return_value="fake-session")
        mock_remove = MagicMock(return_value=_make_rgba_image())
        with patch.dict(
            "sys.modules", {"rembg": MagicMock(new_session=mock_new_session, remove=mock_remove)}
        ):
            rembg_child.load_session("isnet-general-use")
            image = _make_rgb_image()
            result = rembg_child.remove(image)

        mock_new_session.assert_called_once_with("isnet-general-use")
        mock_remove.assert_called_once_with(image, session="fake-session")
        assert result.mode == "RGBA"


class TestRembgProvider:
    def test_removes_in_a_child_process(self, fake_rembg):
        provider = RembgProvider(model="u2net", idle_seconds=60)
        try:
            result = provider.remove(_make_rgb_image())
        finally:
            provider.close()

        assert result.mode == "RGBA"
        assert result.size == (100, 100)
        assert result.info["model"] == "u2net"
        assert result.info["pid"] != os.getpid()

    def test_jobs_in_a_row_share_the_child_and_its_session(self, fake_rembg):
        provider = RembgProvider(model="u2net", idle_seconds=60)
        try:
            first = provider.remove(_make_rgb_image())
            second = provider.remove(_make_rgb_image())
        finally:
            provider.close()

        assert first.info["pid"] == second.info["pid"]
        assert second.info["sessions"] == 1

    def test_idle_child_exits_and_the_next_job_starts_another(self, fake_rembg):
        provider = RembgProvider(model="u2net", idle_seconds=0.1)
        try:
            first = provider.remove(_make_rgb_image())
            _wait_for(lambda: provider._pool is None)
            _wait_for(lambda: not _pid_alive(first.info["pid"]))
            second = provider.remove(_make_rgb_image())
        finally:
            provider.close()

        assert second.info["pid"] != first.info["pid"]

    def test_a_job_keeps_the_child_past_an_idle_timer_it_cancelled(self, fake_rembg):
        provider = RembgProvider(model="u2net", idle_seconds=1.0)
        try:
            first = provider.remove(_make_rgb_image())
            time.sleep(0.5)
            second = provider.remove(_make_rgb_image())
            time.sleep(0.7)  # past the first job's timer, short of the second's
            assert provider._pool is not None
            third = provider.remove(_make_rgb_image())
        finally:
            provider.close()

        assert first.info["pid"] == second.info["pid"] == third.info["pid"]

    def test_a_dead_child_fails_its_job_and_the_next_job_starts_another(self, fake_rembg):
        provider = RembgProvider(model="u2net", idle_seconds=60)
        try:
            with pytest.raises(BrokenProcessPool):
                provider.remove(_make_rgb_image(13, 13))
            result = provider.remove(_make_rgb_image())
        finally:
            provider.close()

        assert result.mode == "RGBA"

    def test_close_stops_the_child(self, fake_rembg):
        provider = RembgProvider(model="u2net", idle_seconds=60)
        pid = provider.remove(_make_rgb_image()).info["pid"]

        provider.close()

        assert provider._pool is None
        _wait_for(lambda: not _pid_alive(pid))

    def test_close_without_a_child_is_a_no_op(self):
        RembgProvider().close()


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


class TestHttpProvider:
    def test_remove_posts_to_url(self):
        provider = HttpProvider(url="http://bg-service:5000", api_key="test-key")
        png_bytes = BytesIO()
        _make_rgba_image().save(png_bytes, format="PNG")
        png_bytes.seek(0)

        mock_response = MagicMock()
        mock_response.status_code = 200
        mock_response.content = png_bytes.getvalue()
        mock_response.raise_for_status = MagicMock()

        with patch("app.services.background_removal.httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.__enter__ = MagicMock(return_value=mock_client)
            mock_client.__exit__ = MagicMock(return_value=False)
            mock_client.post.return_value = mock_response
            mock_client_cls.return_value = mock_client

            result = provider.remove(_make_rgb_image())

        mock_client.post.assert_called_once()
        call_kwargs = mock_client.post.call_args
        assert "http://bg-service:5000/api/remove-background" in call_kwargs.args
        assert result.mode == "RGBA"

    def test_strips_trailing_slash(self):
        provider = HttpProvider(url="http://bg-service:5000/")
        assert provider.url == "http://bg-service:5000"

    def test_auth_header_when_api_key_set(self):
        provider = HttpProvider(url="http://bg-service:5000", api_key="my-key")
        png_bytes = BytesIO()
        _make_rgba_image().save(png_bytes, format="PNG")

        mock_response = MagicMock()
        mock_response.content = png_bytes.getvalue()
        mock_response.raise_for_status = MagicMock()

        with patch("app.services.background_removal.httpx.Client") as mock_client_cls:
            mock_client = MagicMock()
            mock_client.__enter__ = MagicMock(return_value=mock_client)
            mock_client.__exit__ = MagicMock(return_value=False)
            mock_client.post.return_value = mock_response
            mock_client_cls.return_value = mock_client

            provider.remove(_make_rgb_image())

        call_kwargs = mock_client.post.call_args
        assert call_kwargs.kwargs["headers"]["Authorization"] == "Bearer my-key"


class TestGetProvider:
    def setup_method(self):
        import app.services.background_removal as mod

        mod._provider = None

    def test_rembg_provider(self):
        settings = MagicMock()
        settings.bg_removal_provider = "rembg"
        settings.bg_removal_model = "u2net"
        settings.bg_removal_idle_seconds = 30.0
        with patch("app.services.background_removal.get_settings", return_value=settings):
            provider = get_provider()
        assert isinstance(provider, RembgProvider)
        assert provider.model == "u2net"
        assert provider.idle_seconds == 30.0

    def test_http_provider(self):
        settings = MagicMock()
        settings.bg_removal_provider = "http"
        settings.bg_removal_url = "http://withoutbg:5000"
        settings.bg_removal_api_key = "key123"
        with patch("app.services.background_removal.get_settings", return_value=settings):
            provider = get_provider()
        assert isinstance(provider, HttpProvider)
        assert provider.url == "http://withoutbg:5000"
        assert provider.api_key == "key123"

    def test_http_provider_requires_url(self):
        settings = MagicMock()
        settings.bg_removal_provider = "http"
        settings.bg_removal_url = None
        with (
            patch("app.services.background_removal.get_settings", return_value=settings),
            pytest.raises(ValueError, match="BG_REMOVAL_URL is required"),
        ):
            get_provider()

    def test_unknown_provider_raises(self):
        settings = MagicMock()
        settings.bg_removal_provider = "magic"
        with (
            patch("app.services.background_removal.get_settings", return_value=settings),
            pytest.raises(ValueError, match="Unknown BG_REMOVAL_PROVIDER"),
        ):
            get_provider()

    def test_provider_is_cached(self):
        settings = MagicMock()
        settings.bg_removal_provider = "rembg"
        settings.bg_removal_model = "u2net"
        with patch("app.services.background_removal.get_settings", return_value=settings):
            p1 = get_provider()
            p2 = get_provider()
        assert p1 is p2

    def test_close_provider_stops_the_rembg_child(self):
        import app.services.background_removal as mod

        mod._provider = MagicMock(spec=RembgProvider)
        close_provider()
        mod._provider.close.assert_called_once()

    def test_close_provider_ignores_other_providers(self):
        import app.services.background_removal as mod

        mod._provider = HttpProvider(url="http://bg-service:5000")
        close_provider()  # nothing to stop, nothing raised

    def test_is_abstract(self):
        with pytest.raises(TypeError):
            BackgroundRemovalProvider()
