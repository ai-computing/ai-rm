import pytest
from rm_core.errors import NoHardware

from example_device import Provider
from export import export


def build(tenants, resource="example.org/card"):
    return export(Provider(), "other.ExampleV1", resource, tenants)


def test_absent(monkeypatch):
    monkeypatch.delenv("AIRM_EXAMPLE_FIXTURE", raising=False)
    with pytest.raises(NoHardware):
        build([])


def test_split(monkeypatch):
    monkeypatch.setenv("AIRM_EXAMPLE_FIXTURE", "1")
    result = build(["a=1", "b=3"])
    assert len(result["items"]) == 6
    assert result["items"][4]["spec"]["hard"] == {"requests.example.org/card": "1"}
    assert result["items"][5]["metadata"]["namespace"] == "b"


@pytest.mark.parametrize("shares", [["a=3", "b=2"], ["a=1", "a=2"], ["A=1"], ["a=-1"], ["a=1.5"]])
def test_limits(monkeypatch, shares):
    monkeypatch.setenv("AIRM_EXAMPLE_FIXTURE", "1")
    with pytest.raises(ValueError):
        build(shares)


@pytest.mark.parametrize("resource", ["cpu", "kubernetes.io/gpu", "x.org/a/b", "x.org/", "invalid/card"])
def test_resource(resource):
    with pytest.raises(ValueError):
        build([], resource)
