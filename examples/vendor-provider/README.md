# Vendor provider starter · v0.1

[한국어](README.ko.md) · [AI-RM](../../README.md)

Use a clean virtual environment in this directory with Python 3.9+ and trusted packages only.
Entry points execute local Python code.

    python -m pip install "rm-core @ git+https://github.com/ai-computing/rm-core@v0.1.2"
    python -m pip install . pytest
    python -m pytest -q test_export.py
    AIRM_EXAMPLE_FIXTURE=1 python export.py --provider example-device --kind other.ExampleV1 --resource example.org/card --tenant team-a=1 --tenant team-b=3

The fixture returns four simulated cards. Never deploy its output. Without it discovery returns
an empty list and export exits 3 (SKIP). Rename the distribution, module and entry point, and
replace discover() with local driver enumeration. Use stable node/vendor:index IDs, the actual
node name and a supported vendor (other for a new manufacturer). Omit unknown peak figures.
Verify absence, restart stability and the AcceleratorProfile round trip on each target.

The exporter prints a Kubernetes List without applying anything. Check the extended resource
against your installed device plugin. It must represent this kind exclusively. This example
accepts lowercase DNS labels and checks the sum against one provider's local inventory.
Each ResourceQuota limits total requested units of that resource in an existing namespace
across the entire cluster. Review against existing quotas, workloads and headroom. Do not apply
one quota set per node. Omitted namespaces are unrestricted by this plan. Quotas do not
reserve devices, guarantee fairness, restrict nodes or check device health. The provider is
for discovery only. Supply runtime, compiler and telemetry integrations separately.
