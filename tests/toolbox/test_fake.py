import pytest

from toolbox.engine import DriverError, FakeDriver
from toolbox.models import Precheck


@pytest.mark.asyncio
async def test_fake_close_discards_unsubmitted_changes():
    driver = FakeDriver()
    await driver.open("1001")
    await driver.delete("video")
    await driver.add("video", Precheck("video", "ready", fingerprint="new"))
    assert driver.working["video"] == "new"
    assert driver.saved["1001"]["video"] != "new"
    await driver.close()
    await driver.open("1001")
    assert driver.working["video"] != "new"


@pytest.mark.asyncio
async def test_fake_fault_matches_action_module_item_and_count():
    driver = FakeDriver(faults=[{"action": "add", "kind": "timeout", "module": "video", "item_id": "1001", "times": 1}])
    await driver.open("1001")
    data = Precheck("video", "ready", fingerprint="new")
    await driver.add("detail", data)
    with pytest.raises(DriverError) as raised:
        await driver.add("video", data)
    assert raised.value.kind == "timeout"
    await driver.add("video", data)
    assert driver.count("add", "1001", "video") == 2


@pytest.mark.parametrize("config", [
    {"action": "typo", "kind": "timeout"}, {"action": "add", "kind": "typo"},
    {"action": "add", "kind": "timeout", "times": True},
    {"action": "add", "kind": "timeout", "times": -2},
    {"action": "add", "kind": "timeout", "module": "typo"},
    {"action": "submit", "kind": "unknown", "commit": "yes"},
    {"action": [], "kind": "timeout"}, {"action": "submit", "kind": {}},
    {"action": "add", "kind": "timeout", "item_id": 123},
    {"action": "add", "kind": "timeout", "message": []},
])
def test_fake_rejects_invalid_fault_configuration(config):
    with pytest.raises(ValueError, match="假驱动"):
        FakeDriver(faults=[config])
