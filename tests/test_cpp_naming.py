"""Test native naming convention diagnostics."""

from pathlib import Path

import pytest

from forge_ci.cpp_naming import violations


@pytest.mark.parametrize(
    ("filename", "source", "expected"),
    [
        (
            "map_renderer_if.hpp",
            "class MapRendererIf { virtual void draw() = 0; };",
            set(),
        ),
        ("map_renderer.hpp", "class MapRenderer { void draw(); };", set()),
        ("map_renderer_if.cpp", "MapRendererIf::~MapRendererIf() = default;", set()),
        ("receiver.h", "int receiver_open(void);", set()),
        ("receiver.c", "int receiver_open(void) { return 0; }", set()),
        ("receiver.h", 'extern "C" { int receiver_open(void); }', set()),
        ("map_renderer.cc", "void draw() {}", {"CPP004"}),
        ("map_renderer.h", "class MapRenderer { void draw(); };", {"CPP003"}),
        (
            "renderer.hpp",
            "class Renderer { virtual void draw() = 0; };",
            {"CPP001", "CPP002"},
        ),
        ("renderer.hpp", "class RendererIf { void draw(); };", {"CPP005"}),
        (
            "renderer_if.hpp",
            "class RendererIf { virtual void draw() = 0; }; class Renderer { void draw(); };",
            {"CPP006"},
        ),
        ("renderer.hpp", "// class FakeIf { int x; };", set()),
    ],
)
def test_conventions(filename, source, expected):
    assert {code for code, _ in violations(Path(filename), source)} == expected


@pytest.mark.parametrize(
    "argument",
    ["{}", "Token{}", "Token{Options{1, 2}}", "Token{[]() { return 1; }()}"],
)
def test_braced_default_argument(argument):
    source = (
        "class ProviderIf { public: virtual ~ProviderIf(); "
        f"virtual void load(\nToken stop = {argument}) = 0; }};"
    )
    assert violations(Path("provider_if.hpp"), source) == []
    invalid = source.replace("ProviderIf", "Provider")
    assert {code for code, _ in violations(Path("provider.hpp"), invalid)} == {
        "CPP001",
        "CPP002",
    }


def test_concrete_method_body_with_braced_default():
    source = "class ProviderIf { virtual void load(Token stop = {}) { Token t{}; } };"
    assert {code for code, _ in violations(Path("provider_if.hpp"), source)} == {
        "CPP005",
        "CPP006",
    }


def test_nested_pure_virtual_does_not_classify_outer_record():
    source = (
        "class OuterIf { virtual void run() {} "
        "class InnerIf { virtual void load(Token stop = {}) = 0; }; };"
    )
    assert {code for code, _ in violations(Path("outer_if.hpp"), source)} == {
        "CPP005",
        "CPP006",
    }
