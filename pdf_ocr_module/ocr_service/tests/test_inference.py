from contextlib import nullcontext
from types import SimpleNamespace

import numpy as np
import pytest

from ocr_service.backend import PaddleBackend
from ocr_service.runtime import select_device


def fake_paddle(available):
    devices = []
    output = SimpleNamespace(place=SimpleNamespace(is_gpu_place=lambda: True),
                             mean=lambda: SimpleNamespace(item=lambda: 9))
    return SimpleNamespace(is_compiled_with_cuda=lambda: available,
                           device=SimpleNamespace(cuda=SimpleNamespace(device_count=lambda: 1)),
                           set_device=devices.append, devices=devices, no_grad=nullcontext,
                           ones=lambda shape: None, nn=SimpleNamespace(
                               functional=SimpleNamespace(conv2d=lambda x, y: output)))


def test_explicit_gpu_never_silently_uses_cpu():
    runtime = fake_paddle(False)
    with pytest.raises(RuntimeError, match="gpu:0"):
        select_device(runtime, "gpu:0")
    assert not runtime.devices
    assert select_device(runtime, "auto") == "cpu"
    assert runtime.devices == ["cpu"]


def test_device_selection_probes_cuda_and_respects_overrides():
    runtime = fake_paddle(True)
    assert select_device(runtime, "auto") == "gpu:0"
    assert select_device(runtime, "cpu") == "cpu"
    runtime.nn.functional.conv2d = lambda x, y: 1 / 0
    assert select_device(runtime, "auto") == "cpu"
    assert runtime.devices[-1] == "cpu"
    with pytest.raises(RuntimeError, match="unavailable"):
        select_device(runtime, "gpu")
    with pytest.raises(ValueError):
        select_device(runtime, "gpu:-1")


def test_batch_limits_width_and_keeps_reading_order():
    backend = object.__new__(PaddleBackend)
    backend.paddle = SimpleNamespace(no_grad=nullcontext, to_tensor=lambda x: x)
    backend.prepare_crop = lambda x, ops: x
    sizes = []

    def model(batch):
        sizes.append((len(batch), batch.shape[-1]))
        return batch

    def decode(batch):
        return [(str(row[0, 0, 0]), .95) for row in batch]

    backend.recognizer = lambda name: (model, decode, None)
    widths = [320, 1500, 320, 1500] + [320] * 8
    crops = [np.full((3, 1, w), i) for i, w in enumerate(widths)]
    assert backend.recognize_crops(crops, "official") == [(str(i), .95) for i in range(len(crops))]
    assert sizes == [(8, 320), (2, 320), (1, 1500), (1, 1500)]
    assert backend.recognize_crops([], "official") == []


def test_warmup_exercises_detection_and_both_gpu_batch_sizes():
    backend = object.__new__(PaddleBackend)
    backend.device = "gpu:0"
    calls = []
    backend.recognize = lambda image, options: calls.append((image.size, options["mode"]))
    backend.recognize_crops = lambda crops, name: calls.append(([c.shape[1] for c in crops], name))
    backend.warmup()
    assert calls == [((1191, 1684), "general"), ([160] * 8 + [720], "official"), ([160], "official")]
