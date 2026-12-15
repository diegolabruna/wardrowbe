import logging
import multiprocessing
import threading
from abc import ABC, abstractmethod
from concurrent.futures import ProcessPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from io import BytesIO

import httpx
from PIL import Image

from app.config import get_settings
from app.workers import rembg_child

logger = logging.getLogger(__name__)


class BackgroundRemovalProvider(ABC):
    @abstractmethod
    def remove(self, image: Image.Image) -> Image.Image:
        """Remove background from image. Returns RGBA image with transparent background."""


class RembgProvider(BackgroundRemovalProvider):
    """rembg in a child process that exits once it has been idle for `idle_seconds`.

    rembg plus a loaded u2net session take about 900 MB, and the process kept them for its whole
    life once the first job had loaded them. On a host with no memory to spare, that first load
    starved the whole node. The child gives the memory back when the work stops; a bulk batch
    keeps it alive between jobs, so the model loads once per batch rather than once per photo.
    It also confines an out-of-memory kill to the child: the job fails and the worker lives on.

    The child is spawned, not forked: the worker runs an event loop and threads, which a fork
    would copy in an undefined state. Jobs share the one child, so concurrent removals queue.
    """

    def __init__(self, model: str = "u2net", idle_seconds: float = 60.0):
        self.model = model
        self.idle_seconds = idle_seconds
        self._lock = threading.Lock()
        self._pool: ProcessPoolExecutor | None = None
        self._busy = 0
        self._idle_timer: threading.Timer | None = None

    def remove(self, image: Image.Image) -> Image.Image:
        with self._lock:
            self._cancel_idle_timer()
            if self._pool is None:
                self._pool = ProcessPoolExecutor(
                    max_workers=1,
                    mp_context=multiprocessing.get_context("spawn"),
                    initializer=rembg_child.load_session,
                    initargs=(self.model,),
                )
            pool = self._pool
            self._busy += 1

        try:
            return pool.submit(rembg_child.remove, image).result()
        except BrokenProcessPool:
            # The child died: killed for memory mid-job, or its initializer failed (the child
            # logs that traceback itself). Drop its pool so the next job starts a fresh child
            # instead of failing on this broken one.
            logger.error("Background removal process exited unexpectedly; the next job starts anew")
            with self._lock:
                if self._pool is pool:
                    self._pool = None
            pool.shutdown(wait=False)
            raise
        finally:
            with self._lock:
                self._busy -= 1
                if self._busy == 0 and self._pool is not None:
                    self._idle_timer = threading.Timer(self.idle_seconds, self._shutdown_if_idle)
                    self._idle_timer.daemon = True
                    self._idle_timer.start()

    def close(self) -> None:
        """Stop the child now, waiting for any job it is running."""
        with self._lock:
            self._cancel_idle_timer()
            pool, self._pool = self._pool, None
        if pool is not None:
            pool.shutdown(wait=True)

    def _cancel_idle_timer(self) -> None:
        if self._idle_timer is not None:
            self._idle_timer.cancel()
            self._idle_timer = None

    def _shutdown_if_idle(self) -> None:
        with self._lock:
            # A job may have cancelled this timer (and maybe armed a newer one) between it
            # firing and this taking the lock. Timer runs this in its own thread, so the timer
            # still armed is this one exactly when it is the current thread.
            if self._idle_timer is not threading.current_thread():
                return
            pool, self._pool = self._pool, None
            self._idle_timer = None
        pool.shutdown(wait=True)


class HttpProvider(BackgroundRemovalProvider):
    def __init__(self, url: str, api_key: str | None = None):
        self.url = url.rstrip("/")
        self.api_key = api_key

    def remove(self, image: Image.Image) -> Image.Image:
        buf = BytesIO()
        image.save(buf, format="PNG")
        buf.seek(0)

        headers = {}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        with httpx.Client(timeout=120, follow_redirects=True) as client:
            response = client.post(
                f"{self.url}/api/remove-background",
                files={"file": ("image.png", buf, "image/png")},
                headers=headers,
            )
            response.raise_for_status()

        return Image.open(BytesIO(response.content)).convert("RGBA")


_provider: BackgroundRemovalProvider | None = None


def get_provider() -> BackgroundRemovalProvider:
    global _provider
    if _provider is not None:
        return _provider

    settings = get_settings()
    provider_type = settings.bg_removal_provider

    if provider_type == "rembg":
        _provider = RembgProvider(
            model=settings.bg_removal_model, idle_seconds=settings.bg_removal_idle_seconds
        )
    elif provider_type == "http":
        if not settings.bg_removal_url:
            raise ValueError("BG_REMOVAL_URL is required when BG_REMOVAL_PROVIDER=http")
        _provider = HttpProvider(url=settings.bg_removal_url, api_key=settings.bg_removal_api_key)
    else:
        raise ValueError(f"Unknown BG_REMOVAL_PROVIDER: {provider_type}. Use 'rembg' or 'http'.")

    return _provider


def close_provider() -> None:
    """Stop a rembg child process, if one is running. For worker shutdown."""
    if isinstance(_provider, RembgProvider):
        _provider.close()
