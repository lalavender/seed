"""图片生成错误路径测试（issue #2 需求 3）。

覆盖两处此前 0% 的代码：

- ``ai/providers/images/register_builtins.py``：OpenRouter 图片 provider 的
  延迟加载，以及加载/生成失败时的兜底。规格要求失败**编码进结果**
  （``stopReason: "error"`` + ``errorMessage``），不是抛异常。
- ``ai/images.py``：公共入口在 api 未注册时的 ``raise RuntimeError``。
"""

import asyncio
from typing import Any

import pytest

from ai import images as images_module
from ai.images_api_registry import (
    get_images_api_provider,
    images_api_provider_registry,
    register_images_api_provider,
)
from ai.providers.images import register_builtins


def _image_model(api: str = "openrouter-images") -> Any:
    """一张可用于测试的图片模型；字段与 catalog 里的条目同形。"""
    return {
        "id": "test-image-model",
        "name": "Test Image Model",
        "api": api,
        "provider": "test-provider",
        "baseUrl": "https://api.example.com",
        "input": ["text"],
        "output": ["image"],
        "cost": {"input": 0, "output": 0, "cacheRead": 0, "cacheWrite": 0},
        "type": "image",
    }


def _context() -> Any:
    return {"input": [{"type": "text", "text": "x"}]}


def _run_with_lazy_module(module_factory: Any, coro_factory: Any) -> Any:
    """在事件循环内替换延迟加载的 module promise，跑完恢复原值。"""
    original = register_builtins._module_promise

    async def _run() -> Any:
        register_builtins._module_promise = asyncio.ensure_future(module_factory())
        try:
            return await coro_factory()
        finally:
            register_builtins._module_promise = original

    return asyncio.run(_run())


def test_registry_contains_open_router_images_on_import() -> None:
    # 模块 import 时就应完成注册，不需要任何显式调用。
    assert "openrouter-images" in images_api_provider_registry
    assert get_images_api_provider("openrouter-images") is not None


def test_lazy_load_failure_is_encoded_in_result() -> None:
    model = _image_model()

    async def _boom() -> Any:
        raise ImportError("lazy load exploded")

    result = _run_with_lazy_module(
        _boom,
        lambda: register_builtins.generate_images_open_router(model, _context()),
    )

    # 关键断言：不抛异常，错误编码在结果里。
    assert result["stopReason"] == "error"
    assert "lazy load exploded" in result["errorMessage"]
    assert result["api"] == model["api"]
    assert result["provider"] == model["provider"]
    assert result["model"] == model["id"]
    assert result["output"] == []
    assert isinstance(result["timestamp"], int)


def test_provider_failure_is_encoded_in_result() -> None:
    model = _image_model()

    class _BoomModule:
        @staticmethod
        async def generate_images(
            _model: Any, _context: Any, _options: Any = None
        ) -> Any:
            raise RuntimeError("provider exploded")

    async def _module() -> Any:
        return _BoomModule

    result = _run_with_lazy_module(
        _module,
        lambda: register_builtins.generate_images_open_router(model, _context()),
    )

    assert result["stopReason"] == "error"
    assert "provider exploded" in result["errorMessage"]


def test_lazy_load_invokes_import_and_returns_result(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """成功路径：``_module_promise`` 为空时才真正去 import，并把结果返回。"""
    model = _image_model()

    class _OkModule:
        @staticmethod
        async def generate_images(
            _model: Any, _context: Any, _options: Any = None
        ) -> Any:
            return {
                "api": "openrouter-images",
                "provider": "test-provider",
                "model": "test-image-model",
                "output": [],
                "stopReason": "stop",
                "timestamp": 0,
            }

    monkeypatch.setattr(register_builtins, "import_module", lambda _name: _OkModule)
    original = register_builtins._module_promise
    register_builtins._module_promise = None
    try:
        result = asyncio.run(
            register_builtins.generate_images_open_router(model, _context())
        )
    finally:
        register_builtins._module_promise = original

    assert result["stopReason"] == "stop"
    assert "errorMessage" not in result
    assert result["api"] == "openrouter-images"


def test_unregistered_api_raises_runtime_error() -> None:
    model = _image_model(api="no-such-image-api")

    with pytest.raises(RuntimeError, match="No API provider registered"):
        asyncio.run(images_module.generate_images(model, _context()))


def test_registered_provider_is_reached_through_public_entry() -> None:
    model = _image_model(api="probe-images")
    calls: list[Any] = []

    class _Probe:
        api = "probe-images"

        async def generate_images(
            self, _model: Any, _context: Any, _options: Any = None
        ) -> Any:
            calls.append(_model)
            return {
                "api": "probe-images",
                "provider": "test-provider",
                "model": "test-image-model",
                "output": [],
                "stopReason": "stop",
                "timestamp": 0,
            }

    register_images_api_provider(_Probe(), "probe")
    try:
        result = asyncio.run(images_module.generate_images(model, _context()))
    finally:
        images_api_provider_registry.pop("probe-images", None)

    assert len(calls) == 1
    assert result["stopReason"] == "stop"
