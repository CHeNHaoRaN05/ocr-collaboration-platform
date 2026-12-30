"""Configure the inference process and keep all caches in service storage."""
import logging
import os
import re
import site
import sys
from threading import Lock

_handles = []
_lock = Lock()
_paddle = None
log = logging.getLogger(__name__)


def select_device(paddle, requested):
    """Check actual CUDA and cuDNN execution before constructing any models."""
    requested = requested.strip().lower()
    if not re.fullmatch(r"auto|cpu|gpu(?::[0-9]+)?", requested):
        raise ValueError("OCR_DEVICE must be auto, cpu, gpu or gpu:N")
    device = "cpu"
    if requested != "cpu":
        try:
            if not paddle.is_compiled_with_cuda() or not paddle.device.cuda.device_count():
                raise RuntimeError("No CUDA-enabled Paddle device")
            device = "gpu:0" if requested in {"gpu", "auto"} else requested
            paddle.set_device(device)
            with paddle.no_grad():
                x = paddle.ones([1, 1, 8, 8])
                y = paddle.nn.functional.conv2d(x, paddle.ones([1, 1, 3, 3]))
                if not y.place.is_gpu_place() or y.mean().item() != 9:
                    raise RuntimeError("CUDA convolution check failed")
        except Exception as exc:
            if requested != "auto":
                raise RuntimeError(f"OCR_DEVICE={requested} unavailable: {exc}") from exc
            log.warning("OCR using CPU: %s", exc)
            device = "cpu"
    if device == "cpu":
        paddle.set_device("cpu")
    log.info("OCR inference device=%s requested=%s", device, requested)
    return device


def load_paddle(settings):
    global _paddle
    with _lock:
        if _paddle is not None:
            return _paddle
        cache = settings.storage / "runtime"
        cache.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault("NO_ALBUMENTATIONS_UPDATE", "1")
        os.environ.setdefault("FLAGS_allocator_strategy", "auto_growth")
        os.environ.setdefault("FLAGS_use_mkldnn", "0")
        os.environ.setdefault("MPLCONFIGDIR", str(cache / "matplotlib"))
        os.environ.setdefault("PADDLE_HOME", str(cache / "paddle"))
        os.environ.setdefault("XDG_CACHE_HOME", str(cache))
        if os.name == "nt":
            from pathlib import Path
            for base in site.getsitepackages():
                for directory in Path(base).glob("nvidia/*/bin"):
                    _handles.append(os.add_dll_directory(str(directory)))
        sys.path.insert(0, str(settings.vendor))
        # Paddle 3.0 initializes a legacy home cache during import.
        expanduser = os.path.expanduser
        os.path.expanduser = lambda path: str(cache) if path == "~" else expanduser(path)
        try:
            import paddle
            _paddle = paddle
        finally:
            os.path.expanduser = expanduser
        return _paddle
